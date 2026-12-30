# TailBlink

TailBlink 是透過 Tailscale 私有網路或臨時 HTTPS 隧道，連接 iPhone 與 Windows／Linux 的輕量剪貼簿工具。手動傳送與取回目前的純文字；不保存剪貼簿歷史，也不會在背景自動傳送每次複製內容。

> 目前為未簽章的 alpha 測試版。Windows 可能顯示 SmartScreen 警告。自動化測試與交叉編譯不等於 iPhone／桌面實機驗收。

官方倉庫：[kuanfu0430/tailblink](https://github.com/kuanfu0430/tailblink)。

## 下載與安裝

目前版本：**v0.2.0-alpha.5**。請完整解壓套件，不要只取出主程式，附帶的 `tailblink-cloudflared-*` 是簡易連線所需的隧道程式。

- [Windows x64 完整安裝包](dist/TailBlink-v0.2.0-alpha.5-windows-x64.zip)（[SHA-256](dist/TailBlink-v0.2.0-alpha.5-windows-x64.zip.sha256)）：解壓後雙擊 `TailBlink.exe`。不需安裝 Go 或其他 runtime。
- [Linux x64 完整安裝包](dist/TailBlink-v0.2.0-alpha.5-linux-x64.tar.gz)（[SHA-256](dist/TailBlink-v0.2.0-alpha.5-linux-x64.tar.gz.sha256)）：在 Debian 13／Ubuntu 26.04 的 GNOME Wayland 桌面解壓後執行 `bash install.sh`；安裝器按需安裝 `wl-clipboard` 並建立使用者服務。

> 本頁說明的是下一版 alpha.6 的使用方式：兩支捷徑就能操作所有電腦。alpha.6 尚未提供下載；上方的 alpha.5 仍是每種連線各用一組捷徑，請依套件內的說明與配對頁操作。

alpha.5 修正「每次重開機都要重新配對」：原因是更名前的舊版仍設為開機自啟，開機時搶走 TailBlink 的連接埠。新版啟動時會自動停用舊版自啟並結束舊版程式。從 alpha.3／alpha.4 升級請完整解壓並雙擊新版 EXE；配對與手機捷徑都保留，不需重新配對。

套件內 `SHA256SUMS.txt` 涵蓋全部附帶檔案；`SOURCE.txt` 記錄建置所用的原始碼 commit。

## 加入電腦

iPhone 只需要「TailBlink：傳送」與「TailBlink：取回」兩支捷徑，不論有幾台電腦、用哪種連線都一樣。

**手機準備：** 先從 App Store 安裝 Tailscale App。電腦使用簡易連線時，手機也需要安裝。

**電腦選一種連線方式：**

- **使用現有 Tailscale：** 電腦與 iPhone 都登入同一個 Tailscale 網路並連線，再依設定頁的畫面完成設定。
- **使用簡易連線：** 電腦不需要 Tailscale。按下後等候臨時網址就緒。

**用手機加入：**

1. 用 iPhone 相機掃描電腦上的 QR。
2. 第一次使用時，在開啟的頁面安裝「傳送」與「取回」兩支捷徑。之後加入其他電腦不必再裝。
3. 按「加入這台電腦」，看到「已加入〈電腦名稱〉」的通知就完成了。

按鈕沒有反應時，改按「複製配對資料」，再手動執行「TailBlink：取回」。

第一次執行時，iPhone 會連續詢問數次是否允許連線與存取檔案，請都選「允許」。加入另一台電腦，或簡易連線換了新網址後，可能會再問一次。

每個 QR 只能加入一次。Tailscale 的 QR 有效 15 分鐘，簡易連線的 QR 有效 5 分鐘；過期或用過後，請在電腦上重新顯示。

簡易連線在電腦重開機、TailBlink 重啟或切換連線方式後，必須重新掃 QR。重新加入同一台電腦會更新原本的項目，不會多出一台。

電腦清單存放在 iCloud 雲碟，使用同一個 Apple 帳號的 iPhone 與 iPad 會共用，不需要各自加入。

## 日常使用

**傳送：** iPhone 複製文字後執行「TailBlink：傳送」，或從 App 的分享選單執行；之後可在電腦貼上。

**取回：** 執行「TailBlink：取回」；之後可在 iPhone 貼上電腦目前的文字。電腦沒有文字時只會通知，不會清空手機原有的剪貼簿。

只有一台電腦時直接執行。有兩台以上時，每次會先問要用哪一台；取消就不會傳送或取回任何內容。

**移除電腦：** 有兩台以上時，執行「TailBlink：取回」，選清單最後的「移除電腦…」，再選要移除的那一台。只剩一台又想停用時，在電腦的設定頁撤銷配對，再刪除手機 iCloud 雲碟的 `Shortcuts/TailBlink/hosts.txt`。

**連不上時：** 使用 Tailscale 的電腦，請確認電腦已開機，且兩端的 Tailscale 與電腦的 TailBlink 都在執行。使用簡易連線的電腦，請重新掃描電腦上的 QR。其中一台連不上不影響其他電腦，手機的剪貼簿也會保留。

重新掃描後仍連不上，或一直出現「這是舊版 TailBlink 的配對資料」時，手機剪貼簿可能還留著舊的配對資料。請先複製其他文字，再執行一次；只重新掃描不會清掉它。

捷徑提示「電腦清單已損壞」時，請重新掃描電腦上的 QR 加入；清單中少了的電腦也要重新加入。

Windows 通知區圖示可開啟設定頁、切換登入後自啟或結束程式；再次雙擊 EXE 也會開啟設定頁。移除時執行套件內的 `Uninstall-TailBlink.cmd`，確認後只移除本工具，不移除 Tailscale。Linux 使用隨附的 `uninstall.sh`。

## 從舊版升級

**從 alpha.3～alpha.5 升級到 alpha.6：**

1. 先更新每一台電腦的 TailBlink。
2. 掃描任一台已更新電腦的 QR，重新安裝「傳送」與「取回」兩支捷徑，取代手機上的舊版。
3. 逐台掃 QR，按「加入這台電腦」。舊的配對不會自動帶過來。
4. 確認新捷徑正常後，手動刪除手機上的舊檔與舊捷徑：iCloud 雲碟 `Shortcuts` 資料夾裡的 `TailBlink/config.json` 與 `TailBlink-Simple/config.json`，以及「TailBlink：簡易傳送」與「TailBlink：簡易取回」。舊的 `config.json` 仍含有可用的憑證，請不要留著。不要刪除 `TailBlink/hosts.txt`，那是新的電腦清單。

如果捷徑提示「這是舊版 TailBlink 的配對資料」，代表那台電腦還沒更新。請不要從尚未更新的電腦重新安裝捷徑。更新後仍出現時，請先複製其他文字，再執行一次。

電腦升級後，設定檔會改成新格式，不能直接換回舊版程式。

**從更名前的版本升級：** 建議先用原版附帶的解除安裝程式移除桌面端，再安裝 TailBlink。若忘了移除，TailBlink 啟動時會停用原版自啟並結束原版程式；原版的檔案與 Serve 路徑會保留。手機請移除原版捷徑，再照「加入電腦」的步驟操作。

## 範圍與隱私

支援上限 1 MiB 的 UTF-8 純文字、多行文字、Unicode、Emoji 與文字網址；iPhone 以 iOS 26 Shortcuts／Share Sheet 為測試範圍。尚未支援圖片、HTML、檔案、Taildrop、X11、原生 iOS App、自動同步及自動更新。

不建立剪貼簿歷史或離線佇列，日誌不記錄內容、token 或配對網址。Tailscale 入口僅監聽 localhost，再由 Serve 提供 tailnet 內 HTTPS；不啟用 Funnel。HTTPS 憑證的完整裝置名稱會出現在 Certificate Transparency 紀錄，設定頁會事先說明。

簡易連線使用 Cloudflare 公開 HTTPS 中繼，請求必須帶配對憑證；它**不是裝置間端到端加密**，Cloudflare 可處理傳輸內容，Quick Tunnel 也沒有可用性保證。電腦端的簡易連線憑證只存在記憶體。若臨時網址暫時無法連線，可稍後重試或換網路；程式不會自行修改 DNS。

手機的電腦清單與各台電腦的憑證，都存放在 iCloud 雲碟的 `Shortcuts/TailBlink/hosts.txt`，請勿分享這個檔案。手機或 Apple 帳號遺失時，請在每一台電腦的設定頁撤銷配對。

## 開發文件

架構、API、安全邊界、實作決策與驗收範圍見 [技術與產品規格](docs/SPEC.md)。捷徑的建置、簽署與測試見 [捷徑開發說明](shortcuts/README.md)。

## 授權與商標

本專案尚未選定開源授權；在加入 LICENSE 前，程式碼與文件不應被視為已授予通用再利用權利。

TailBlink 是獨立專案，與 Tailscale Inc. 無隸屬或官方合作關係。Tailscale、Taildrop 與 Apple Shortcuts 等名稱屬其各自權利人所有。
