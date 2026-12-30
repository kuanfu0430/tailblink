package config

import (
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"sync"
	"unicode"
	"unicode/utf8"
)

const (
	CurrentVersion     = 2
	tokenBytes         = 32
	fallbackDeviceName = "TailBlink 電腦"
	maxPublicNameRunes = 64
	modeChoose         = "choose" // 新安裝尚未選擇連線方式
)

var deviceIDPattern = regexp.MustCompile(`\Ah_[0-9a-f]{32}\z`)

var ErrUnsupportedVersion = errors.New("不支援的設定版本")

// Config 是桌面 Agent 唯一的持久設定，不包含任何剪貼簿內容。
type Config struct {
	Version int `json:"version"`
	// DeviceID 讓手機認得同一台電腦；首次建立或升級時產生後永久保存，不是憑證，也不含硬體資訊。
	DeviceID        string `json:"device_id"`
	DeviceName      string `json:"device_name"`
	TailscaleDevice string `json:"tailscale_device,omitempty"`
	PairingToken    string `json:"pairing_token"`
	ConnectionMode  string `json:"connection_mode,omitempty"`
}

// Mode 將舊設定的缺省值視為既有 Tailscale 入口。
func (c Config) Mode() string {
	if c.ConnectionMode == "" {
		return "tailscale"
	}
	return c.ConnectionMode
}

// PublicName 是對外輸出的裝置名稱。捷徑以文字樣板組 JSON，且設定檔每行一筆，
// 因此移除引號、反斜線、控制字元與各種換行，避免名稱改變手機端的設定結構。
func (c Config) PublicName() string {
	name := strings.Map(func(r rune) rune {
		if r == '"' || r == '\\' || r == utf8.RuneError || unicode.In(r, unicode.Cc, unicode.Zl, unicode.Zp) {
			return -1
		}
		return r
	}, c.DeviceName)
	if runes := []rune(strings.TrimSpace(name)); len(runes) > maxPublicNameRunes {
		name = string(runes[:maxPublicNameRunes])
	}
	if name = strings.TrimSpace(name); name == "" {
		return fallbackDeviceName
	}
	return name
}

// Store 讓 API 與設定頁安全共享最新設定。
type Store struct {
	path   string
	mu     sync.RWMutex
	cfg    Config
	closed bool
}

func OpenStore(path string) (*Store, bool, error) {
	cfg, created, err := LoadOrCreate(path)
	if err != nil {
		return nil, false, err
	}
	return &Store{path: path, cfg: cfg}, created, nil
}

func (s *Store) Snapshot() Config {
	s.mu.RLock()
	defer s.mu.RUnlock()
	return s.cfg
}

func (s *Store) Update(update func(*Config) error) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	next := s.cfg
	if err := update(&next); err != nil {
		return err
	}
	if next == s.cfg {
		return nil
	}
	if s.closed {
		return errors.New("TailBlink 正在結束，設定未變更")
	}
	if err := Save(s.path, next); err != nil {
		return err
	}
	s.cfg = next
	return nil
}

// Close 等待進行中的寫入完成，之後拒絕變更；仍可讀取。
func (s *Store) Close() {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.closed = true
}

func DefaultPath() (string, error) {
	if runtime.GOOS == "windows" {
		base := os.Getenv("LOCALAPPDATA")
		if base == "" {
			return "", errors.New("找不到 LOCALAPPDATA")
		}
		return filepath.Join(base, "TailBlink", "config.json"), nil
	}

	base := os.Getenv("XDG_CONFIG_HOME")
	if base == "" {
		home, err := os.UserHomeDir()
		if err != nil {
			return "", fmt.Errorf("找不到使用者目錄: %w", err)
		}
		base = filepath.Join(home, ".config")
	}
	return filepath.Join(base, "tailblink", "config.json"), nil
}

// Load 只讀取，不寫檔。version 1 缺少的 device_id 只補在記憶體，由 LoadOrCreate 保存。
func Load(path string) (Config, error) {
	cfg, _, err := load(path)
	return cfg, err
}

func load(path string) (cfg Config, upgraded bool, err error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return Config{}, false, err
	}

	dec := json.NewDecoder(strings.NewReader(string(data)))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&cfg); err != nil {
		return Config{}, false, fmt.Errorf("設定檔格式無效: %w", err)
	}
	if err := ensureJSONEOF(dec); err != nil {
		return Config{}, false, err
	}
	if cfg.Version == 1 && cfg.DeviceID == "" {
		cfg.DeviceID = deriveDeviceID(cfg.PairingToken)
		cfg.Version, upgraded = CurrentVersion, true
	}
	if err := cfg.Validate(); err != nil {
		return Config{}, false, err
	}
	return cfg, upgraded, nil
}

// ReadMode 只查詢連線方式，不建立也不升級設定；檔案不存在時視同尚未選擇的新安裝。
func ReadMode(path string) (string, error) {
	cfg, err := Load(path)
	if errors.Is(err, os.ErrNotExist) {
		return modeChoose, nil
	}
	return cfg.Mode(), err
}

