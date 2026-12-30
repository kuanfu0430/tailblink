package main

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/kuanfu0430/tailblink/internal/agent"
	"github.com/kuanfu0430/tailblink/internal/config"
)

const version1Config = `{"version":1,"device_name":"pc","pairing_token":"AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA","connection_mode":"choose"}`

var discardLogger = slog.New(slog.NewTextHandler(io.Discard, nil))

// freeAddress 由系統挑選未占用的埠；測試不使用 Agent 的正式埠。
func freeAddress(t *testing.T) string {
	t.Helper()
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	return listener.Addr().String()
}

func writeConfig(t *testing.T, path, content string) {
	t.Helper()
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestStartupLeavesConfigAloneWhenPortIsTaken(t *testing.T) {
	owner, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer owner.Close()
	address := owner.Addr().String()
	start := func(path string) {
		t.Helper()
		_, _, err := openAgent(address, path, discardLogger)
		if err == nil {
			t.Fatal("埠被占用仍啟動成功")
		}
		if !strings.Contains(err.Error(), address) || !strings.Contains(err.Error(), "占用") {
			t.Fatalf("未回報埠被占用：%v", err)
		}
	}

	missing := filepath.Join(t.TempDir(), "tailblink", "config.json")
	start(missing)
	if _, err := os.Stat(filepath.Dir(missing)); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("未取得埠的程序建立了設定")
	}
	old := filepath.Join(t.TempDir(), "config.json")
	writeConfig(t, old, version1Config)
	start(old)
	if data, _ := os.ReadFile(old); string(data) != version1Config {
		t.Fatalf("未取得埠的程序改寫了設定：%s", data)
	}
}

func TestStartupUpgradesConfigThenServes(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	writeConfig(t, path, version1Config)
	service, listener, err := openAgent("127.0.0.1:0", path, discardLogger)
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	if data, _ := os.ReadFile(path); !strings.Contains(string(data), `"version": 2`) || !strings.Contains(string(data), strings.Repeat("A", 43)) {
		t.Fatalf("取得埠後應升級設定並保留 token：%s", data)
	}

	// 取得埠後、開始服務前送出的健康檢查會排隊；只要在正式期限內開始服務就會成功。
	// 延遲若超過期限，探測方可能多啟動一個程序，但它拿不到埠，也不會碰設定
	// （見 TestStartupLeavesConfigAloneWhenPortIsTaken）。
	address := listener.Addr().String()
	health := make(chan error, 1)
	go func() {
		response, err := (&http.Client{Timeout: probeTimeout}).Get("http://" + address + "/v1/health")
		if err == nil {
			response.Body.Close()
			if response.StatusCode != http.StatusOK {
				err = errors.New(response.Status)
			}
		}
		health <- err
	}()
	time.Sleep(50 * time.Millisecond)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- service.Run(ctx, listener) }()
	if err := <-health; err != nil {
		t.Fatalf("開始服務前送出的健康檢查失敗：%v", err)
	}
	cancel()
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	reopened, err := net.Listen("tcp", address)
	if err != nil {
		t.Fatalf("結束後未釋放埠：%v", err)
	}
	reopened.Close()
}

func TestStartupFailureReleasesPort(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	writeConfig(t, path, "{")
	address := freeAddress(t)
	if _, _, err := openAgent(address, path, discardLogger); err == nil {
		t.Fatal("損壞的設定應使啟動失敗")
	}
	listener, err := net.Listen("tcp", address)
	if err != nil {
		t.Fatalf("啟動失敗後仍占用埠：%v", err)
	}
	listener.Close()
}

func TestConcurrentStartupHasSingleOwner(t *testing.T) {
	for name, initial := range map[string]string{"全新安裝": "", "升級": version1Config} {
		t.Run(name, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "config.json")
			if initial != "" {
				writeConfig(t, path, initial)
			}
			address := freeAddress(t)
			begin := make(chan struct{})
			var mu sync.Mutex
			var owners []*agent.Agent
			var listeners []net.Listener
			var wg sync.WaitGroup
			for range 8 {
				wg.Go(func() {
					<-begin
					service, listener, err := openAgent(address, path, discardLogger)
					if err != nil {
						return
					}
					mu.Lock()
					defer mu.Unlock()
					owners, listeners = append(owners, service), append(listeners, listener)
				})
			}
			close(begin)
			wg.Wait()
			for _, listener := range listeners {
				defer listener.Close()
			}
			if len(owners) != 1 {
				t.Fatalf("啟動成功 %d 個，預期 1 個", len(owners))
			}
			// 磁碟上的 token 必須就是成功者記憶體中的 token；否則 open 指令與重啟後的配對都會失效。
			cfg, err := config.Load(path)
			if err != nil {
				t.Fatal(err)
			}
			request := httptest.NewRequest(http.MethodPost, "http://"+address+"/local/shutdown", nil)
			request.RemoteAddr = "127.0.0.1:50000"
			request.Header.Set("Authorization", "Bearer "+cfg.PairingToken)
			response := httptest.NewRecorder()
			owners[0].Handler().ServeHTTP(response, request)
			if response.Code != http.StatusOK {
				t.Fatalf("設定被未取得埠的程序改寫，磁碟與記憶體的 token 不同：%d", response.Code)
			}
		})
	}
}
