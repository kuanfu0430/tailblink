package api

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"strconv"
	"time"

	"github.com/kuanfu0430/tailblink/internal/config"
	"github.com/kuanfu0430/tailblink/internal/pairing"
)

const (
	maxPairBodyBytes  = 4096
	pairAttemptsLimit = 30
)

// RedeemFunc 以單一原子操作消耗票券，並回傳該邀請與此次交付的裝置設定。
// 票券無效時回傳 pairing.ErrInvalidTicket。
type RedeemFunc func(ticket string) (pairing.Invite, config.Config, error)

// NewPairHandler 處理兩種連線共用的 POST /v1/pair：以一次性票券換取憑證。
func NewPairHandler(redeem RedeemFunc) http.Handler {
	limiter := newRateLimiter(pairAttemptsLimit, time.Minute)
	return securityHeaders(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			writeError(w, http.StatusMethodNotAllowed, "method_not_allowed", "這個端點只接受 POST。")
			return
		}
		// 先於限流檢查，避免惡意網頁耗盡手機的配對額度。
		if FromBrowser(r) {
			writeError(w, http.StatusForbidden, "forbidden", "請使用 TailBlink 捷徑操作。")
			return
		}
		if !limiter.Allow() {
			writeError(w, http.StatusTooManyRequests, "rate_limited", "配對嘗試太頻繁，請稍候再試。")
			return
		}
		body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, maxPairBodyBytes))
		if err != nil {
			writeError(w, http.StatusRequestEntityTooLarge, "invalid_request", "配對資料過大或未完整傳送。")
			return
		}
		// json.Number 同時接受數字與數字字串；原生捷徑可能送出任一種。
		var request struct {
			Version json.Number `json:"version"`
			Ticket  string      `json:"ticket"`
		}
		decoder := json.NewDecoder(bytes.NewReader(body))
		decoder.DisallowUnknownFields()
		if decoder.Decode(&request) != nil || decoder.Decode(&struct{}{}) != io.EOF {
			writeError(w, http.StatusBadRequest, "invalid_request", "配對資料格式無效。")
			return
		}
		if request.Version.String() != strconv.Itoa(pairing.Version) {
			writeError(w, http.StatusBadRequest, "invalid_request", "配對版本不相容，請從這台電腦的配對頁重新安裝捷徑。")
			return
		}
		invite, cfg, err := redeem(request.Ticket)
		if errors.Is(err, pairing.ErrInvalidTicket) {
			writeError(w, http.StatusUnauthorized, "not_paired", "配對已失效，請在電腦上重新顯示配對 QR。")
			return
		}
		if err != nil {
			writeError(w, http.StatusInternalServerError, "internal_error", "TailBlink 暫時無法完成配對。")
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{
			"ok":          true,
			"version":     pairing.Version,
			"transport":   invite.Transport,
			"base_url":    invite.BaseURL,
			"device_id":   cfg.DeviceID,
			"device_name": cfg.PublicName(),
			"token":       cfg.PairingToken,
		})
	}))
}

// FromBrowser 判斷請求是否由網頁發出；原生捷徑不會帶這兩個 header。
func FromBrowser(r *http.Request) bool {
	return len(r.Header.Values("Origin")) != 0 || len(r.Header.Values("Sec-Fetch-Site")) != 0
}
