package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/kuanfu0430/tailblink/internal/agent"
	"github.com/kuanfu0430/tailblink/internal/buildinfo"
	"github.com/kuanfu0430/tailblink/internal/clipboard"
	"github.com/kuanfu0430/tailblink/internal/config"
	"github.com/kuanfu0430/tailblink/internal/logging"
	"github.com/kuanfu0430/tailblink/internal/tailscale"
	"github.com/kuanfu0430/tailblink/internal/webui"
	shortcutassets "github.com/kuanfu0430/tailblink/shortcuts"
)

func main() {
	if err := run(); err != nil {
		showFatal(err)
		os.Exit(1)
	}
}

func run() error {
	executable, err := os.Executable()
	if err != nil {
		return fmt.Errorf("找不到目前程式位置: %w", err)
	}
	ctx := context.Background()
	if len(os.Args) == 1 {
		return defaultAction(ctx, executable)
	}
	switch os.Args[1] {
	case "agent":
		return runAgent(executable)
	case "open":
		return openSettings(ctx, executable)
	case "finish-install":
		return finishInstall(ctx, executable)
	case "serve-install":
		return configureServe(ctx)
	case "serve-remove":
		return removeServe(ctx)
	case "uninstall":
		return uninstallAction(ctx, executable)
	case "version", "--version", "-version":
		fmt.Println(buildinfo.Version)
		return nil
	default:
		return fmt.Errorf("不支援的指令：%s", os.Args[1])
	}
}

func runAgent(executable string) error {
	configPath, err := config.DefaultPath()
	if err != nil {
		return err
	}
	logPath, err := logging.DefaultPath()
	if err != nil {
		return err
	}
	logger, closer, err := logging.Open(logPath)
	if err != nil {
		return err
	}
	defer closer.Close()
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	// 必須在搶埠前完成，只使用舊版自己的設定；失敗時由搶埠回報埠被占用。
	if err := retireLegacyAgent(ctx); err != nil {
		logger.Warn("legacy_retire_failed", "error", err.Error())
	}
	service, listener, err := openAgent(agent.ListenAddress, configPath, logger)
	if err != nil {
		return err
	}

	agentDone := make(chan error, 1)
	go func() { agentDone <- service.Run(ctx, listener) }()

	desktop, err := startDesktopUI(ctx, executable, stop)
	if err != nil {
		stop()
		<-agentDone
		return err
	}
	defer desktop.Close()

	select {
	case err := <-agentDone:
		return err
	case err := <-desktop.Done():
		stop()
		agentErr := <-agentDone
		if err != nil {
			return err
		}
		return agentErr
	}
}

// openAgent 先取得監聽埠，才開啟設定。只有持有埠的程序可以建立、升級或改寫設定；
// 否則啟動失敗的程序會以舊快照覆蓋執行中 Agent 剛完成的撤銷或其他變更。
func openAgent(address, configPath string, logger *slog.Logger) (*agent.Agent, net.Listener, error) {
	listener, err := agent.Listen(address)
	if err != nil {
		return nil, nil, err
	}
	store, _, err := config.OpenStore(configPath)
	if err != nil {
		listener.Close()
		return nil, nil, err
	}
	service, err := agent.New(agent.Options{
		PrepareTailnet: prepareTailnet,
		Store:          store, Clipboard: clipboard.NewSystemBackend(), Tailnet: lazyTailnet{},
		Shortcuts: webui.ShortcutAssets{Send: shortcutassets.Send, Pull: shortcutassets.Pull}, Logger: logger,
	})
	if err != nil {
		listener.Close()
		return nil, nil, err
	}
	return service, listener, nil
}

// B 與首次選擇頁不需要 Tailscale；只有 A 查詢狀態時才尋找 CLI。
type lazyTailnet struct{}

func (lazyTailnet) Status(ctx context.Context) (tailscale.Status, error) {
	client, err := tailscale.New()
	if err != nil {
		return tailscale.Status{}, err
	}
	return client.Status(ctx)
}

func configureServe(ctx context.Context) error {
	client, err := tailscale.New()
	if err != nil {
		return err
	}
	status, err := client.Status(ctx)
	if err != nil {
		return err
	}
	if _, err := client.EnsureServe(ctx); err != nil {
		return err
	}
	if err := tailscale.VerifyHealth(ctx, status); err != nil {
		return err
	}
	return nil
}

func removeServe(ctx context.Context) error {
	client, err := tailscale.New()
	if err != nil {
		return err
	}
	_, err = client.RemoveServe(ctx)
	return err
}

