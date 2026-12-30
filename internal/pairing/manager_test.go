package pairing

import (
	"encoding/json"
	"errors"
	"testing"
	"time"

	"github.com/kuanfu0430/tailblink/internal/config"
)

const testBaseURL = "https://work-pc.example.ts.net/tailblink/v1"

func TestInviteFormatAndURL(t *testing.T) {
	invite, err := NewManager().Create(testBaseURL)
	if err != nil {
		t.Fatal(err)
	}
	if len(invite.Ticket) != 43 || !config.ValidToken(invite.Ticket) {
		t.Fatalf("票券必須是 256-bit base64url：%q", invite.Ticket)
	}
	if invite.SetupURL() != "https://work-pc.example.ts.net/tailblink/setup/"+invite.Ticket {
		t.Fatalf("配對頁網址錯誤：%s", invite.SetupURL())
	}
	data, _ := json.Marshal(invite)
	want := `{"version":2,"transport":"tailscale","base_url":"` + testBaseURL + `","ticket":"` + invite.Ticket + `"}`
	if string(data) != want {
		t.Fatalf("配對資料=%s", data)
	}
}

func TestTicketIsSingleUseAndExpires(t *testing.T) {
	m := NewManager()
	now := time.Date(2026, 12, 30, 12, 0, 0, 0, time.UTC)
	m.now = func() time.Time { return now }
	first, _ := m.Create(testBaseURL)
	second, _ := m.Create(testBaseURL)

	if got, err := m.Redeem(first.Ticket); err != nil || got != first {
		t.Fatalf("有效票券應可兌換：%v %v", got, err)
	}
	if _, err := m.Redeem(first.Ticket); !errors.Is(err, ErrInvalidTicket) {
		t.Fatal("票券不得重複兌換")
	}
	if _, used, ok := m.Get(first.Ticket); !used || !ok {
		t.Fatal("已使用的邀請應保留到過期，供頁面下載捷徑")
	}
	if _, used, ok := m.Get(second.Ticket); used || !ok {
		t.Fatal("新 QR 不應影響另一張未使用的票券")
	}

	now = now.Add(Lifetime)
	if _, err := m.Redeem(second.Ticket); !errors.Is(err, ErrInvalidTicket) {
		t.Fatal("到期票券不得兌換")
	}
	if _, _, ok := m.Get(second.Ticket); ok {
		t.Fatal("到期邀請不應可讀取")
	}
	third, _ := m.Create(testBaseURL)
	if len(m.issued) != 1 {
		t.Fatalf("過期邀請未清除：%d", len(m.issued))
	}
	m.Clear()
	if _, err := m.Redeem(third.Ticket); !errors.Is(err, ErrInvalidTicket) {
		t.Fatal("清除後票券仍可用")
	}
	if _, err := m.Redeem(""); !errors.Is(err, ErrInvalidTicket) {
		t.Fatal("空票券不得兌換")
	}
}

func TestRejectUnsafeBaseURL(t *testing.T) {
	for _, rawURL := range []string{
		"http://work-pc.example.ts.net/tailblink/v1",
		"https://example.com/tailblink/v1",
		"https://work-pc.example.ts.net/other",
		"https://work-pc.example.ts.net/tailblink/v1?token=x",
	} {
		if _, err := NewManager().Create(rawURL); !errors.Is(err, ErrInvalidBaseURL) {
			t.Fatalf("應拒絕 %s", rawURL)
		}
	}
}
