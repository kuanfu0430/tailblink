#!/usr/bin/env python3
"""產生「TailBlink：傳送」與「TailBlink：取回」；只在建置電腦執行 Python，手機不需額外 App。"""
from __future__ import annotations

import argparse
import plistlib
from pathlib import Path
from urllib.parse import quote

from hosts import DEVICE_ID_PATTERN, NAME_PATTERN, TOKEN, TOKEN_PATTERN, HostsWorkflow
from workflow import SHORTCUT_INPUT, rich

ROOT = Path(__file__).resolve().parent
DIRECTIONS = ("send", "pull")
# 名稱同時是配對頁的下載檔名與 shortcuts:// 連結目標（internal/webui），不可單獨更改。
NAMES = {"send": "TailBlink：傳送", "pull": "TailBlink：取回"}
HOSTS_PATH = "TailBlink/hosts.txt"
# 每種連線方式只接受自己的網址；憑證不會送往其他網域。
TARGETS = {
    "tailscale": r"https://[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+\.ts\.net/tailblink/v1",
    "cloudflare": r"https://[a-z0-9]+(?:-[a-z0-9]+)*\.trycloudflare\.com/v1",
}
# 只用來辨識配對資料與憑證，欄位在解析後逐一驗證；清單檔本身也符合，因此不會被當成文字送出。
CREDENTIAL_PATTERN = r'(?s)\A\s*\{(?=.*"base_url"\s*:)(?=.*"(?:ticket|token)"\s*:).*\}\s*\z'
# 配對頁「加入這台電腦」的連結（internal/webui）：名稱與配對資料都以百分號編碼。
JOIN_LINK = (r"shortcuts://run-shortcut\?(?=(?:\S*&)?name=" + quote(NAMES["pull"]) + r")\S*"
             + quote('"ticket":"') + TOKEN + quote('"') + r"\S*")
LEGACY_PATTERN = r'(?s)\A(?!.*"ticket"\s*:).+|"version"\s*:\s*"?1"?\s*[,}]'

ADD_HELP = "還沒有電腦。請用相機掃描電腦上的 TailBlink QR，再按「加入這台電腦」。"
LEGACY_HELP = ("這是舊版 TailBlink 的配對資料。請先更新該電腦的 TailBlink，再重新掃描 QR；"
               "仍出現這個提示時，請先複製其他文字。")
LINK_HELP = "這是 TailBlink 的配對連結，沒有送出。請回到配對頁，按「加入這台電腦」。"
PAIRING_HELP = "配對資料無效，沒有加入電腦。請重新掃描電腦上的 QR。"
RESPONSE_HELP = "電腦的配對回應無效，沒有加入電腦。請重新掃描電腦上的 QR。"
SAVE_HELP = "無法保存電腦清單。請確認已開啟 iCloud 雲碟，並允許捷徑存取檔案，再重新掃描電腦上的 QR。"
REMOVE_HELP = "無法保存電腦清單。請確認已開啟 iCloud 雲碟，並允許捷徑存取檔案後再試。"
DAMAGED_HELP = "電腦清單已損壞。請重新掃描電腦上的 QR 加入；清單中少了的電腦也要重新加入。"
TAILSCALE_HELP = ("電腦回應無效。請確認電腦已開機，且 Tailscale 與 TailBlink 都在執行；"
                  "仍無法使用時，請重新掃描電腦上的 QR。")
CLOUDFLARE_HELP = "電腦回應無效，連線網址可能已更換。請重新掃描電腦上的 QR。"
REMOVE_OPTION = "移除電腦…"


