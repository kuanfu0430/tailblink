package agent

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"html"
	"net/http"
	"net/http/httptest"
	"net/url"
	"regexp"
	"strings"
	"sync"
	"sync/atomic"
	"testing"

	"github.com/kuanfu0430/tailblink/internal/config"
)

var (
	runLinkPattern = regexp.MustCompile(`href="(shortcuts://run-shortcut\?[^"]+)"`)
	base64Pattern  = regexp.MustCompile(`[A-Za-z0-9+/_-]{40,}`)
)

func serve(a *Agent, r *http.Request) *httptest.ResponseRecorder {
	w := httptest.NewRecorder()
	a.Handler().ServeHTTP(w, r)
	return w
}

func pairRequest(body string) *http.Request {
	r := httptest.NewRequest(http.MethodPost, "/v1/pair", strings.NewReader(body))
	r.Header.Set("Content-Type", "application/json")
	return r
}

func ticketBody(ticket string) string { return `{"version":2,"ticket":"` + ticket + `"}` }

// issueTicket 走設定頁產生 QR、手機開啟配對頁的真實路徑，回傳頁面交給捷徑的資料。
func issueTicket(t *testing.T, a *Agent) (setupURL, page string, payload map[string]any) {
	t.Helper()
	data, err := a.dashboardData(context.Background(), false)
	if err != nil {
		t.Fatal(err)
	}
	const mount = "https://work.example.ts.net/tailblink"
	if !strings.HasPrefix(data.PairingURL, mount+"/setup/") {
		t.Fatalf("配對網址錯誤：%s", data.PairingURL)
	}
	w := serve(a, httptest.NewRequest(http.MethodGet, strings.TrimPrefix(data.PairingURL, mount), nil))
	if w.Code != http.StatusOK {
		t.Fatalf("配對頁=%d %s", w.Code, w.Body.String())
	}
	match := runLinkPattern.FindStringSubmatch(w.Body.String())
	if match == nil {
		t.Fatal("配對頁缺少執行捷徑的連結")
	}
	link, err := url.Parse(html.UnescapeString(match[1]))
	if err != nil || link.Query().Get("name") != "TailBlink：取回" || link.Query().Get("input") != "text" {
		t.Fatalf("執行捷徑的連結錯誤：%v %v", link, err)
	}
	if err := json.Unmarshal([]byte(link.Query().Get("text")), &payload); err != nil {
		t.Fatal(err)
	}
	return data.PairingURL, w.Body.String(), payload
}

func TestPairingPageCarriesOnlyTicket(t *testing.T) {
	a, store := testAgent(t, nil)
	token := store.Snapshot().PairingToken
	setupURL, page, payload := issueTicket(t, a)
	ticket, _ := payload["ticket"].(string)
	if len(payload) != 4 || payload["version"] != float64(2) || payload["transport"] != "tailscale" ||
		payload["base_url"] != "https://work.example.ts.net/tailblink/v1" || !config.ValidToken(ticket) || len(ticket) != 43 {
		t.Fatalf("配對資料格式錯誤：%v", payload)
	}
	if ticket == token || strings.Contains(setupURL, token) || strings.Contains(page, token) {
		t.Fatal("配對頁或網址含長期 token")
	}
	for _, encoded := range base64Pattern.FindAllString(page, -1) {
		for _, encoding := range []*base64.Encoding{base64.RawStdEncoding, base64.RawURLEncoding} {
			if decoded, _ := encoding.DecodeString(encoded); strings.Contains(string(decoded), token) {
				t.Fatal("配對頁以編碼形式夾帶長期 token")
			}
		}
	}
}

