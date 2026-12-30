package webui

import (
	"mime"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/kuanfu0430/tailblink/internal/pairing"
)

func newInvite(t *testing.T) (http.Handler, pairing.Invite) {
	t.Helper()
	manager := pairing.NewManager()
	invite, err := manager.Create("https://work.example.ts.net/tailblink/v1")
	if err != nil {
		t.Fatal(err)
	}
	return NewPublicHandler(manager, ShortcutAssets{Send: []byte("send"), Pull: []byte("pull")}, func() string { return "工作電腦" }), invite
}

func TestPairingPageHeadersAndActions(t *testing.T) {
	handler, invite := newInvite(t)
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, httptest.NewRequest(http.MethodGet, "/setup/"+invite.Ticket, nil))
	if recorder.Code != http.StatusOK {
		t.Fatalf("status=%d body=%s", recorder.Code, recorder.Body.String())
	}
	if !strings.Contains(recorder.Header().Get("Cache-Control"), "no-store") || recorder.Header().Get("Referrer-Policy") != "no-referrer" ||
		!strings.Contains(recorder.Header().Get("Content-Security-Policy"), "form-action 'none'") {
		t.Fatalf("配對頁 header 錯誤：%v", recorder.Header())
	}
	page := recorder.Body.String()
	// 主要動作必須排在安裝捷徑之前。
	last := -1
	for _, part := range []string{
		"工作電腦", `class="button primary" href="shortcuts://run-shortcut?`, ">加入這台電腦</a>", ">複製配對資料</button>",
		"第一次使用，或從舊版升級才需要", invite.Ticket + "/TailBlink-Send.shortcut", invite.Ticket + "/TailBlink-Pull.shortcut", "請勿從尚未更新的電腦重裝捷徑",
	} {
		at := strings.Index(page, part)
		if at <= last {
			t.Fatalf("配對頁缺少或順序錯誤：%q", part)
		}
		last = at
	}
	if strings.Contains(page, "#ZgotmplZ") || strings.Contains(page, "Cloudflare") {
		t.Fatal("配對頁內容錯誤")
	}
}

func TestTemporaryPairingPageUsesSameShortcuts(t *testing.T) {
	invite, err := pairing.NewInvite(pairing.TransportCloudflare, "https://fixture.trycloudflare.com/v1", time.Now().Add(time.Minute))
	if err != nil {
		t.Fatal(err)
	}
	recorder := httptest.NewRecorder()
	RenderPairingPage(recorder, PairingPage{DeviceName: "<b>pc</b>", Invite: invite, ShortcutDir: "/shortcuts", AssetsReady: true})
	page := recorder.Body.String()
	for _, part := range []string{`href="/shortcuts/TailBlink-Send.shortcut"`, `href="/shortcuts/TailBlink-Pull.shortcut"`, "重新掃碼加入", "&lt;b&gt;pc&lt;/b&gt;"} {
		if !strings.Contains(page, part) {
			t.Fatalf("缺少 %q", part)
		}
	}
	if strings.Contains(page, "簡易") {
		t.Fatal("不應再引導安裝簡易連線專用捷徑")
	}
}

func TestExpiredAndShortcutDownload(t *testing.T) {
	handler, invite := newInvite(t)

	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, httptest.NewRequest(http.MethodGet, "/setup/not-found", nil))
	if recorder.Code != http.StatusNotFound || strings.Contains(recorder.Body.String(), "not-found") {
		t.Fatalf("未知票券回應不正確: %d %s", recorder.Code, recorder.Body.String())
	}

	for _, test := range []struct{ route, filename, body string }{
		{"TailBlink-Send.shortcut", "TailBlink：傳送.shortcut", "send"},
		{"TailBlink-Pull.shortcut", "TailBlink：取回.shortcut", "pull"},
	} {
		recorder = httptest.NewRecorder()
		handler.ServeHTTP(recorder, httptest.NewRequest(http.MethodGet, "/setup/"+invite.Ticket+"/"+test.route, nil))
		if recorder.Code != http.StatusOK || recorder.Body.String() != test.body || recorder.Header().Get("Cache-Control") == "" {
			t.Fatalf("捷徑下載不正確: %d %q", recorder.Code, recorder.Body.String())
		}
		mediaType, params, err := mime.ParseMediaType(recorder.Header().Get("Content-Disposition"))
		if err != nil || mediaType != "attachment" || params["filename"] != test.filename {
			t.Fatalf("匯入名稱必須與配對頁一致: %v %q", err, recorder.Header().Get("Content-Disposition"))
		}
	}
}

func TestRenderDashboardDoesNotEmbedPairingSecret(t *testing.T) {
	recorder := httptest.NewRecorder()
	secret := "pairing-secret-must-not-appear"
	err := RenderDashboard(recorder, DashboardData{
		DeviceName: "工作電腦", DNSName: "work.example.ts.net",
		PairingURL: "https://work.example.ts.net/tailblink/setup/" + secret,
		ExpiresAt:  time.Now().Add(time.Minute), ClipboardAvailable: true, ShortcutsReady: true,
	})
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(recorder.Body.String(), secret) {
		t.Fatal("本機頁不應以文字嵌入 pairing URL；QR data 可包含，但不該直接可搜尋")
	}
	if !strings.Contains(recorder.Body.String(), `src="data:image/png;base64,`) {
		t.Fatal("設定頁應嵌入可顯示的 PNG QR")
	}
	if strings.Contains(recorder.Body.String(), "#ZgotmplZ") {
		t.Fatal("QR data URL 不應被 html/template 安全過濾")
	}
	if strings.Contains(recorder.Body.String(), "vv0.") {
		t.Fatal("版本標籤不應重複 v 前綴")
	}
}