class TailBlinkWorkflow(HostsWorkflow):
    def __init__(self, direction, hosts_path, targets):
        super().__init__(direction, targets)
        self.hosts_path = hosts_path
        self.target_pattern = r"\A(?:" + "|".join(rf"{key}\n{url}" for key, url in targets.items()) + r")\z"
        # 配對頁網址與 API 只差最後一段（internal/pairing 的 SetupURL）。
        setup = "|".join(url.removesuffix("/v1") for url in targets.values())
        self.pairing_link_pattern = rf"\A\s*(?:(?:{setup})/setup/{TOKEN}|{JOIN_LINK})\s*\z"

    def target(self, label, data, message):
        """取出並一起驗證連線方式與網址，兩者不相配也視為無效。"""
        transport = self.value(label + "/transport", data, "transport")
        base = self.value(label + "/base", data, "base_url")
        self.require(label + "/target", self.text(label + "/target-text", transport, "\n", base),
                     self.target_pattern, message)
        return transport, base

    def connect(self, label, transport):
        """只有 Tailscale 電腦才啟動 VPN；回傳該連線方式的錯誤提示。"""
        self.begin(label, self.match(label + "/tailscale", transport, r"\Atailscale\z"))
        self.action("io.tailscale.ipn.ios.ConnectIntent", label + "/vpn", ShowWhenRun=False,
                    AppIntentDescriptor={"TeamIdentifier": "W5364U7YZB", "BundleIdentifier": "io.tailscale.ipn.ios",
                                         "Name": "Tailscale", "AppIntentIdentifier": "ConnectIntent"})
        self.action("delay", label + "/wait", WFDelayTime=2)
        self.text(label + "/help-a", TAILSCALE_HELP)
        self.otherwise(label)
        self.text(label + "/help-b", CLOUDFLARE_HELP)
        return self.end(label)

    def set_clipboard(self, label, value):
        self.action("setclipboard", label, WFInput=value, WFLocalOnly=True)

    def clipboard_text(self, label):
        return self.action("detect.text", label + "-text", WFInput=self.action("getclipboard", label))

    def input_text(self):
        """有捷徑輸入時完全不讀剪貼簿；選單出現前就固定內容。"""
        self.begin("source", SHORTCUT_INPUT)
        self.text("shared", self.action("detect.text", "shared-text", WFInput=SHORTCUT_INPUT))
        self.otherwise("source")
        self.text("copied", self.clipboard_text("clipboard"))
        return self.end("source")

    def discard_ticket(self, label, ticket):
        """票券來自剪貼簿時清除，否則下次執行又會嘗試配對；由連結或分享帶入時不讀也不動剪貼簿。

        配對期間使用者可能已複製別的內容，所以重新讀取，仍含這張票券才清。
        ticket 須已通過 TOKEN_PATTERN，才能直接放進比對樣式。
        """
        self.begin(label, SHORTCUT_INPUT, 101)
        self.begin(label + "/still-there", self.match(label + "/found", self.clipboard_text(label + "/clipboard"), rich(ticket)))
        self.set_clipboard(label + "/clear", self.text(label + "/empty", ""))
        self.end(label + "/still-there")
        self.end(label)

    def pair(self, candidate, hosts):
        """以票券換取憑證並更新清單，然後結束；寫檔之前的任何失敗都不影響既有清單。"""
        self.begin("pair/legacy", self.match("pair/is-legacy", candidate, LEGACY_PATTERN))
        self.stop("pair/legacy", LEGACY_HELP)
        self.end("pair/legacy")
        data = self.action("detect.dictionary", "pair/data", WFInput=candidate)
        self.require("pair/version", self.value("pair/version-value", data, "version"), r"\A2\z", PAIRING_HELP)
        ticket = self.value("pair/ticket", data, "ticket")
        self.require("pair/ticket-valid", ticket, TOKEN_PATTERN, PAIRING_HELP)
        transport, base = self.target("pair", data, PAIRING_HELP)

        def discard_rejected(answer):
            """/pair 只在票券錯誤、過期或已使用時回 not_paired；其他錯誤碼的票券可能仍有效。"""
            code = self.value("pair/error-code", answer, "error.code")
            self.begin("pair/rejected", self.match("pair/is-rejected", code, r"\Anot_paired\z"))
            self.discard_ticket("pair/discard-rejected", ticket)
            self.end("pair/rejected")

        response = self.request("pair/exchange", base, "/pair", invalid=self.connect("pair/connect", transport),
                                body={"version": "2", "ticket": ticket}, rejected=discard_rejected)
        self.require("pair/response-version", self.value("pair/response-version-value", response, "version"),
                     r"\A2\z", RESPONSE_HELP)
        device_id = self.value("pair/device-id", response, "device_id")
        self.require("pair/device-id-valid", device_id, DEVICE_ID_PATTERN, RESPONSE_HELP)
        token = self.value("pair/token", response, "token")
        self.require("pair/token-valid", token, TOKEN_PATTERN, RESPONSE_HELP)
        usable = self.match("pair/usable-name", self.value("pair/name-value", response, "device_name"), NAME_PATTERN)
        self.begin("pair/name", usable)
        self.text("pair/own-name", usable)
        self.otherwise("pair/name")
        self.text("pair/default-name", "TailBlink 電腦")
        name = self.end("pair/name")
        # 保存自己驗證過的 transport 與網址，不採納回應裡的值。
        line = self.compose("pair/line", dict(device_id=device_id, device_name=name, transport=transport,
                                              base_url=base, token=token))
        self.stop_unless("pair/composed", line, RESPONSE_HELP)
        updated = self.upsert("pair/update", hosts, line, device_id)
        self.stop_unless("pair/listed-once", self.has_one("pair/one", updated, device_id), SAVE_HELP)
        self.stop_unless("pair/saved", self.save("pair/save", updated, self.hosts_path), SAVE_HELP)
        self.discard_ticket("pair/discard-used", ticket)
        self.stop("pair/done", "已加入「", name, "」")

    def remove_host(self, hosts):
        def handle(options, lines):
            line = self.pick("remove/pick", lines, self.choose("remove/choose", options, "要移除哪一台？"))
            host = self.action("detect.dictionary", "remove/host", WFInput=line)
            device_id = self.value("remove/device-id", host, "device_id")
            self.require("remove/device-id-valid", device_id, DEVICE_ID_PATTERN, DAMAGED_HELP)
            updated = self.remove("remove/update", hosts, device_id)
            self.begin("remove/remains", self.has_id("remove/still-listed", updated, device_id))
            self.stop("remove/remains", REMOVE_HELP)
            self.end("remove/remains")
            self.stop_unless("remove/saved", self.save("remove/save", updated, self.hosts_path), REMOVE_HELP)
            self.stop("remove/done", "已移除「", self.value("remove/name", host, "device_name"), "」")
        return handle

    def host(self, line):
        """驗證選到的那一行；回傳名稱、網址、憑證與錯誤提示。"""
        data = self.action("detect.dictionary", "host/data", WFInput=line)
        token = self.value("host/token", data, "token")
        self.require("host/token-valid", token, TOKEN_PATTERN, DAMAGED_HELP)
        transport, base = self.target("host", data, DAMAGED_HELP)
        name = self.value("host/name", data, "device_name")
        return name, base, token, self.connect("host/connect", transport)