func LoadOrCreate(path string) (Config, bool, error) {
	cfg, upgraded, err := load(path)
	if err == nil {
		if upgraded {
			if err := Save(path, cfg); err != nil {
				return Config{}, false, err
			}
		}
		return cfg, false, nil
	}
	if !errors.Is(err, os.ErrNotExist) {
		return Config{}, false, err
	}

	hostname, hostErr := os.Hostname()
	if hostErr != nil || strings.TrimSpace(hostname) == "" {
		hostname = fallbackDeviceName
	}
	hostname = strings.TrimSuffix(strings.TrimSpace(hostname), ".")
	if dot := strings.IndexByte(hostname, '.'); dot > 0 {
		hostname = hostname[:dot]
	}

	token, err := GenerateToken()
	if err != nil {
		return Config{}, false, err
	}
	cfg = Config{
		Version:         CurrentVersion,
		DeviceID:        deriveDeviceID(token),
		DeviceName:      hostname,
		TailscaleDevice: hostname,
		PairingToken:    token,
		ConnectionMode:  modeChoose,
	}
	if err := Save(path, cfg); err != nil {
		return Config{}, false, err
	}
	return cfg, true, nil
}

func Save(path string, cfg Config) error {
	if err := cfg.Validate(); err != nil {
		return err
	}
	data, err := json.MarshalIndent(cfg, "", "  ")
	if err != nil {
		return fmt.Errorf("無法編碼設定: %w", err)
	}
	data = append(data, '\n')

	dir := filepath.Dir(path)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return fmt.Errorf("無法建立設定目錄: %w", err)
	}
	if err := os.Chmod(dir, 0o700); err != nil && runtime.GOOS != "windows" {
		return fmt.Errorf("無法限制設定目錄權限: %w", err)
	}

	tmp, err := os.CreateTemp(dir, ".config-*.tmp")
	if err != nil {
		return fmt.Errorf("無法建立暫存設定: %w", err)
	}
	tmpName := tmp.Name()
	defer os.Remove(tmpName)

	if err := tmp.Chmod(0o600); err != nil && runtime.GOOS != "windows" {
		tmp.Close()
		return fmt.Errorf("無法限制設定檔權限: %w", err)
	}
	if _, err := tmp.Write(data); err != nil {
		tmp.Close()
		return fmt.Errorf("無法寫入設定: %w", err)
	}
	if err := tmp.Sync(); err != nil {
		tmp.Close()
		return fmt.Errorf("無法同步設定: %w", err)
	}
	if err := tmp.Close(); err != nil {
		return fmt.Errorf("無法關閉設定: %w", err)
	}

	if err := replaceFile(tmpName, path); err != nil {
		return fmt.Errorf("無法套用設定: %w", err)
	}
	if err := os.Chmod(path, 0o600); err != nil && runtime.GOOS != "windows" {
		return fmt.Errorf("無法限制設定檔權限: %w", err)
	}
	return nil
}

func ensureJSONEOF(decoder *json.Decoder) error {
	var extra any
	if err := decoder.Decode(&extra); err == io.EOF {
		return nil
	} else if err != nil {
		return fmt.Errorf("設定檔格式無效: %w", err)
	}
	return errors.New("設定檔只能包含一個 JSON 物件")
}

func GenerateToken() (string, error) {
	raw := make([]byte, tokenBytes)
	if _, err := rand.Read(raw); err != nil {
		return "", fmt.Errorf("無法產生配對憑證: %w", err)
	}
	return base64.RawURLEncoding.EncodeToString(raw), nil
}

// deriveDeviceID 由當下的配對 token 單向推導裝置識別碼。多個程序可能同時升級同一份設定，
// 若各自隨機產生，記憶體與磁碟的值會不同，重啟後手機會視為另一台電腦；推導則必得相同結果，
// 不需跨程序鎖。只在首次建立或升級時呼叫，之後以存檔的值為準，輪替 token 不會改變。
// token 是 256-bit 隨機值，無法由截短的雜湊反推或窮舉，公開識別碼不會洩漏 token。
// 前綴隔離用途；改動它會使同一份舊設定得到不同識別碼。
func deriveDeviceID(token string) string {
	sum := sha256.Sum256([]byte("tailblink device_id:" + token))
	return "h_" + hex.EncodeToString(sum[:16])
}

func ValidToken(token string) bool {
	raw, err := base64.RawURLEncoding.DecodeString(token)
	return err == nil && len(raw) == tokenBytes
}

func (c Config) Validate() error {
	if c.Mode() != "tailscale" && c.Mode() != "simple" && c.Mode() != modeChoose {
		return errors.New("連線方式無效，原設定未變更")
	}
	if c.Version != CurrentVersion {
		return fmt.Errorf("%w: %d", ErrUnsupportedVersion, c.Version)
	}
	if !deviceIDPattern.MatchString(c.DeviceID) {
		return errors.New("裝置識別碼格式無效")
	}
	if strings.TrimSpace(c.DeviceName) == "" {
		return errors.New("裝置名稱不可空白")
	}
	if strings.ContainsAny(c.DeviceName, "\r\n") {
		return errors.New("裝置名稱不可包含換行")
	}
	if !ValidToken(c.PairingToken) {
		return errors.New("配對憑證格式無效")
	}
	return nil
}

func (c *Config) RotateToken() error {
	token, err := GenerateToken()
	if err != nil {
		return err
	}
	c.PairingToken = token
	return nil
}
