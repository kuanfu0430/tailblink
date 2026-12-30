package pairing

import (
	"errors"
	"net/url"
	"slices"
	"strings"
	"sync"
	"time"
)

// Lifetime 是 Tailscale 入口配對頁與票券共用的效期。
const Lifetime = 15 * time.Minute

var ErrInvalidBaseURL = errors.New("配對網址必須是 HTTPS 的 ts.net 網址")

type issuedInvite struct {
	Invite
	used bool
}

// Manager 保存 Tailscale 入口尚未過期的邀請。設定頁每次更新都會產生新 QR，
// 較早掃描的手機仍可在效期內完成配對，因此同時允許多筆。
type Manager struct {
	mu     sync.Mutex
	issued []*issuedInvite
	now    func() time.Time
}

func NewManager() *Manager { return &Manager{now: time.Now} }

func (m *Manager) Create(baseURL string) (Invite, error) {
	if err := validateBaseURL(baseURL); err != nil {
		return Invite{}, err
	}
	now := m.now()
	invite, err := NewInvite(TransportTailscale, baseURL, now.Add(Lifetime))
	if err != nil {
		return Invite{}, err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	m.issued = slices.DeleteFunc(m.issued, func(i *issuedInvite) bool { return !i.Valid(now) })
	m.issued = append(m.issued, &issuedInvite{Invite: invite})
	return invite, nil
}

// Get 供配對頁查詢。used 的票券不能再配對，但仍開著的頁面可在效期內下載捷徑。
func (m *Manager) Get(ticket string) (invite Invite, used, ok bool) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if found := m.findLocked(ticket); found != nil {
		return found.Invite, found.used, true
	}
	return Invite{}, false, false
}

// Redeem 消耗票券；同一張只會成功一次。
func (m *Manager) Redeem(ticket string) (Invite, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	found := m.findLocked(ticket)
	if found == nil || found.used {
		return Invite{}, ErrInvalidTicket
	}
	found.used = true
	return found.Invite, nil
}

// Clear 使所有尚未過期的邀請失效。
func (m *Manager) Clear() {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.issued = nil
}

func (m *Manager) findLocked(ticket string) *issuedInvite {
	now := m.now()
	for _, invite := range m.issued {
		if invite.Accepts(ticket, now) {
			return invite
		}
	}
	return nil
}

func validateBaseURL(baseURL string) error {
	u, err := url.Parse(baseURL)
	if err != nil || u.Scheme != "https" || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
		return ErrInvalidBaseURL
	}
	if !strings.HasSuffix(strings.ToLower(u.Hostname()), ".ts.net") || u.Path != "/tailblink/v1" {
		return ErrInvalidBaseURL
	}
	return nil
}
