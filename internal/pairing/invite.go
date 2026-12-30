// Package pairing 管理兩種連線共用的一次性配對票券。
package pairing

import (
	"crypto/subtle"
	"errors"
	"strings"
	"time"

	"github.com/kuanfu0430/tailblink/internal/config"
)

// Version 是配對資料、請求與回應共用的格式版本。
const Version = 2

const (
	TransportTailscale  = "tailscale"
	TransportCloudflare = "cloudflare"
)

var ErrInvalidTicket = errors.New("配對票券錯誤、過期或已使用")

// Invite 是一次配對邀請；其 JSON 就是配對頁交給捷徑的配對資料，不含長期憑證。
type Invite struct {
	Version   int       `json:"version"`
	Transport string    `json:"transport"`
	BaseURL   string    `json:"base_url"`
	Ticket    string    `json:"ticket"`
	ExpiresAt time.Time `json:"-"`
}

func NewInvite(transport, baseURL string, expiresAt time.Time) (Invite, error) {
	ticket, err := config.GenerateToken()
	if err != nil {
		return Invite{}, err
	}
	return Invite{Version: Version, Transport: transport, BaseURL: baseURL, Ticket: ticket, ExpiresAt: expiresAt}, nil
}

// SetupURL 是 QR 內的配對頁網址。
func (i Invite) SetupURL() string {
	return strings.TrimSuffix(i.BaseURL, "/v1") + "/setup/" + i.Ticket
}

// Valid 表示邀請存在且未過期。
func (i Invite) Valid(now time.Time) bool {
	return i.Ticket != "" && now.Before(i.ExpiresAt)
}

// Accepts 以固定時間比對票券，並檢查效期。
func (i Invite) Accepts(ticket string, now time.Time) bool {
	return i.Valid(now) && subtle.ConstantTimeCompare([]byte(ticket), []byte(i.Ticket)) == 1
}
