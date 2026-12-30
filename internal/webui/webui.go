package webui

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"html/template"
	"mime"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/kuanfu0430/tailblink/internal/buildinfo"
	"github.com/kuanfu0430/tailblink/internal/pairing"
	qrcode "github.com/skip2/go-qrcode"
)

type ShortcutAssets struct {
	Send []byte
	Pull []byte
}

func (a ShortcutAssets) Ready() bool { return len(a.Send) > 0 && len(a.Pull) > 0 }

// PublicHandler 提供 Tailscale 入口的限時配對頁與捷徑下載。
type PublicHandler struct {
	manager    *pairing.Manager
	assets     ShortcutAssets
	deviceName func() string
}

func NewPublicHandler(manager *pairing.Manager, assets ShortcutAssets, deviceName func() string) http.Handler {
	return &PublicHandler{manager: manager, assets: assets, deviceName: deviceName}
}

func (h *PublicHandler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		setPrivateHeaders(w)
		http.Error(w, "這個頁面只接受 GET。", http.StatusMethodNotAllowed)
		return
	}
	parts := strings.Split(strings.Trim(r.URL.Path, "/"), "/")
	if len(parts) < 2 || len(parts) > 3 || parts[0] != "setup" {
		RenderExpiredPage(w)
		return
	}
	invite, used, ok := h.manager.Get(parts[1])
	switch {
	case ok && len(parts) == 3:
		ServeShortcut(w, parts[2], h.assets)
	case ok && !used:
		RenderPairingPage(w, PairingPage{
			DeviceName: h.deviceName(), Invite: invite, ShortcutDir: invite.Ticket, AssetsReady: h.assets.Ready(),
		})
	default:
		RenderExpiredPage(w)
	}
}

// PairingPage 是兩種連線共用的手機配對頁內容。
type PairingPage struct {
	DeviceName  string
	Invite      pairing.Invite
	ShortcutDir string // 捷徑下載路徑的目錄部分，可為相對於配對頁的路徑
	AssetsReady bool
}

func RenderPairingPage(w http.ResponseWriter, page PairingPage) {
	setPairingHeaders(w)
	payload, err := json.Marshal(page.Invite)
	if err != nil {
		http.Error(w, "無法準備配對資料。", http.StatusInternalServerError)
		return
	}
	query := url.Values{"name": {"TailBlink：取回"}, "input": {"text"}, "text": {string(payload)}}
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	_ = pairingPage.Execute(w, struct {
		PairingPage
		Payload       string
		RunLink       template.URL
		Temporary     bool
		ExpiresAtText string
	}{
		PairingPage: page,
		Payload:     string(payload),
		// 內容只有固定 scheme、固定捷徑名稱與本機產生的配對資料；標成 template.URL 避免被改成 #ZgotmplZ。
		RunLink:       template.URL("shortcuts://run-shortcut?" + query.Encode()),
		Temporary:     page.Invite.Transport == pairing.TransportCloudflare,
		ExpiresAtText: page.Invite.ExpiresAt.Local().Format("15:04"),
	})
}

// RenderExpiredPage 用於錯誤、過期或已使用的配對網址；不回顯網址內容。
func RenderExpiredPage(w http.ResponseWriter) {
	setPairingHeaders(w)
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.WriteHeader(http.StatusNotFound)
	_ = expiredPage.Execute(w, nil)
}

func ServeShortcut(w http.ResponseWriter, name string, assets ShortcutAssets) {
	var content []byte
	var filename string
	switch name {
	case "TailBlink-Send.shortcut":
		content = assets.Send
		filename = "TailBlink：傳送.shortcut"
	case "TailBlink-Pull.shortcut":
		content = assets.Pull
		filename = "TailBlink：取回.shortcut"
	default:
		RenderExpiredPage(w)
		return
	}
	setPairingHeaders(w)
	if len(content) == 0 {
		http.Error(w, "這個測試版本尚未包含捷徑檔。", http.StatusServiceUnavailable)
		return
	}
	w.Header().Set("Content-Type", "application/octet-stream")
	w.Header().Set("Content-Disposition", mime.FormatMediaType("attachment", map[string]string{"filename": filename}))
	w.Header().Set("Content-Length", fmt.Sprintf("%d", len(content)))
	w.WriteHeader(http.StatusOK)
	_, _ = w.Write(content)
}

type DashboardData struct {
	Mode               string
	ActionPath         string
	ConnectionMessage  string
	SimplePaired       bool
	Configure          func(context.Context, string) error
	DeviceName         string
	DNSName            string
	PairingURL         string
	RotatePath         string
	ExpiresAt          time.Time
	ClipboardAvailable bool
	ShortcutsReady     bool
}

