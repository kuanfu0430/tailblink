package agent

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/kuanfu0430/tailblink/internal/clipboard"
	"github.com/kuanfu0430/tailblink/internal/config"
	"github.com/kuanfu0430/tailblink/internal/tailscale"
	"github.com/kuanfu0430/tailblink/internal/webui"
)

type fakeTailnet struct{ status tailscale.Status }

type missingTailnet struct{}

func (missingTailnet) Status(context.Context) (tailscale.Status, error) {
	return tailscale.Status{}, tailscale.ErrNotInstalled
}

func TestModeIsolationAndLegacyPreservation(t *testing.T) {
	a, store := testAgent(t, nil)
	token := store.Snapshot().PairingToken
	a.tailnet = missingTailnet{}
	for _, mode := range []string{"choose", "simple"} {
		if err := store.Update(func(c *config.Config) error { c.ConnectionMode = mode; return nil }); err != nil {
			t.Fatal(err)
		}
		w := httptest.NewRecorder()
		a.Handler().ServeHTTP(w, localControlRequest(store))
		if w.Code != 200 {
			t.Fatal("沒有 Tailscale 不能管理", w.Code)
		}
		for _, path := range []string{"/v1/status", "/v1/clipboard/text", "/setup/old"} {
			r := httptest.NewRequest("GET", path, nil)
			r.Header.Set("Authorization", "Bearer "+token)
			w := httptest.NewRecorder()
			a.Handler().ServeHTTP(w, r)
			if w.Code != 403 && w.Code != 404 {
				t.Fatal("舊入口未停用", path, w.Code)
			}
		}
		if err := a.configureConnection(context.Background(), "tailscale"); err == nil {
			t.Fatal("缺少 Tailscale 卻切換成功")
		}
		if store.Snapshot().Mode() != mode || store.Snapshot().PairingToken != token {
			t.Fatal("失敗切換修改設定")
		}
	}
	a.tailnet = fakeTailnet{}
	a.prepareTailnet = func(ctx context.Context) error {
		if _, limited := ctx.Deadline(); limited {
			t.Fatal("人工確認被套用網路逾時")
		}
		return nil
	}
	if err := a.configureConnection(context.Background(), "tailscale"); err != nil {
		t.Fatal(err)
	}
	if store.Snapshot().PairingToken != token || store.Snapshot().Mode() != "tailscale" {
		t.Fatal("切回 A 破壞配對")
	}
	r := httptest.NewRequest("GET", "/v1/status", nil)
	r.Header.Set("Authorization", "Bearer "+token)
	w := httptest.NewRecorder()
	a.Handler().ServeHTTP(w, r)
	if w.Code != 200 {
		t.Fatal("舊 token 失效", w.Code)
	}
}

func (f fakeTailnet) Status(context.Context) (tailscale.Status, error) { return f.status, nil }

func testAgent(t *testing.T, logs *bytes.Buffer) (*Agent, *config.Store) {
	t.Helper()
	store, _, err := config.OpenStore(filepath.Join(t.TempDir(), "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	if err := store.Update(func(c *config.Config) error { c.ConnectionMode = "tailscale"; return nil }); err != nil {
		t.Fatal(err)
	}
	var status tailscale.Status
	status.BackendState = "Running"
	status.Self.DNSName = "work.example.ts.net"
	status.Self.HostName = "work"
	var logger *slog.Logger
	if logs != nil {
		logger = slog.New(slog.NewJSONHandler(logs, nil))
	}
	agent, err := New(Options{
		Store: store, Clipboard: clipboard.NewMemory(), Tailnet: fakeTailnet{status}, Logger: logger,
		Shortcuts:        webui.ShortcutAssets{Send: []byte("send"), Pull: []byte("pull")},
		DashboardAddress: "127.0.0.1:0",
	})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = agent.dashboard.Close() })
	return agent, store
}

func localControlRequest(store *config.Store) *http.Request {
	request := httptest.NewRequest(http.MethodPost, "/local/open-setup", nil)
	request.Host = "127.0.0.1:17733"
	request.RemoteAddr = "127.0.0.1:54321"
	request.Header.Set("Authorization", "Bearer "+store.Snapshot().PairingToken)
	return request
}

func TestHandlerHealthAndLocalControl(t *testing.T) {
	var logs bytes.Buffer
	agent, store := testAgent(t, &logs)
	health := httptest.NewRecorder()
	agent.Handler().ServeHTTP(health, httptest.NewRequest(http.MethodGet, "/v1/health", nil))
	if health.Code != http.StatusOK {
		t.Fatalf("health=%d", health.Code)
	}

	response := httptest.NewRecorder()
	agent.Handler().ServeHTTP(response, localControlRequest(store))
	if response.Code != http.StatusOK {
		t.Fatalf("open setup=%d body=%s", response.Code, response.Body.String())
	}
	var result struct {
		URL string `json:"url"`
	}
	if err := json.Unmarshal(response.Body.Bytes(), &result); err != nil || !strings.HasPrefix(result.URL, "http://127.0.0.1:") {
		t.Fatalf("result=%+v err=%v", result, err)
	}
	page, err := http.Get(result.URL)
	if err != nil {
		t.Fatal(err)
	}
	body, _ := io.ReadAll(page.Body)
	page.Body.Close()
	if page.StatusCode != http.StatusOK || !strings.Contains(string(body), "掃一次") {
		t.Fatalf("page=%d body=%s", page.StatusCode, body)
	}
	if strings.Contains(logs.String(), result.URL) || strings.Contains(logs.String(), store.Snapshot().PairingToken) {
		t.Fatal("日誌不得包含設定 URL 或 token")
	}
}