func openSettings(ctx context.Context, executable string) error {
	if err := ensureAgent(ctx, executable); err != nil {
		return err
	}
	configPath, err := config.DefaultPath()
	if err != nil {
		return err
	}
	cfg, err := config.Load(configPath)
	if err != nil {
		return err
	}
	requestContext, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	request, err := http.NewRequestWithContext(requestContext, http.MethodPost, "http://"+agent.ListenAddress+"/local/open-setup", nil)
	if err != nil {
		return err
	}
	request.Header.Set("Authorization", "Bearer "+cfg.PairingToken)
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		return fmt.Errorf("無法請 Agent 開啟設定頁: %w", err)
	}
	defer response.Body.Close()
	var result struct {
		OK    bool   `json:"ok"`
		URL   string `json:"url"`
		Error struct {
			Message string `json:"message"`
		} `json:"error"`
	}
	decoder := json.NewDecoder(io.LimitReader(response.Body, 32<<10))
	if err := decoder.Decode(&result); err != nil {
		return errors.New("Agent 回傳了無效的設定頁資訊")
	}
	if response.StatusCode != http.StatusOK || !result.OK {
		if strings.TrimSpace(result.Error.Message) != "" {
			return errors.New(result.Error.Message)
		}
		return fmt.Errorf("Agent 無法開啟設定頁（HTTP %d）", response.StatusCode)
	}
	if !strings.HasPrefix(result.URL, "http://127.0.0.1:") {
		return errors.New("Agent 拒絕了不安全的設定頁位址")
	}
	return openURL(result.URL)
}

const (
	agentService = "tailblink-agent"
	probeTimeout = 600 * time.Millisecond
)

func ensureAgent(ctx context.Context, executable string) error {
	if service, version, running := localAgent(ctx); running && service == agentService {
		if version == buildinfo.Version {
			return nil
		}
		configPath, err := config.DefaultPath()
		if err != nil {
			return err
		}
		if err := stopAgent(ctx, configPath); err != nil {
			return fmt.Errorf("無法結束舊版 TailBlink Agent: %w", err)
		}
	}
	if err := startDetached(executable, "agent"); err != nil {
		return fmt.Errorf("無法啟動 TailBlink Agent: %w", err)
	}
	started := func() bool {
		service, _, running := localAgent(ctx)
		return running && service == agentService
	}
	if !waitUntil(ctx, 8*time.Second, started) {
		return errors.New("Agent 未能啟動；請確認 127.0.0.1:17733 未被占用，並查看 TailBlink 日誌")
	}
	return nil
}

// localAgent 回報目前占用 Agent 埠的服務；舊版或其他版本也會回應同一個 health 格式。
func localAgent(ctx context.Context) (service, version string, running bool) {
	requestContext, cancel := context.WithTimeout(ctx, probeTimeout)
	defer cancel()
	request, err := http.NewRequestWithContext(requestContext, http.MethodGet, "http://"+agent.ListenAddress+"/v1/health", nil)
	if err != nil {
		return "", "", false
	}
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		return "", "", false
	}
	defer response.Body.Close()
	var result struct {
		Status       string `json:"status"`
		Service      string `json:"service"`
		AgentVersion string `json:"agent_version"`
	}
	if response.StatusCode != http.StatusOK ||
		json.NewDecoder(io.LimitReader(response.Body, 32<<10)).Decode(&result) != nil || result.Status != "ok" {
		return "", "", false
	}
	return result.Service, result.AgentVersion, true
}

// waitUntil 以短間隔輪詢，逾時或 context 取消時回傳 false。
func waitUntil(ctx context.Context, timeout time.Duration, done func() bool) bool {
	deadline := time.Now().Add(timeout)
	for !done() {
		if time.Now().After(deadline) {
			return false
		}
		timer := time.NewTimer(125 * time.Millisecond)
		select {
		case <-ctx.Done():
			timer.Stop()
			return false
		case <-timer.C:
		}
	}
	return true
}

// stopAgent 以該 Agent 自己設定檔內的 token 要求結束，並等到埠釋放。
func stopAgent(ctx context.Context, configPath string) error {
	cfg, err := config.Load(configPath)
	if err != nil {
		return err
	}
	requestContext, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	request, err := http.NewRequestWithContext(requestContext, http.MethodPost, "http://"+agent.ListenAddress+"/local/shutdown", nil)
	if err != nil {
		return err
	}
	request.Header.Set("Authorization", "Bearer "+cfg.PairingToken)
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		return err
	}
	response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return fmt.Errorf("Agent 停止請求回傳 HTTP %d", response.StatusCode)
	}
	stopped := func() bool {
		_, _, running := localAgent(ctx)
		return !running
	}
	if !waitUntil(ctx, 5*time.Second, stopped) {
		return errors.New("Agent 未能結束；請從工作管理員結束後再試")
	}
	return nil
}