func RenderDashboard(w http.ResponseWriter, data DashboardData) error {
	setPrivateHeaders(w)
	// 保留同源表單的 Origin；對外連結仍不送出含設定頁識別碼的 Referer。
	w.Header().Set("Referrer-Policy", "same-origin")
	var png []byte
	if data.PairingURL != "" {
		var err error
		png, err = qrcode.Encode(data.PairingURL, qrcode.Medium, 360)
		if err != nil {
			return fmt.Errorf("無法建立配對 QR: %w", err)
		}
	}
	view := dashboardPageData{
		DashboardData: data,
		// QR 內容完全由程式產生；標成 template.URL，避免 html/template 將 data URL 改成 #ZgotmplZ。
		QRCode:        template.URL("data:image/png;base64," + base64.StdEncoding.EncodeToString(png)),
		ExpiresAtText: data.ExpiresAt.Local().Format("15:04"),
		AgentVersion:  buildinfo.Version,
	}
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	return dashboardPage.Execute(w, view)
}

func setPrivateHeaders(w http.ResponseWriter) {
	w.Header().Set("Cache-Control", "no-store, max-age=0")
	w.Header().Set("Pragma", "no-cache")
	w.Header().Set("Referrer-Policy", "no-referrer")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("X-Frame-Options", "DENY")
	w.Header().Set("Content-Security-Policy", "default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
}

// setPairingHeaders 用於手機開啟的公開頁；頁面沒有表單、圖片或連線需求，CSP 比設定頁更嚴格。
func setPairingHeaders(w http.ResponseWriter) {
	setPrivateHeaders(w)
	w.Header().Set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
}

type dashboardPageData struct {
	DashboardData
	QRCode        template.URL
	ExpiresAtText string
	AgentVersion  string
}

var pairingPage = template.Must(template.New("pairing").Parse(pageShellStart + `
<main class="shell">
  <section class="glass hero">
    <div class="brand"><span class="mark">T</span><span>TailBlink</span></div>
    <p class="eyebrow">加入電腦</p>
    <h1 class="device">{{.DeviceName}}</h1>
    <p class="lead">按下後會開啟「捷徑」，由「TailBlink：取回」完成加入。</p>
    <div class="stack">
      <a class="button primary" href="{{.RunLink}}">加入這台電腦</a>
      <button class="button secondary" id="copy" type="button">複製配對資料</button>
    </div>
    <p id="result" class="result" role="status" aria-live="polite">按鈕沒有反應時，可複製配對資料，再手動執行「TailBlink：取回」。</p>
    <code id="payload" class="payload" hidden>{{.Payload}}</code>
    <section class="first-use">
      <h2>第一次使用，或從舊版升級才需要</h2>
      {{if .AssetsReady}}
      <p>先安裝 Tailscale App，再安裝這兩支捷徑；同名時選「取代」。所有電腦共用這兩支，裝過就不必再裝。</p>
      <div class="pair">
        <a class="button secondary" href="{{.ShortcutDir}}/TailBlink-Send.shortcut">安裝「傳送」</a>
        <a class="button secondary" href="{{.ShortcutDir}}/TailBlink-Pull.shortcut">安裝「取回」</a>
      </div>
      <p>請勿從尚未更新的電腦重裝捷徑，否則會換回舊版。</p>
      {{else}}
      <p class="notice">這個開發版本尚未內含可安裝的捷徑。</p>
      {{end}}
    </section>
    <p class="foot">{{if .Temporary}}這台電腦使用 Cloudflare 臨時隧道，電腦或隧道重新啟動後須重新掃碼加入。{{end}}此頁只能加入一次，並於 {{.ExpiresAtText}} 失效。</p>
  </section>
</main>
<script>
document.getElementById('copy').addEventListener('click', async () => {
  const result = document.getElementById('result');
  const payload = document.getElementById('payload');
  try {
    await navigator.clipboard.writeText(payload.textContent);
    result.classList.add('done');
    result.textContent = '已複製。請打開「捷徑」，執行「TailBlink：取回」。';
  } catch (_) {
    result.classList.remove('done');
    payload.hidden = false;
    result.textContent = '無法自動複製，請長按下方文字全選後拷貝，再執行「TailBlink：取回」。';
  }
});
</script>` + pageShellEnd))

var expiredPage = template.Must(template.New("expired").Parse(pageShellStart + `
<main class="shell"><section class="glass hero compact">
  <div class="brand"><span class="mark">T</span><span>TailBlink</span></div>
  <p class="eyebrow">安全連結已關閉</p>
  <h1>配對頁已失效。</h1>
  <p class="lead">若剛才已成功加入，不需再做任何事。否則請在電腦的 TailBlink 設定頁產生新的 QR，再掃描一次。</p>
</section></main>` + pageShellEnd))

var dashboardPage = template.Must(template.New("dashboard").Parse(pageShellStart + `
<main class="shell wide">
  <section class="glass dashboard">
    <header><div class="brand"><span class="mark">T</span><span>TailBlink</span></div><span class="badge">{{.AgentVersion}}</span></header>
    {{if .Configure}}
    <p class="lead">{{if eq .Mode "choose"}}你想如何連接裝置？{{else if eq .Mode "simple"}}目前使用簡易連線服務。{{else}}目前使用自己的 Tailscale。{{end}}</p>
    {{if .ConnectionMessage}}<p class="notice" role="status">{{.ConnectionMessage}}</p>{{end}}
    <form method="post" action="{{.ActionPath}}" class="stack">
      <button class="button secondary" name="action" value="tailscale">使用現有 Tailscale</button>
      <button class="button secondary" name="action" value="simple">使用簡易連線／重新連接</button>
    </form>
    {{end}}
    {{if eq .Mode "choose"}}
      <p class="foot">這台電腦已有 Tailscale 就沿用；沒有則選簡易連線。只會啟用你選擇的入口。兩種方式的 iPhone／iPad 都須先安裝 Tailscale App。</p>
    {{else if eq .Mode "simple"}}
      <p class="lead">{{if .SimplePaired}}本次通道已配對。{{else}}尚未連接手機。{{end}}用 iPhone 相機掃描 QR，再按「加入這台電腦」。</p>
      <p class="notice">臨時隧道使用 Cloudflare HTTPS 代理。電腦或隧道重新啟動後須重新掃碼加入；Cloudflare 不保證臨時隧道可用率。</p>
      <form method="post" action="{{.ActionPath}}" class="stack">
        <button class="button primary" name="action" value="pair" {{if .SimplePaired}}onclick="return confirm('新手機完成配對後會取代舊手機，繼續嗎？')"{{end}}>連接手機／產生新 QR</button>
        <button class="button danger" name="action" value="revoke" onclick="return confirm('確定解除手機連接？')">解除手機連接</button>
      </form>
      {{if .PairingURL}}<div class="qr-wrap"><img class="qr" src="{{.QRCode}}" alt="TailBlink 簡易連線配對 QR"><span>此 QR 於 {{.ExpiresAtText}} 失效</span></div>{{end}}
    {{else if .PairingURL}}
    <div class="grid">
      <div class="copy">
        <p class="eyebrow">{{.DeviceName}}</p>
        <h1>掃一次就加入。</h1>
        <p class="lead">用 iPhone 相機掃描 QR，再按「加入這台電腦」。所有電腦共用同樣兩支捷徑，已裝過就不必再裝。</p>
        <div class="status-list">
          <div><span>Tailnet 位址</span><strong>{{.DNSName}}</strong></div>
          <div><span>桌面剪貼簿</span><strong class="{{if .ClipboardAvailable}}ok{{else}}warn{{end}}">{{if .ClipboardAvailable}}可使用{{else}}目前不可使用{{end}}</strong></div>
          <div><span>捷徑檔案</span><strong class="{{if .ShortcutsReady}}ok{{else}}warn{{end}}">{{if .ShortcutsReady}}已就緒{{else}}尚未內含{{end}}</strong></div>
        </div>
        <form method="post" action="{{.RotatePath}}" onsubmit="return rotatePairing(this)">
          <button class="button danger" type="submit">撤銷舊配對並建立新 QR</button>
        </form>
        <p class="foot">每個 QR 只能加入一次，並於 {{.ExpiresAtText}} 失效；重新整理此頁會產生新的 QR。HTTPS 憑證會讓上方完整 ts.net 名稱出現在公開的 Certificate Transparency 紀錄。</p>
      </div>
      <div class="qr-wrap"><img class="qr" src="{{.QRCode}}" alt="TailBlink 限時配對 QR"><span>使用 iPhone 相機掃描</span></div>
    </div>
    {{else}}
      <p class="notice">請確認 Tailscale 已登入並連線，再重新選擇入口。</p>
    {{end}}
  </section>
</main><script>
function rotatePairing(form) {
  if (!confirm('已加入這台電腦的手機都會失效，須重新掃碼加入。確定要撤銷嗎？')) return false;
  const button = form.querySelector('button');
  button.disabled = true;
  button.textContent = '正在建立新配對…';
  return true;
}
</script>` + pageShellEnd))

const pageShellStart = `<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><title>TailBlink</title><style>
:root{color-scheme:light;--ink:#17202b;--muted:#637083;--line:rgba(255,255,255,.72);--glass:rgba(255,255,255,.69);--blue:#087cff;--ok:#087a55;--warn:#a45b00}*{box-sizing:border-box}body{margin:0;min-height:100vh;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:var(--ink);background:radial-gradient(circle at 12% 0%,#dff4ff 0,transparent 38%),radial-gradient(circle at 92% 90%,#e9e2ff 0,transparent 42%),#f4f7fb}.shell{min-height:100vh;display:grid;place-items:center;padding:24px}.shell.wide{padding:36px}.glass{width:min(100%,540px);background:var(--glass);border:1px solid var(--line);box-shadow:0 24px 70px rgba(53,72,98,.17),inset 0 1px 0 rgba(255,255,255,.9);backdrop-filter:blur(28px) saturate(145%);-webkit-backdrop-filter:blur(28px) saturate(145%);border-radius:30px}.hero{padding:34px}.hero.compact{padding-bottom:40px}.brand{display:flex;align-items:center;gap:10px;font-weight:680;letter-spacing:-.02em}.mark{display:grid;place-items:center;width:32px;height:32px;border-radius:10px;color:white;background:linear-gradient(145deg,#2797ff,#6558ff);box-shadow:inset 0 1px 0 rgba(255,255,255,.45),0 6px 16px rgba(42,111,238,.25)}.eyebrow{margin:36px 0 9px;color:var(--blue);font-size:14px;font-weight:700}h1{font-size:clamp(32px,8vw,48px);line-height:1.02;letter-spacing:-.05em;margin:0;max-width:720px}.lead{color:var(--muted);font-size:17px;line-height:1.55;margin:20px 0 26px}.stack{display:grid;gap:11px}.button{appearance:none;width:100%;border:0;border-radius:16px;padding:15px 18px;font:inherit;font-weight:650;text-align:center;text-decoration:none;cursor:pointer;transition:transform .15s,opacity .15s}.button:active{transform:scale(.985)}.button:disabled{opacity:.66;cursor:wait}.primary{background:#111b29;color:#fff}.secondary{background:rgba(255,255,255,.76);color:#17202b;border:1px solid rgba(108,128,155,.16)}.danger{margin-top:14px;background:transparent;color:#b13b45;border:1px solid rgba(177,59,69,.18)}.result{min-height:24px;margin:14px 2px 0;color:var(--muted);font-size:14px;line-height:1.45}.result.done{color:var(--ok)}.device{overflow-wrap:anywhere}.payload{display:block;margin-top:12px;padding:12px;border-radius:12px;background:#fff;font-size:12px;overflow-wrap:anywhere;-webkit-user-select:all;user-select:all}.payload[hidden]{display:none}.first-use{margin-top:26px;padding-top:22px;border-top:1px solid rgba(108,128,155,.2);color:var(--muted);font-size:14px;line-height:1.5}.first-use h2{margin:0;color:var(--ink);font-size:15px}.first-use p{margin:8px 0 12px}.first-use .button{padding:12px 10px;font-size:15px}.pair{display:grid;grid-template-columns:1fr 1fr;gap:10px}.foot{margin:18px 2px 0;color:#778395;font-size:12px;line-height:1.45}.notice{padding:16px;border-radius:16px;background:#fff3dc;color:#794c0c;line-height:1.5}.dashboard{width:min(100%,940px);padding:30px}.dashboard header{display:flex;justify-content:space-between;align-items:center}.badge{padding:7px 10px;border-radius:999px;background:rgba(255,255,255,.62);font-size:12px;color:var(--muted)}.grid{display:grid;grid-template-columns:minmax(0,1fr) 330px;gap:54px;align-items:center;padding:28px 6px 8px}.status-list{display:grid;gap:1px;overflow:hidden;border-radius:18px;background:rgba(121,139,164,.14)}.status-list div{display:flex;justify-content:space-between;gap:20px;padding:13px 15px;background:rgba(255,255,255,.7);font-size:14px}.status-list span{color:var(--muted)}.status-list strong{max-width:65%;overflow-wrap:anywhere;text-align:right}.ok{color:var(--ok)}.warn{color:var(--warn)}.qr-wrap{display:grid;justify-items:center;gap:13px;color:var(--muted);font-size:13px}.qr{display:block;width:100%;max-width:330px;border-radius:24px;background:#fff;padding:14px;box-shadow:0 18px 40px rgba(44,63,88,.14)}@media(max-width:760px){.shell.wide{padding:18px}.dashboard{padding:24px}.grid{grid-template-columns:1fr;gap:30px}.qr-wrap{order:-1}.qr{max-width:280px}.dashboard h1{font-size:38px}.dashboard .eyebrow{margin-top:14px}}@media(prefers-reduced-motion:reduce){*{scroll-behavior:auto!important;transition:none!important}}
</style></head><body>`

const pageShellEnd = `</body></html>`