func TestTicketExchangeKeepsExistingToken(t *testing.T) {
	a, store := testAgent(t, nil)
	issueTicket(t, a) // 開設定頁會同步 Tailscale 裝置名稱，之後的設定不應再變。
	before := store.Snapshot()
	for _, version := range []string{`2`, `"2"`} {
		_, _, payload := issueTicket(t, a)
		body := `{"version":` + version + `,"ticket":"` + payload["ticket"].(string) + `"}`
		w := serve(a, pairRequest(body))
		if w.Code != http.StatusOK || !strings.Contains(w.Header().Get("Cache-Control"), "no-store") {
			t.Fatalf("配對=%d %v %s", w.Code, w.Header(), w.Body.String())
		}
		var got map[string]any
		if err := json.Unmarshal(w.Body.Bytes(), &got); err != nil {
			t.Fatal(err)
		}
		want := map[string]any{
			"ok": true, "version": float64(2), "transport": "tailscale", "base_url": "https://work.example.ts.net/tailblink/v1",
			"device_id": before.DeviceID, "device_name": before.PublicName(), "token": before.PairingToken,
		}
		if len(got) != len(want) {
			t.Fatalf("回應欄位不符：%v", got)
		}
		for key, value := range want {
			if got[key] != value {
				t.Fatalf("%s=%v，預期 %v", key, got[key], value)
			}
		}
		if replay := serve(a, pairRequest(body)); replay.Code != http.StatusUnauthorized || strings.Contains(replay.Body.String(), before.PairingToken) {
			t.Fatalf("票券可重放：%d", replay.Code)
		}
	}
	// 重新配對不輪替 token，先前配對的裝置仍可使用。
	if store.Snapshot() != before {
		t.Fatal("配對改動了設定")
	}
	r := httptest.NewRequest(http.MethodGet, "/v1/status", nil)
	r.Header.Set("Authorization", "Bearer "+before.PairingToken)
	if w := serve(a, r); w.Code != http.StatusOK || !strings.Contains(w.Body.String(), before.DeviceID) {
		t.Fatalf("既有裝置失效或 status 缺少 device_id：%d %s", w.Code, w.Body.String())
	}
}

func TestPairRejectsInvalidRequestsWithoutConsumingTicket(t *testing.T) {
	a, _ := testAgent(t, nil)
	setupURL, _, payload := issueTicket(t, a)
	ticket := payload["ticket"].(string)
	wrong, _ := config.GenerateToken()
	for name, tc := range map[string]struct {
		body string
		code int
	}{
		"錯誤票券":    {ticketBody(wrong), http.StatusUnauthorized},
		"空票券":     {ticketBody(""), http.StatusUnauthorized},
		"舊版本":     {`{"version":1,"ticket":"` + ticket + `"}`, http.StatusBadRequest},
		"缺版本":     {`{"ticket":"` + ticket + `"}`, http.StatusBadRequest},
		"未知欄位":    {`{"version":2,"ticket":"` + ticket + `","extra":1}`, http.StatusBadRequest},
		"第二個JSON": {ticketBody(ticket) + `{}`, http.StatusBadRequest},
		"非JSON":   {"ticket=" + ticket, http.StatusBadRequest},
		"超量":      {ticketBody(ticket) + strings.Repeat(" ", 8192), http.StatusRequestEntityTooLarge},
	} {
		if w := serve(a, pairRequest(tc.body)); w.Code != tc.code {
			t.Errorf("%s=%d，預期 %d：%s", name, w.Code, tc.code, w.Body.String())
		}
	}
	for _, header := range []string{"Origin", "Sec-Fetch-Site"} {
		for _, value := range []string{"null", "same-origin", "https://work.example.ts.net"} {
			// 超過限流次數仍應回 403：惡意網頁不得耗盡手機的配對額度。
			for range 12 {
				r := pairRequest(ticketBody(ticket))
				r.Header.Set(header, value)
				if w := serve(a, r); w.Code != http.StatusForbidden {
					t.Fatalf("跨站請求 %s=%s 得到 %d", header, value, w.Code)
				}
			}
		}
	}
	if w := serve(a, httptest.NewRequest(http.MethodGet, "/v1/pair", nil)); w.Code != http.StatusMethodNotAllowed {
		t.Fatalf("GET=%d", w.Code)
	}
	if w := serve(a, pairRequest(ticketBody(ticket))); w.Code != http.StatusOK {
		t.Fatalf("無效請求消耗了票券：%d %s", w.Code, w.Body.String())
	}

	// 用過的配對頁失效，但仍開著的頁面可繼續下載捷徑到票券期限。
	path := strings.TrimPrefix(setupURL, "https://work.example.ts.net/tailblink")
	if w := serve(a, httptest.NewRequest(http.MethodGet, path, nil)); w.Code != http.StatusNotFound || strings.Contains(w.Body.String(), ticket) {
		t.Fatalf("已使用的配對頁=%d", w.Code)
	}
	if w := serve(a, httptest.NewRequest(http.MethodGet, path+"/TailBlink-Send.shortcut", nil)); w.Code != http.StatusOK || w.Body.String() != "send" {
		t.Fatalf("配對後無法下載捷徑：%d", w.Code)
	}
}

