package config

import (
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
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

func TestDeviceIDIsRandomAndValidated(t *testing.T) {
	first, _, err := LoadOrCreate(filepath.Join(t.TempDir(), "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	second, _, err := LoadOrCreate(filepath.Join(t.TempDir(), "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	if !specDeviceID.MatchString(first.DeviceID) || first.DeviceID == second.DeviceID {
		t.Fatalf("device_id 應各自隨機：%q %q", first.DeviceID, second.DeviceID)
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