func TestControlRejectsExternalOrInvalidToken(t *testing.T) {
	agent, store := testAgent(t, nil)
	for _, mutate := range []func(*http.Request){
		func(r *http.Request) { r.RemoteAddr = "100.64.0.2:1234" },
		func(r *http.Request) { r.Host = "work.example.ts.net" },
		func(r *http.Request) { r.Header.Set("Authorization", "Bearer wrong") },
	} {
		request := localControlRequest(store)
		mutate(request)
		response := httptest.NewRecorder()
		agent.Handler().ServeHTTP(response, request)
		if response.Code != http.StatusForbidden {
			t.Fatalf("status=%d", response.Code)
		}
	}
}

func TestDashboardRotationPersistsNewToken(t *testing.T) {
	agent, store := testAgent(t, nil)
	oldToken := store.Snapshot().PairingToken
	response := httptest.NewRecorder()
	agent.Handler().ServeHTTP(response, localControlRequest(store))
	var result struct {
		URL string `json:"url"`
	}
	_ = json.Unmarshal(response.Body.Bytes(), &result)
	request, _ := http.NewRequest(http.MethodPost, result.URL+"/rotate", nil)
	client := &http.Client{CheckRedirect: func(_ *http.Request, _ []*http.Request) error { return http.ErrUseLastResponse }}
	rotated, err := client.Do(request)
	if err != nil {
		t.Fatal(err)
	}
	rotated.Body.Close()
	if rotated.StatusCode != http.StatusSeeOther || store.Snapshot().PairingToken == oldToken {
		t.Fatalf("status=%d token 未輪替", rotated.StatusCode)
	}
}

func TestListenAcceptsOnlyFixedLoopback(t *testing.T) {
	for _, address := range []string{"", "0.0.0.0:0", ":0", "[::]:0", "localhost:0", "192.168.1.2:0", "127.0.0.1"} {
		if listener, err := Listen(address); err == nil {
			listener.Close()
			t.Fatalf("不應監聽 %q", address)
		}
	}
}

// brokenListener 模擬永久性 Accept 錯誤，並在埠釋放的當下嘗試寫設定。
type brokenListener struct {
	net.Listener
	onRelease func()
}

func (brokenListener) Accept() (net.Conn, error) { return nil, errors.New("永久性錯誤") }
func (l brokenListener) Close() error            { l.onRelease(); return l.Listener.Close() }

func TestAcceptFailureStopsConfigWritesBeforeReleasingPort(t *testing.T) {
	agent, _ := testAgent(t, nil)
	// testAgent 的設定檔位置不外露，改用自己的 Store 以便核對位元組。
	path := filepath.Join(t.TempDir(), "config.json")
	store, _, err := config.OpenStore(path)
	if err != nil {
		t.Fatal(err)
	}
	agent.store = store
	before, _ := os.ReadFile(path)
	listener, err := Listen("127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	write := func() error {
		return store.Update(func(c *config.Config) error { c.DeviceName = "舊快照"; return nil })
	}
	releases := 0
	var writeAtRelease error
	broken := brokenListener{listener, func() { releases++; writeAtRelease = write() }}
	if err := agent.Run(context.Background(), broken); err == nil {
		t.Fatal("Accept 錯誤應回報")
	}
	if releases == 0 || writeAtRelease == nil || write() == nil {
		t.Fatalf("釋放埠時仍可寫設定（釋放 %d 次）", releases)
	}
	if after, _ := os.ReadFile(path); string(after) != string(before) {
		t.Fatalf("釋放埠後設定被改寫：%s", after)
	}
}

// 釋放埠後，新程序可能已接手設定；仍在進行的操作不得再用舊快照覆蓋它。
func TestShutdownStopsConfigWritesBeforeReleasingPort(t *testing.T) {
	agent, store := testAgent(t, nil)
	listener, err := Listen("127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	address := listener.Addr().String()
	started, release := make(chan struct{}), make(chan struct{})
	agent.prepareTailnet = func(context.Context) error { close(started); <-release; return nil }
	if err := store.Update(func(c *config.Config) error { c.ConnectionMode = "choose"; return nil }); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() { done <- agent.Run(context.Background(), listener) }()
	pending := make(chan error, 1)
	go func() { pending <- agent.configureConnection(context.Background(), "tailscale") }()
	<-started

	request, _ := http.NewRequest(http.MethodPost, "http://"+address+"/local/shutdown", nil)
	request.Header.Set("Authorization", "Bearer "+store.Snapshot().PairingToken)
	response, err := http.DefaultClient.Do(request)
	if err != nil || response.StatusCode != http.StatusOK {
		t.Fatalf("停止請求失敗：%v %v", response, err)
	}
	response.Body.Close()
	deadline := time.Now().Add(5 * time.Second)
	for {
		next, err := Listen(address)
		if err == nil {
			next.Close()
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("未釋放埠")
		}
		time.Sleep(time.Millisecond)
	}
	close(release)
	if err := <-pending; err == nil || store.Snapshot().Mode() != "choose" {
		t.Fatal("釋放埠後仍改寫設定")
	}
	if err := <-done; err != nil {
		t.Fatal(err)
	}
}
