package simple

import (
	"net/http"
	"strings"

	"github.com/kuanfu0430/tailblink/internal/webui"
	shortcutassets "github.com/kuanfu0430/tailblink/shortcuts"
)

var shortcuts = webui.ShortcutAssets{Send: shortcutassets.Send, Pull: shortcutassets.Pull}

func (s *Service) pageLocked(w http.ResponseWriter, r *http.Request) {
	if name, ok := strings.CutPrefix(r.URL.Path, "/shortcuts/"); ok {
		webui.ServeShortcut(w, name, shortcuts)
		return
	}
	if !s.invite.Accepts(strings.TrimPrefix(r.URL.Path, "/setup/"), s.now()) {
		webui.RenderExpiredPage(w)
		return
	}
	webui.RenderPairingPage(w, webui.PairingPage{
		DeviceName: s.configLocked().PublicName(), Invite: s.invite, ShortcutDir: "/shortcuts", AssetsReady: shortcuts.Ready(),
	})
}
