// testhost 供 macOS 原生捷徑整合測試：在 127.0.0.1 模擬多台 Tailscale（A）與簡易連線（B）電腦。
// 使用正式的 API、配對處理與記憶體剪貼簿，不接桌面剪貼簿，也不建立真實隧道。
package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"html"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/signal"
	"regexp"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/kuanfu0430/tailblink/internal/api"
	"github.com/kuanfu0430/tailblink/internal/clipboard"
	"github.com/kuanfu0430/tailblink/internal/config"
	"github.com/kuanfu0430/tailblink/internal/pairing"
	"github.com/kuanfu0430/tailblink/internal/webui"
)

// decoyURL 放在配對回應裡；捷徑若採納它而不是自己驗證過的網址，後續傳送就會失敗。
const decoyURL = "https://response.invalid/v1"

// simpleLifetime 與 internal/simple 的 inviteLifetime 相同；該常數未匯出，由 tests/test_build.py 核對。
const simpleLifetime = 5 * time.Minute

// joinLink 從正式配對頁取出「加入這台電腦」的連結。
var joinLink = regexp.MustCompile(`href="(shortcuts:[^"]+)"`)

type computer struct {
	mu        sync.Mutex
	cfg       config.Config
	transport string
	baseURL   string
	invite    pairing.Invite
	errorPage bool
	pairGate  chan struct{} // 非 nil 時 /pair 等到關閉才處理，供測試在配對期間更換剪貼簿
	requests  []string
	memory    *clipboard.Memory
	server    *http.Server
}

func (c *computer) Snapshot() config.Config {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.cfg
}

func (c *computer) redeem(ticket string) (pairing.Invite, config.Config, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if !c.invite.Accepts(ticket, time.Now()) {
		return pairing.Invite{}, config.Config{}, pairing.ErrInvalidTicket
	}
	// 與 internal/simple 相同：簡易連線每次兌換都換新憑證，Tailscale 沿用。
	if c.transport == pairing.TransportCloudflare {
		token, err := config.GenerateToken()
		if err != nil {
			return pairing.Invite{}, config.Config{}, err
		}
		c.cfg.PairingToken = token
	}
	answer := c.invite
	answer.BaseURL = decoyURL
	c.invite = pairing.Invite{}
	return answer, c.cfg, nil
}

// start 開始監聽新的空閒埠，網址因此改變；簡易連線同時更換憑證，與重啟隧道相同。
func (c *computer) start(name, transport string) error {
	c.stop()
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return err
	}
	token, err := config.GenerateToken()
	if err != nil {
		return err
	}
	prefix := ""
	if transport == pairing.TransportTailscale {
		prefix = "/tailblink"
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	c.cfg.DeviceName, c.transport = name, transport
	if c.cfg.PairingToken == "" || transport == pairing.TransportCloudflare {
		c.cfg.PairingToken = token
	}
	c.baseURL = "http://" + listener.Addr().String() + prefix + "/v1"
	c.invite = pairing.Invite{}
	mux := http.NewServeMux()
	mux.Handle("/v1/pair", api.NewPairHandler(c.redeem))
	mux.Handle("/", api.New(api.Options{Config: c, Clipboard: c.memory, RateLimit: 10000}).Handler())
	c.server = &http.Server{ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 30 * time.Second, WriteTimeout: 30 * time.Second,
		Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			c.mu.Lock()
			c.requests = append(c.requests, r.Method+" "+strings.TrimPrefix(r.URL.Path, prefix))
			failed, gate := c.errorPage, c.pairGate
			c.mu.Unlock()
			if gate != nil && strings.HasSuffix(r.URL.Path, "/pair") {
				select {
				case <-gate:
				case <-r.Context().Done():
					return
				}
			}
			if failed {
				w.Header().Set("Content-Type", "text/html; charset=UTF-8")
				w.WriteHeader(530)
				io.WriteString(w, "<!doctype html><title>Error 1033</title><h1>Cloudflare Tunnel error</h1>")
				return
			}
			http.StripPrefix(prefix, mux).ServeHTTP(w, r)
		})}
	go c.server.Serve(listener)
	return nil
}

