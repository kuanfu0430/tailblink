package config

import (
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"sync"
	"testing"
	"unicode/utf8"
)

const testToken = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaA"

var specDeviceID = regexp.MustCompile(`^h_[0-9a-f]{32}$`)

func TestUpgradeVersion1KeepsPairingAndAddsDeviceIDOnce(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	old := `{"version":1,"device_name":"我的 \"電腦\"","tailscale_device":"work","pairing_token":"` + testToken + `","connection_mode":"simple"}`
	if err := os.WriteFile(path, []byte(old), 0o600); err != nil {
		t.Fatal(err)
	}

	// 升級途中會先用 Load 取舊 token 請舊版結束；只讀取，不得改寫舊版仍在使用的檔案。
	if cfg, err := Load(path); err != nil || cfg.PairingToken != testToken {
		t.Fatalf("應能讀取 version 1：%+v %v", cfg, err)
	}
	if data, _ := os.ReadFile(path); string(data) != old {
		t.Fatal("Load 不得改寫設定檔")
	}

	store, created, err := OpenStore(path)
	if err != nil || created {
		t.Fatalf("升級不應視為新建：created=%v err=%v", created, err)
	}
	got := store.Snapshot()
	if !specDeviceID.MatchString(got.DeviceID) {
		t.Fatalf("device_id 格式錯誤：%q", got.DeviceID)
	}
	want := Config{Version: 2, DeviceID: got.DeviceID, DeviceName: `我的 "電腦"`, TailscaleDevice: "work", PairingToken: testToken, ConnectionMode: "simple"}
	if got != want {
		t.Fatalf("升級改動了既有設定：%+v", got)
	}
	upgraded, _ := os.ReadFile(path)
	if !strings.Contains(string(upgraded), `"version": 2`) || !strings.Contains(string(upgraded), got.DeviceID) {
		t.Fatalf("升級結果未存檔：%s", upgraded)
	}

	again, _, err := OpenStore(path)
	if err != nil || again.Snapshot() != got {
		t.Fatalf("再次開啟應維持同一 device_id：%+v %v", again.Snapshot(), err)
	}
	if data, _ := os.ReadFile(path); string(data) != string(upgraded) {
		t.Fatal("已升級的設定不應再次改寫")
	}
}