def build(direction: str, *, hosts_path=HOSTS_PATH, targets=TARGETS) -> dict:
    if direction not in DIRECTIONS:
        raise ValueError(direction)
    w = TailBlinkWorkflow(direction, hosts_path, targets)
    w.action("comment", "about", WFCommentActionText=
             "TailBlink｜在 iPhone 與電腦之間傳送、取回純文字。\n"
             "加入電腦：用相機掃描電腦上的 QR，按「加入這台電腦」。\n"
             "移除電腦：執行「TailBlink：取回」，選清單最後的「移除電腦…」。")
    content = w.input_text()
    hosts = w.load("hosts", hosts_path)
    w.begin("pairing", w.match("is-pairing", content, CREDENTIAL_PATTERN))
    w.pair(content, hosts)
    w.end("pairing")
    if direction == "send":
        w.begin("pairing-link", w.match("is-pairing-link", content, w.pairing_link_pattern))
        w.stop("pairing-link", LINK_HELP)
        w.end("pairing-link")
    # 略過損壞的行會讓清單看起來只剩一台而直接送錯電腦，所以先停止。
    w.begin("damaged", w.damaged_lines("damaged-lines", hosts))
    w.stop("damaged", DAMAGED_HELP)
    w.end("damaged")
    w.stop_unless("has-hosts", w.lines("saved-hosts", hosts), ADD_HELP)
    if direction == "send":
        # 內容為空時「文字」動作仍有一個項目，不能用「沒有任何值」判斷。
        w.require("has-content", content, r"(?s)\A.", "沒有可傳送的文字。請先複製文字，或從分享選單執行。")
        name, base, token, invalid = w.host(w.select("select", hosts, "要傳到哪一台？"))
        w.request("transfer", base, "/clipboard/text", invalid=invalid, token=token, body={"text": content})
        w.notify("done", "已傳到「", name, "」")
    else:
        name, base, token, invalid = w.host(
            w.select("select", hosts, "要從哪一台取回？", REMOVE_OPTION, w.remove_host(hosts)))
        response = w.request("transfer", base, "/clipboard/text", invalid=invalid, token=token)
        received = w.value("received", response, "text")
        w.require("has-text", received, r"(?s)\A.", "電腦剪貼簿沒有文字。")
        w.set_clipboard("set-clipboard", received)
        w.notify("done", "已從「", name, "」取回")
    return {
        "WFWorkflowName": NAMES[direction],
        "WFWorkflowClientVersion": "3036.0.4.2", "WFWorkflowMinimumClientVersion": 1106,
        "WFWorkflowMinimumClientVersionString": "1106",
        "WFWorkflowIcon": {"WFWorkflowIconStartColor": 431817727, "WFWorkflowIconGlyphNumber": 61440},
        "WFWorkflowActions": w.actions,
        "WFWorkflowInputContentItemClasses": ["WFStringContentItem", "WFURLContentItem"],
        "WFWorkflowTypes": ["ActionExtension"] if direction == "send" else [],
        "WFWorkflowHasShortcutInputVariables": True,
        "WFWorkflowImportQuestions": [], "WFQuickActionSurfaces": [],
        "WFWorkflowOutputContentItemClasses": [], "WFWorkflowHasOutputFallback": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT.parent / "build" / "shortcuts")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    for direction in DIRECTIONS:
        path = args.output / f"TailBlink-{direction.title()}-unsigned.shortcut"
        path.write_bytes(plistlib.dumps(build(direction), fmt=plistlib.FMT_BINARY, sort_keys=True))
        print(path)


if __name__ == "__main__":
    main()