func TestPairRateLimitIsSeparateFromClipboardAPI(t *testing.T) {
	a, store := testAgent(t, nil)
	wrong, _ := config.GenerateToken()
	for i := range 30 {
		if w := serve(a, pairRequest(ticketBody(wrong))); w.Code != http.StatusUnauthorized {
			t.Fatalf("第 %d 次=%d", i+1, w.Code)
		}
	}
	_, _, payload := issueTicket(t, a)
	if w := serve(a, pairRequest(ticketBody(payload["ticket"].(string)))); w.Code != http.StatusTooManyRequests {
		t.Fatalf("超過限制=%d", w.Code)
	}
	r := httptest.NewRequest(http.MethodGet, "/v1/status", nil)
	r.Header.Set("Authorization", "Bearer "+store.Snapshot().PairingToken)
	if w := serve(a, r); w.Code != http.StatusOK {
		t.Fatalf("配對限流影響已配對裝置：%d", w.Code)
	}
}

func TestConcurrentExchangeSucceedsOnce(t *testing.T) {
	a, _ := testAgent(t, nil)
	_, _, payload := issueTicket(t, a)
	body := ticketBody(payload["ticket"].(string))
	var succeeded, rejected atomic.Int32
	var wg sync.WaitGroup
	for range 20 {
		wg.Go(func() {
			switch serve(a, pairRequest(body)).Code {
			case http.StatusOK:
				succeeded.Add(1)
			case http.StatusUnauthorized:
				rejected.Add(1)
			}
		})
	}
	wg.Wait()
	if succeeded.Load() != 1 || rejected.Load() != 19 {
		t.Fatalf("成功 %d 次、拒絕 %d 次", succeeded.Load(), rejected.Load())
	}
}

func TestRevocationInvalidatesOutstandingTickets(t *testing.T) {
	a, store := testAgent(t, nil)
	setupURL, _, payload := issueTicket(t, a)
	if _, err := a.dashboardData(context.Background(), true); err != nil {
		t.Fatal(err)
	}
	// 撤銷前流出的 QR 不得換到撤銷後的新 token。
	w := serve(a, pairRequest(ticketBody(payload["ticket"].(string))))
	if w.Code != http.StatusUnauthorized || strings.Contains(w.Body.String(), store.Snapshot().PairingToken) {
		t.Fatalf("撤銷前的票券仍可用：%d", w.Code)
	}
	path := strings.TrimPrefix(setupURL, "https://work.example.ts.net/tailblink")
	if w := serve(a, httptest.NewRequest(http.MethodGet, path, nil)); w.Code != http.StatusNotFound {
		t.Fatalf("撤銷前的配對頁=%d", w.Code)
	}
}

func TestPairOnlyInTailscaleModeAndDeviceIDIsStable(t *testing.T) {
	a, store := testAgent(t, nil)
	deviceID := store.Snapshot().DeviceID
	_, _, payload := issueTicket(t, a)
	body := ticketBody(payload["ticket"].(string))
	for _, mode := range []string{"choose", "simple"} {
		if err := store.Update(func(c *config.Config) error { c.ConnectionMode = mode; return nil }); err != nil {
			t.Fatal(err)
		}
		w := serve(a, pairRequest(body))
		if w.Code != http.StatusForbidden || !strings.Contains(w.Header().Get("Cache-Control"), "no-store") {
			t.Fatalf("%s 模式仍可配對：%d %v", mode, w.Code, w.Header())
		}
	}
	// 測試環境沒有 cloudflared，啟動會失敗，但 B 服務已依設定建立。
	if err := a.configureConnection(context.Background(), "simple"); err == nil {
		t.Fatal("測試環境不應有 cloudflared")
	}
	if got := a.simple.Snapshot().DeviceID; got != deviceID {
		t.Fatalf("B 使用不同的 device_id：%q", got)
	}
	if err := a.configureConnection(context.Background(), "tailscale"); err != nil {
		t.Fatal(err)
	}
	_, _, payload = issueTicket(t, a)
	if w := serve(a, pairRequest(ticketBody(payload["ticket"].(string)))); w.Code != http.StatusOK || !strings.Contains(w.Body.String(), deviceID) {
		t.Fatalf("切回 A 後 device_id 改變：%d %s", w.Code, w.Body.String())
	}
	if w := serve(a, httptest.NewRequest(http.MethodGet, "/v1/health", nil)); w.Code != http.StatusOK || strings.Contains(w.Body.String(), "device_id") || strings.Contains(w.Body.String(), deviceID) {
		t.Fatalf("公開 health 洩漏 device_id：%s", w.Body.String())
	}
}