func (c *computer) stop() {
	c.mu.Lock()
	server := c.server
	c.server = nil
	c.mu.Unlock()
	if server != nil {
		server.Close()
	}
}

type command struct {
	Action    string `json:"action"`
	ID        string `json:"id"`
	Name      string `json:"name"`
	Transport string `json:"transport"`
	Text      string `json:"text"`
	Expired   bool   `json:"expired"`
	On        bool   `json:"on"`
}

type fleet struct {
	mu        sync.Mutex
	computers map[string]*computer
}

// run 執行測試程式的一個指令，並回傳該電腦目前的狀態。
func (f *fleet) run(ctx context.Context, in command) (any, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	c := f.computers[in.ID]
	if c == nil {
		if in.Action != "start" {
			return nil, fmt.Errorf("沒有電腦 %q", in.ID)
		}
		c = &computer{memory: clipboard.NewMemory(), cfg: config.Config{Version: config.CurrentVersion, DeviceID: in.ID}}
		f.computers[in.ID] = c
	}
	switch in.Action {
	case "start":
		if err := c.start(in.Name, in.Transport); err != nil {
			return nil, err
		}
	case "stop":
		c.stop()
	case "invite":
		lifetime := pairing.Lifetime
		if c.transport == pairing.TransportCloudflare {
			lifetime = simpleLifetime
		}
		expires := time.Now().Add(lifetime)
		if in.Expired {
			expires = time.Now().Add(-time.Second)
		}
		invite, err := pairing.NewInvite(c.transport, c.baseURL, expires)
		if err != nil {
			return nil, err
		}
		c.mu.Lock()
		c.invite = invite
		c.mu.Unlock()
		page := httptest.NewRecorder()
		webui.RenderPairingPage(page, webui.PairingPage{Invite: invite})
		link := joinLink.FindStringSubmatch(page.Body.String())
		if link == nil {
			return nil, errors.New("配對頁沒有加入連結")
		}
		return map[string]any{"invite": invite, "setup_url": invite.SetupURL(), "join_link": html.UnescapeString(link[1])}, nil
	case "hold-pair":
		c.mu.Lock()
		if in.On {
			c.pairGate = make(chan struct{})
		} else if c.pairGate != nil {
			close(c.pairGate)
			c.pairGate = nil
		}
		c.mu.Unlock()
	case "error-page":
		c.mu.Lock()
		c.errorPage = in.On
		c.mu.Unlock()
	case "revoke":
		token, err := config.GenerateToken()
		if err != nil {
			return nil, err
		}
		c.mu.Lock()
		c.cfg.PairingToken = token
		c.mu.Unlock()
	case "set-text":
		if err := c.memory.WriteText(ctx, in.Text); err != nil {
			return nil, err
		}
		c.mu.Lock()
		c.requests = nil
		c.mu.Unlock()
	case "state":
	default:
		return nil, fmt.Errorf("未知指令 %q", in.Action)
	}
	text, err := c.memory.ReadText(ctx)
	if err != nil && !errors.Is(err, clipboard.ErrNoText) {
		return nil, err
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	return map[string]any{"text": text, "requests": append([]string{}, c.requests...),
		"base_url": c.baseURL, "token": c.cfg.PairingToken}, nil
}

func main() {
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		panic(err)
	}
	f := &fleet{computers: map[string]*computer{}}
	control := &http.Server{ReadHeaderTimeout: 5 * time.Second, Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var in command
		if r.Method != http.MethodPost || json.NewDecoder(http.MaxBytesReader(w, r.Body, 8<<20)).Decode(&in) != nil {
			http.Error(w, "指令格式錯誤", http.StatusBadRequest)
			return
		}
		out, err := f.run(r.Context(), in)
		if err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		json.NewEncoder(w).Encode(out)
	})}
	// 測試程式從第一行取得控制網址；各台電腦的埠由 start 指令回傳。
	fmt.Println("http://" + listener.Addr().String())
	go func() {
		<-ctx.Done()
		f.mu.Lock()
		defer f.mu.Unlock()
		for _, c := range f.computers {
			c.stop()
		}
		control.Close()
	}()
	if err := control.Serve(listener); err != http.ErrServerClosed {
		panic(err)
	}
}
