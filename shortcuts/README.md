# TailBlink 原生捷徑

使用者的安裝與操作方式見專案 [README](../README.md)，設計決策見 [SPEC](../docs/SPEC.md) 第 15 節。

| 檔案 | 用途 |
| --- | --- |
| `build.py` | 產生「TailBlink：傳送」與「TailBlink：取回」 |
| `hosts.py` | 電腦清單 `hosts.txt` 的讀取、更新、移除與選擇 |
| `workflow.py` | 產生捷徑動作的基本工具 |
| `sign.py` | 簽署、解封比對，並更新 `dist/` 的兩支成品與 `manifest.json` |
| `native_test.py`、`testhost/`、`testing/` | Mac 原生整合測試 |
| `tests/` | 結構與流程測試，任何平台都能執行 |

## 重建與簽署

修改產生器後，在專案根目錄執行。簽署需要已登入 iCloud 的 macOS，且 Apple 簽署服務可用：

```sh
python3 -m unittest discover -s shortcuts/tests
python3 shortcuts/sign.py
python3 shortcuts/sign.py --verify
```

`sign.py` 會先解封簽署結果，確認動作與參數都和來源相同，才更新 `dist/`。CI 不重新簽署：各平台檢查來源與成品的雜湊，macOS 另外解封比對內容。

捷徑名稱同時是配對頁的下載檔名與開啟連結的目標（`internal/webui`），兩邊必須一致；測試會檢查。

## Mac 原生整合測試

測試捷徑由正式產生器產生，只替換清單路徑、網址規則、Tailscale Connect 動作與通知輸出。`testhost` 在 127.0.0.1 模擬多台 Tailscale 與簡易連線電腦，使用記憶體剪貼簿，不建立真實隧道。

```sh
go build -o build/shortcuts/testhost ./shortcuts/testhost
python3 shortcuts/native_test.py prepare
open -a Shortcuts "build/shortcuts/native/TailBlink 測試：傳送.shortcut"
open -a Shortcuts "build/shortcuts/native/TailBlink 測試：取回.shortcut"
python3 shortcuts/native_test.py run
```

匯入兩支測試捷徑後再執行 `run`；`--only cancel,remove` 可只跑部分案例。執行的終端機需要「輔助使用」權限，測試才能操作清單，並允許測試捷徑自己的權限詢問。

測試期間會使用 Mac 剪貼簿，請勿同時複製貼上；結束或失敗時會還原原有內容，並刪除 iCloud 雲碟的 `TailBlink-Native-Test` 資料夾。測試捷徑請自行從「捷徑」App 刪除。

Mac 原生測試通過，不代表 iPhone、Tailscale 網路或 Cloudflare 隧道已通過實機驗收。