func TestDeviceIDIsUniquePerInstallAndValidated(t *testing.T) {
	first, _, err := LoadOrCreate(filepath.Join(t.TempDir(), "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	second, _, err := LoadOrCreate(filepath.Join(t.TempDir(), "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	if !specDeviceID.MatchString(first.DeviceID) || first.DeviceID == second.DeviceID {
		t.Fatalf("每次安裝的 device_id 應不同：%q %q", first.DeviceID, second.DeviceID)
	}
	path := filepath.Join(t.TempDir(), "config.json")
	for _, id := range []string{"", "h_", "h_" + strings.Repeat("A", 32), "h_" + strings.Repeat("a", 31), "h_" + strings.Repeat("a", 33), "x_" + strings.Repeat("a", 32), "h_" + strings.Repeat("a", 32) + "\\n"} {
		body := `{"version":2,"device_id":"` + id + `","device_name":"pc","pairing_token":"` + testToken + `"}`
		if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		if _, err := Load(path); err == nil {
			t.Fatalf("應拒絕無效 device_id %q", id)
		}
	}
	// version 1 沒有 device_id 欄位，出現時視同未知欄位。
	body := `{"version":1,"device_id":"` + first.DeviceID + `","device_name":"pc","pairing_token":"` + testToken + `"}`
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := Load(path); err == nil {
		t.Fatal("version 1 不應接受 device_id")
	}
}

func writeVersion1(t *testing.T, path string) {
	t.Helper()
	body := `{"version":1,"device_name":"pc","pairing_token":"` + testToken + `"}`
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
}

// 多個程序可能同時升級同一份設定，輸掉寫檔的一方仍會使用記憶體中的值，因此每次推導都必須相同。
func TestIndependentUpgradesAgreeOnDeviceID(t *testing.T) {
	// 固定值：推導方式若改變，尚未升級與已升級的程序會各得不同結果。
	const want = "h_dd8933c244a5cb69087a4e26d88e3f90"
	for range 2 {
		path := filepath.Join(t.TempDir(), "config.json")
		writeVersion1(t, path)
		if cfg, _, err := LoadOrCreate(path); err != nil || cfg.DeviceID != want {
			t.Fatalf("獨立升級得到 %q（%v），預期 %q", cfg.DeviceID, err, want)
		}
	}

	path := filepath.Join(t.TempDir(), "config.json")
	writeVersion1(t, path)
	start := make(chan struct{})
	var wg sync.WaitGroup
	for range 16 {
		wg.Go(func() {
			<-start
			store, _, err := OpenStore(path)
			if err != nil {
				// Windows 不允許取代另一方正在讀取的檔案；該程序會啟動失敗，不會留下不同的值。
				if runtime.GOOS != "windows" {
					t.Error(err)
				}
				return
			}
			if got := store.Snapshot().DeviceID; got != want {
				t.Errorf("並行升級得到 %q", got)
			}
		})
	}
	close(start)
	wg.Wait()

	// 仍在執行的舊版 Agent 可能把設定寫回 version 1；再次升級仍須是同一台電腦。
	writeVersion1(t, path)
	if cfg, _, err := LoadOrCreate(path); err != nil || cfg.DeviceID != want {
		t.Fatalf("寫回 version 1 後再升級得到 %q（%v）", cfg.DeviceID, err)
	}
}

func TestRotatingTokenKeepsDeviceID(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	store, _, err := OpenStore(path)
	if err != nil {
		t.Fatal(err)
	}
	before := store.Snapshot()
	if err := store.Update(func(c *Config) error { return c.RotateToken() }); err != nil {
		t.Fatal(err)
	}
	reopened, _, err := OpenStore(path)
	if err != nil {
		t.Fatal(err)
	}
	for _, after := range []Config{store.Snapshot(), reopened.Snapshot()} {
		if after.PairingToken == before.PairingToken || after.DeviceID != before.DeviceID {
			t.Fatalf("輪替後 device_id 改變或 token 未更新：%+v → %+v", before, after)
		}
	}
}

func TestReadModeNeverWrites(t *testing.T) {
	path := filepath.Join(t.TempDir(), "nested", "config.json")
	if mode, err := ReadMode(path); err != nil || mode != "choose" {
		t.Fatalf("設定不存在應視為新安裝：%q %v", mode, err)
	}
	if _, err := os.Stat(filepath.Dir(path)); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("查詢連線方式不得建立設定")
	}
	path = filepath.Join(t.TempDir(), "config.json")
	writeVersion1(t, path)
	before, _ := os.ReadFile(path)
	if mode, err := ReadMode(path); err != nil || mode != "tailscale" {
		t.Fatalf("version 1 預設應為 Tailscale：%q %v", mode, err)
	}
	if after, _ := os.ReadFile(path); string(after) != string(before) {
		t.Fatalf("查詢連線方式改寫了設定：%s", after)
	}
	if err := os.WriteFile(path, []byte("{"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := ReadMode(path); err == nil {
		t.Fatal("損壞的設定應回報錯誤")
	}
}

func TestPublicNameIsSafeForTextTemplates(t *testing.T) {
	for name, want := range map[string]string{
		"工作電腦 👩‍💻":                       "工作電腦 👩‍💻",
		"Neil's $1 <PC> & Mac":           "Neil's $1 <PC> & Mac",
		`a","token":"x`:                  "a,token:x",
		`C:\pc\`:                         "C:pc",
		"a\r\nb\tc\x00d\x7fe\u0085f":     "abcdef",
		"行\u2028分\u2029隔":                "行分隔",
		"  前後空白  ":                       "前後空白",
		"\"\\\n":                         "TailBlink 電腦",
		"   ":                            "TailBlink 電腦",
		"壞\xff字":                         "壞字",
		strings.Repeat("字", 80):          strings.Repeat("字", 64),
		strings.Repeat("a", 63) + " bcd": strings.Repeat("a", 63),
	} {
		got := Config{DeviceName: name}.PublicName()
		if got != want || !utf8.ValidString(got) {
			t.Errorf("%q → %q，預期 %q", name, got, want)
		}
	}
}

func TestLoadOrCreateAndRotate(t *testing.T) {
	path := filepath.Join(t.TempDir(), "nested", "config.json")
	cfg, created, err := LoadOrCreate(path)
	if err != nil {
		t.Fatal(err)
	}
	if !created {
		t.Fatal("第一次載入應建立設定")
	}
	if !ValidToken(cfg.PairingToken) {
		t.Fatal("應建立 256-bit token")
	}
	old := cfg.PairingToken

	loaded, created, err := LoadOrCreate(path)
	if err != nil {
		t.Fatal(err)
	}
	if created || loaded.PairingToken != old {
		t.Fatal("再次載入不得輪替 token")
	}
	if err := loaded.RotateToken(); err != nil {
		t.Fatal(err)
	}
	if loaded.PairingToken == old || !ValidToken(loaded.PairingToken) {
		t.Fatal("輪替後應為新的有效 token")
	}
	if err := Save(path, loaded); err != nil {
		t.Fatal(err)
	}

	if runtime.GOOS != "windows" {
		info, err := os.Stat(path)
		if err != nil {
			t.Fatal(err)
		}
		if info.Mode().Perm() != 0o600 {
			t.Fatalf("設定權限 = %o，預期 600", info.Mode().Perm())
		}
	}
}

func TestRejectUnknownVersionAndFields(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	if err := os.WriteFile(path, []byte(`{"version":3,"device_name":"pc","pairing_token":"x"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	_, err := Load(path)
	if !errors.Is(err, ErrUnsupportedVersion) {
		t.Fatalf("預期版本錯誤，得到 %v", err)
	}

	if err := os.WriteFile(path, []byte(`{"version":1,"device_name":"pc","pairing_token":"x","secret_extra":true}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := Load(path); err == nil {
		t.Fatal("未知欄位應被拒絕")
	}

	if err := os.WriteFile(path, []byte(`{"version":1,"device_name":"pc","pairing_token":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"} {}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := Load(path); err == nil {
		t.Fatal("設定檔尾端的第二個 JSON 值應被拒絕")
	}
}

func TestStoreUpdatePersists(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	store, _, err := OpenStore(path)
	if err != nil {
		t.Fatal(err)
	}
	if err := store.Update(func(cfg *Config) error {
		cfg.DeviceName = "工作電腦"
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	loaded, err := Load(path)
	if err != nil {
		t.Fatal(err)
	}
	if loaded.DeviceName != "工作電腦" || store.Snapshot().DeviceName != "工作電腦" {
		t.Fatal("更新應同時保存至記憶體與磁碟")
	}
}

func TestStoreUpdateSkipsUnchangedConfig(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	store, _, err := OpenStore(path)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(path); err != nil {
		t.Fatal(err)
	}
	// 開設定頁會以相同值更新；不應重寫設定檔。
	device := store.Snapshot().TailscaleDevice
	if err := store.Update(func(cfg *Config) error { cfg.TailscaleDevice = device; return nil }); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(path); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("內容未變仍重寫設定檔")
	}
	if err := store.Update(func(cfg *Config) error { cfg.TailscaleDevice = "changed"; return nil }); err != nil {
		t.Fatal(err)
	}
	if loaded, err := Load(path); err != nil || loaded.TailscaleDevice != "changed" {
		t.Fatal("內容改變時應保存", err)
	}
}
