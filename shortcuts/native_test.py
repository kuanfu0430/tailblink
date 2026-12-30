#!/usr/bin/env python3
"""macOS 原生整合測試：prepare 產生測試捷徑，匯入後以 run 對多台模擬電腦執行。

測試捷徑由正式 builder 產生，只替換清單路徑、網址規則、Connect 動作與通知；
驗證、檔案、HTTP、清單、剪貼簿與所有分支都是正式動作。結果不代表 iPhone。
"""
from __future__ import annotations

import argparse
import json
import os
import plistlib
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from build import ADD_HELP, DAMAGED_HELP, DIRECTIONS, LINK_HELP, REMOVE_OPTION, ROOT, build
from hosts import FIELDS
from sign import command

NAMES = {"send": "TailBlink 測試：傳送", "pull": "TailBlink 測試：取回"}
HOSTS_PATH = "TailBlink-Native-Test/hosts.txt"
TARGETS = {"tailscale": r"http://127\.0\.0\.1:[0-9]+/tailblink/v1", "cloudflare": r"http://127\.0\.0\.1:[0-9]+/v1"}
ICLOUD = Path.home() / "Library/Mobile Documents/iCloud~is~workflow~my~workflows/Documents"
SEND_PROMPT, PULL_PROMPT, REMOVE_PROMPT = "要傳到哪一台？", "要從哪一台取回？", "要移除哪一台？"
UNICODE = '中文 🐾 $1 \\ "引號"\r\n第二行 https://example.com/a?q=中文&x=1#段落\n最後一行'
MEBIBYTE = 1 << 20


def native_variant(direction):
    workflow = build(direction, hosts_path=HOSTS_PATH, targets=TARGETS)
    for action in workflow["WFWorkflowActions"]:
        kind, params = action["WFWorkflowActionIdentifier"], action["WFWorkflowActionParameters"]
        if kind.endswith(".ConnectIntent"):
            action["WFWorkflowActionIdentifier"] = "is.workflow.actions.nothing"
            action["WFWorkflowActionParameters"] = {"UUID": params["UUID"]}
        if kind.endswith(".notification"):
            # 「停止並輸出」與「通知後結束」的流程相同，命令列才能取得文字。
            action["WFWorkflowActionIdentifier"] = "is.workflow.actions.output"
            action["WFWorkflowActionParameters"] = {"WFOutput": params["WFNotificationActionBody"], "UUID": params["UUID"]}
    return workflow


def prepare(output):
    output.mkdir(parents=True, exist_ok=True)
    for direction in DIRECTIONS:
        signed = output / f"{NAMES[direction]}.shortcut"
        with tempfile.TemporaryDirectory(prefix="tailblink-native-") as tmp:
            unsigned = Path(tmp) / "unsigned.shortcut"
            unsigned.write_bytes(plistlib.dumps(native_variant(direction), fmt=plistlib.FMT_BINARY, sort_keys=True))
            command(["shortcuts", "sign", "--mode", "anyone", "--input", str(unsigned), "--output", str(signed)])
        print(f"請匯入：{signed}")


class Computer:
    def __init__(self, control, tail, name, transport):
        self.control, self.id, self.name, self.transport = control, "h_" + "0" * 28 + tail, name, transport
        self.start()

    def call(self, action, **values):
        body = json.dumps({"action": action, "id": self.id, **values}).encode()
        with urllib.request.urlopen(urllib.request.Request(self.control, data=body), timeout=10) as response:
            return json.load(response)

    def start(self):
        self.update(self.call("start", name=self.name, transport=self.transport))

    def update(self, state):
        self.base_url, self.token = state["base_url"], state["token"]

    def saved(self, **changes):
        values = (self.id, self.name, self.transport, self.base_url, self.token)
        return json.dumps({**dict(zip(FIELDS, values)), **changes}, ensure_ascii=False, separators=(",", ":"))

    def invite(self, **options):
        return json.dumps(self.call("invite", **options)["invite"])

    def links(self):
        """正式配對頁的網址與「加入這台電腦」連結。"""
        page = self.call("invite")
        return page["setup_url"], page["join_link"]

    def exhaust_pair_limit(self):
        """用無效票券耗盡正式伺服器每分鐘的配對次數；重新 start 後歸零。"""
        body = json.dumps({"version": 2, "ticket": "x"}).encode()
        for _ in range(31):
            try:
                urllib.request.urlopen(self.base_url + "/pair", data=body, timeout=10)
            except urllib.error.HTTPError as error:
                if error.code == 429:
                    return
        raise AssertionError("沒有觸發配對限流")

    def expect(self, text, *requests):
        state = self.call("state")
        assert (state["text"], state["requests"]) == (text, list(requests)), (self.name, state["text"][:80], state["requests"])


class Suite:
    def __init__(self, control, temp):
        self.temp, self.hosts, self.passed = Path(temp), ICLOUD / HOSTS_PATH, []
        self.study = Computer(control, "a1a1", "書房電腦 🖥️", "tailscale")
        self.office = Computer(control, "b2b2", "Office $1", "tailscale")
        self.tunnel = Computer(control, "c3c3", "Office $1", "cloudflare")
        self.all = (self.study, self.office, self.tunnel)

    def clipboard(self, text=None):
        env = {**os.environ, "LC_ALL": "zh_TW.UTF-8"}
        if text is not None:
            subprocess.run(["pbcopy"], input=text.encode(), check=True, env=env)
        return subprocess.check_output(["pbpaste"], env=env).decode()

    def shortcut(self, direction, share=None, choose=()):
        """回傳通知文字；取消或系統中止時回傳 None，原因在 self.error。"""
        result, source = self.temp / "result.txt", self.temp / "share.txt"
        result.unlink(missing_ok=True)
        args = ["shortcuts", "run", NAMES[direction], "--output-path", str(result)]
        if share is not None:
            source.write_bytes(share.encode())
            args += ["--input-path", str(source)]
        answers = [str(part) for prompt, row in choose for part in (prompt, row)]
        with open(self.temp / "ui.log", "w+") as log:
            helper = subprocess.Popen(["osascript", str(ROOT / "testing/shortcuts_ui.applescript"), NAMES[direction], *answers],
                                      stdout=log, stderr=log)
            try:
                done = subprocess.run(args, capture_output=True, timeout=40)
            except subprocess.TimeoutExpired:
                raise AssertionError("捷徑沒有結束，可能停在未處理的視窗：" + (self.temp / "ui.log").read_text()) from None
            finally:
                time.sleep(0.2)
                helper.terminate()
                helper.wait()
            log.seek(0)
            self.ui = log.read()
        self.error = done.stderr.decode(errors="replace").strip()
        assert self.ui.count("MENU ") == len(choose), (self.ui, self.error)
        return result.read_text() if done.returncode == 0 and result.is_file() else None

    def write_hosts(self, *lines):
        self.hosts.parent.mkdir(exist_ok=True)
        self.hosts.write_text("\n".join(lines))

    def reset(self, *computers):
        self.write_hosts(*(c.saved() for c in computers))
        for computer in self.all:
            computer.call("set-text", text="電腦原文")
        self.clipboard("手機原文")

    def unchanged(self, *computers, clipboard="手機原文"):
        assert self.hosts.read_text() == "\n".join(c.saved() for c in computers), self.hosts.read_text()
        assert self.clipboard() == clipboard

    def joined(self, computer, message):
        """確認加入成功，並取得簡易連線兌換後的新憑證。"""
        assert message == f"已加入「{computer.name}」", (message, self.error)
        computer.update(computer.call("state"))

    # ---- 案例 ----

    def no_hosts(self):
        self.reset()
        self.hosts.unlink()
        for direction in DIRECTIONS:
            assert self.shortcut(direction) == ADD_HELP
        assert not self.hosts.exists() and self.clipboard() == "手機原文"

    def pair_from_link(self):
        self.reset()
        self.hosts.unlink()
        self.joined(self.study, self.shortcut("pull", self.study.invite()))
        self.unchanged(self.study)
        self.study.expect("電腦原文", "POST /v1/pair")

    def pair_more_from_clipboard(self):
        self.reset(self.study)
        for count, (direction, computer) in enumerate((("send", self.office), ("pull", self.tunnel)), 2):
            self.clipboard(computer.invite())
            self.joined(computer, self.shortcut(direction))
            self.unchanged(*self.all[:count], clipboard="")
            computer.expect("電腦原文", "POST /v1/pair")

    def pair_again_keeps_position(self):
        self.reset(*self.all)
        old = self.tunnel.saved()
        self.tunnel.start()
        self.study.name = "書房 ${2} 新名稱"
        self.study.start()
        assert old != self.tunnel.saved()
        for computer in (self.tunnel, self.study):
            self.joined(computer, self.shortcut("send", computer.invite()))
        self.unchanged(*self.all)

    def pair_same_address_again(self):
        self.reset(self.office, self.tunnel)
        old = self.hosts.read_text()
        self.joined(self.tunnel, self.shortcut("pull", self.tunnel.invite()))
        self.unchanged(self.office, self.tunnel)
        new = self.hosts.read_text()
        assert old != new and self.tunnel.base_url in old and self.tunnel.base_url in new
        assert self.shortcut("send", choose=[(SEND_PROMPT, 2)]) == "已傳到「Office $1」", self.error
        self.tunnel.expect("手機原文", "POST /v1/pair", "POST /v1/clipboard/text")
        self.write_hosts(old)
        assert "配對已失效" in self.shortcut("send", "舊清單", [(SEND_PROMPT, 2)]), self.error
        assert self.tunnel.call("state")["text"] == "手機原文"

    def copy_while_pairing(self):
        def copy(computer):
            for _ in range(200):
                if "POST /v1/pair" in computer.call("state")["requests"]:
                    self.clipboard("期間新複製的文字")
                    break
                time.sleep(0.1)
            computer.call("hold-pair", on=False)

        for direction, computer in (("send", self.study), ("pull", self.tunnel)):
            for expired in (False, True):
                self.reset(self.office)
                self.clipboard(computer.invite(expired=expired))
                computer.call("hold-pair", on=True)
                user = threading.Thread(target=copy, args=(computer,))
                user.start()
                message = self.shortcut(direction)
                user.join()
                if expired:
                    assert "配對已失效" in message, self.error
                else:
                    self.joined(computer, message)
                self.unchanged(self.office, *([] if expired else [computer]), clipboard="期間新複製的文字")

    def switch_transport(self):
        self.reset(*self.all)
        self.office.transport = "cloudflare"
        self.office.start()
        self.joined(self.office, self.shortcut("pull", self.office.invite()))
        self.unchanged(*self.all)
        self.office.transport = "tailscale"
        self.office.start()

    def bad_tickets(self):
        for computer in (self.study, self.tunnel):
            self.reset(self.office)
            used = computer.invite()
            self.joined(computer, self.shortcut("pull", used))
            self.reset(self.office)
            for direction, ticket in (("send", used), ("pull", computer.invite(expired=True))):
                self.clipboard(ticket)
                assert "配對已失效" in self.shortcut(direction), self.error
                self.unchanged(self.office, clipboard="")
            # 清除後，下一次直接執行就是一般取回，不再嘗試配對。
            assert self.shortcut("pull") == f"已從「{self.office.name}」取回", self.error
            assert self.clipboard() == "電腦原文"

    def bad_tickets_from_link(self):
        for computer in (self.study, self.tunnel):
            self.reset(self.office)
            for direction in DIRECTIONS:
                assert "配對已失效" in self.shortcut(direction, computer.invite(expired=True)), self.error
            self.unchanged(self.office)

    def other_pair_failures(self):
        for computer in (self.study, self.tunnel):
            self.reset(self.office)
            ticket = computer.invite()
            self.clipboard(ticket)
            computer.call("error-page", on=True)
            assert "重新掃描電腦上的 QR" in self.shortcut("send"), self.error
            computer.call("error-page", on=False)
            computer.exhaust_pair_limit()
            assert self.shortcut("pull") == "配對嘗試太頻繁，請稍候再試。", self.error
            computer.call("stop")
            assert self.shortcut("pull") is None and self.error, self.ui
            self.unchanged(self.office, clipboard=ticket)
            computer.start()

    def legacy_pairing(self):
        self.reset(self.office)
        for data in ({"version": 1, "base_url": self.study.base_url, "token": "A" * 43, "device_name": "舊", "tailscale_device": "x"},
                     {"version": 1, "transport": "cloudflare", "base_url": self.tunnel.base_url, "ticket": "A" * 43}):
            for direction in DIRECTIONS:
                assert "更新該電腦的 TailBlink" in self.shortcut(direction, json.dumps(data)), self.error
        self.unchanged(self.office)
        self.study.expect("電腦原文")
        self.tunnel.expect("電腦原文")

    def invalid_pairing(self):
        self.reset(self.office)
        good = json.loads(self.study.invite())
        for change in ({"version": 3}, {"transport": "cloudflare"}, {"ticket": "short"}, {"base_url": "https://evil.example/v1"}):
            assert "配對資料無效" in self.shortcut("pull", json.dumps({**good, **change})), self.error
        self.unchanged(self.office)
        self.study.expect("電腦原文")

    def single_without_menu(self):
        for computer in (self.study, self.tunnel):
            self.reset(computer)
            before = self.hosts.stat().st_mtime_ns
            assert self.shortcut("send") == f"已傳到「{computer.name}」", self.error
            computer.expect("手機原文", "POST /v1/clipboard/text")
            computer.call("set-text", text=UNICODE)
            assert self.shortcut("pull") == f"已從「{computer.name}」取回", self.error
            computer.expect(UNICODE, "GET /v1/clipboard/text")
            assert self.hosts.stat().st_mtime_ns == before
            self.unchanged(computer, clipboard=UNICODE)

    def choose_each(self):
        self.reset(*self.all)
        before = self.hosts.stat().st_mtime_ns
        labels = [f"1. {self.study.name}", "2. Office $1（Tailscale・b2b2）", "3. Office $1（簡易連線・c3c3）"]
        for row, computer in enumerate(self.all, 1):
            text = f"第 {row} 台 {UNICODE}"
            assert self.shortcut("send", text, [(SEND_PROMPT, row)]) == f"已傳到「{computer.name}」", self.error
            assert "\n".join(labels) in self.ui and REMOVE_OPTION not in self.ui, self.ui
            computer.expect(text, "POST /v1/clipboard/text")
            assert self.clipboard() == "手機原文"
        for row, computer in enumerate(self.all, 1):
            assert self.shortcut("pull", choose=[(PULL_PROMPT, row)]) == f"已從「{computer.name}」取回", self.error
            assert "\n".join([*labels, REMOVE_OPTION]) in self.ui, self.ui
            assert self.clipboard() == f"第 {row} 台 {UNICODE}"
            computer.expect(f"第 {row} 台 {UNICODE}", "POST /v1/clipboard/text", "GET /v1/clipboard/text")
        assert self.hosts.stat().st_mtime_ns == before

    def cancel(self):
        self.reset(*self.all)
        for direction, prompt in (("send", SEND_PROMPT), ("pull", PULL_PROMPT)):
            assert self.shortcut(direction, choose=[(prompt, 0)]) is None
        assert self.shortcut("pull", choose=[(PULL_PROMPT, 4), (REMOVE_PROMPT, 0)]) is None
        self.unchanged(*self.all)
        for computer in self.all:
            computer.expect("電腦原文")

    def remove(self):
        self.reset(*self.all)
        assert self.shortcut("pull", choose=[(PULL_PROMPT, 4), (REMOVE_PROMPT, 2)]) == "已移除「Office $1」", self.error
        self.unchanged(self.study, self.tunnel)
        assert self.shortcut("pull", choose=[(PULL_PROMPT, 3), (REMOVE_PROMPT, 1)]) == f"已移除「{self.study.name}」", self.error
        self.unchanged(self.tunnel)
        assert self.shortcut("pull") == "已從「Office $1」取回", self.error
        self.study.expect("電腦原文")
        self.office.expect("電腦原文")

    def offline(self):
        self.reset(*self.all)
        self.office.call("stop")
        for direction, prompt in (("send", SEND_PROMPT), ("pull", PULL_PROMPT)):
            assert self.shortcut(direction, choose=[(prompt, 2)]) is None
            assert self.error and "cancelled" not in self.error, self.error
        self.unchanged(*self.all)
        assert self.shortcut("send", choose=[(SEND_PROMPT, 3)]) == "已傳到「Office $1」", self.error
        self.tunnel.expect("手機原文", "POST /v1/clipboard/text")
        self.study.expect("電腦原文")
        self.office.start()

    def error_page(self):
        for computer, hint in ((self.study, "Tailscale 與 TailBlink 都在執行"), (self.tunnel, "連線網址可能已更換")):
            self.reset(computer)
            computer.call("error-page", on=True)
            for direction in DIRECTIONS:
                message = self.shortcut(direction)
                assert hint in message and "重新掃描電腦上的 QR" in message, message
            assert hint in self.shortcut("pull", computer.invite()), self.error
            computer.call("error-page", on=False)
            self.unchanged(computer)

    def revoked(self):
        for computer in (self.study, self.tunnel):
            self.reset(computer)
            computer.call("revoke")
            for direction in DIRECTIONS:
                assert "配對已失效" in self.shortcut(direction), self.error
            self.unchanged(computer)
            assert computer.call("state")["text"] == "電腦原文"
            computer.update(computer.call("state"))

    def empty(self):
        self.reset(self.study)
        self.study.call("set-text", text="")
        assert self.shortcut("pull") == "電腦剪貼簿沒有文字。", self.error
        self.unchanged(self.study)
        self.reset(*self.all)
        self.clipboard("")
        assert "沒有可傳送的文字" in self.shortcut("send"), self.error
        for computer in self.all:
            computer.expect("電腦原文")

    def limits(self):
        for computer in (self.study, self.tunnel):
            self.reset(computer)
            text = "🐾" * (MEBIBYTE // 4)
            assert self.shortcut("send", text) == f"已傳到「{computer.name}」", self.error
            computer.expect(text, "POST /v1/clipboard/text")
            assert self.shortcut("pull") == f"已從「{computer.name}」取回", self.error
            assert self.clipboard() == text
            self.reset(computer)
            assert "超過 1 MiB" in self.shortcut("send", "a" * (MEBIBYTE + 1)), self.error
            computer.expect("電腦原文", "POST /v1/clipboard/text")
            self.unchanged(computer)

    def credentials_stay(self):
        self.reset(*self.all)
        for secret in (self.hosts.read_text(), self.tunnel.saved()):
            assert "配對資料" in self.shortcut("send", secret), self.error
        self.unchanged(*self.all)
        for computer in self.all:
            computer.expect("電腦原文")

    def pairing_links_stay(self):
        for computer in (self.study, self.tunnel):
            self.reset(self.office)
            for link in computer.links():
                self.clipboard(link)
                assert self.shortcut("send") == LINK_HELP, self.error
                assert self.shortcut("send", f"{link}\n") == LINK_HELP, self.error
                self.unchanged(self.office, clipboard=link)
                self.office.expect("電腦原文")
                article = f"請開啟 {link}\n再按加入"
                assert self.shortcut("send", article) == "已傳到「Office $1」", self.error
                self.office.expect(article, "POST /v1/clipboard/text")
                assert self.shortcut("pull") == "已從「Office $1」取回", self.error
                assert self.clipboard() == article
                self.office.call("set-text", text="電腦原文")
            computer.expect("電腦原文")

    def damaged_list(self):
        self.reset()
        good, line = self.office.saved(), self.study.saved()
        cases = (line[:-1], line.replace(":", ": ", 1), " " + line, line + line, self.study.saved(base_url="https://evil.example/v1"),
                 self.study.saved(token="短"), self.study.saved(transport="cloudflare"), "其他文字")
        for index, bad in enumerate(cases):
            lines = (bad, "", good) if index % 2 else (good, bad)
            self.write_hosts(*lines)
            for direction in DIRECTIONS:
                assert self.shortcut(direction) == DAMAGED_HELP, (lines, self.error)
            assert self.hosts.read_text() == "\n".join(lines)
        assert self.clipboard() == "手機原文"
        self.study.expect("電腦原文")
        self.office.expect("電腦原文")

    def repair_list(self):
        for computer in (self.study, self.tunnel):
            for damage in (lambda line: line[:-1], lambda line: line.replace(":", ": ", 1)):
                self.reset()
                self.write_hosts(self.office.saved(), damage(computer.saved()))
                self.joined(computer, self.shortcut("pull", computer.invite()))
                self.unchanged(self.office, computer)
                for row, chosen in enumerate((self.office, computer), 1):
                    assert self.shortcut("send", choose=[(SEND_PROMPT, row)]) == f"已傳到「{chosen.name}」", self.error
                    assert chosen.call("state")["text"] == "手機原文"
        self.reset(self.office, self.study, self.office)
        self.joined(self.office, self.shortcut("pull", self.office.invite()))
        self.unchanged(self.study, self.office)

    def run(self, only):
        cases = (
            ("沒有電腦時提示掃 QR", self.no_hosts),
            ("由連結加入第一台：讀回一致、不傳送、保留剪貼簿", self.pair_from_link),
            ("由剪貼簿加入第二台 A 與第三台 B：清除票券", self.pair_more_from_clipboard),
            ("重新加入：換網址、憑證與名稱，位置不變", self.pair_again_keeps_position),
            ("同一個簡易連線網址重新配對：新清單可用、舊憑證被拒", self.pair_same_address_again),
            ("配對期間新複製的文字不被清除", self.copy_while_pairing),
            ("同一台由 A 改為 B，位置不變", self.switch_transport),
            ("剪貼簿票券重放與過期：清除票券、清單不變，下次可正常取回", self.bad_tickets),
            ("連結帶入的過期票券：剪貼簿不變", self.bad_tickets_from_link),
            ("配對遇到錯誤頁、限流或離線：保留剪貼簿票券", self.other_pair_failures),
            ("舊版配對資料提示更新電腦", self.legacy_pairing),
            ("無效配對資料在連線前停止", self.invalid_pairing),
            ("單台略過清單，傳送與取回不寫檔", self.single_without_menu),
            ("三台各自傳送與取回，同名可分辨", self.choose_each),
            ("取消清單沒有副作用", self.cancel),
            ("移除一台只影響該筆，剩一台時不再顯示清單", self.remove),
            ("所選電腦離線：保留剪貼簿，其他電腦可用", self.offline),
            ("錯誤頁依連線方式提示", self.error_page),
            ("撤銷後拒絕", self.revoked),
            ("空值不清空、不送出", self.empty),
            ("1 MiB 與超量", self.limits),
            ("電腦憑證不當成文字送出", self.credentials_stay),
            ("配對頁網址與加入連結不送出，文章照常傳送，取回不受影響", self.pairing_links_stay),
            ("清單有損壞的行：停止、不發請求、不顯示清單", self.damaged_list),
            ("重新加入後修復清單，兩台都在；重複的一台合併", self.repair_list),
        )
        for label, case in cases:
            if only and not any(part in case.__name__ for part in only.split(",")):
                continue
            started = time.monotonic()
            case()
            self.passed.append(label)
            print(f"PASS {label}（{time.monotonic() - started:.0f} 秒）", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("prepare", "run"))
    parser.add_argument("--output", type=Path, default=ROOT.parent / "build/shortcuts/native")
    parser.add_argument("--testhost", type=Path, default=ROOT.parent / "build/shortcuts/testhost")
    parser.add_argument("--only", help="只執行函式名稱含此文字的案例，可用逗號分隔")
    args = parser.parse_args()
    if args.mode == "prepare":
        prepare(args.output)
        return
    with tempfile.TemporaryDirectory(prefix="tailblink-native-") as tmp:
        executable, backup = Path(tmp) / "clipboard", Path(tmp) / "clipboard.plist"
        command(["swiftc", str(ROOT / "testing/clipboard.swift"), "-o", str(executable)])
        command([str(executable), "save", str(backup)])
        server = subprocess.Popen([str(args.testhost)], stdout=subprocess.PIPE, text=True)
        try:
            suite = Suite(server.stdout.readline().strip(), tmp)
            suite.run(args.only)
        finally:
            server.terminate()
            server.wait()
            command([str(executable), "restore", str(backup)])
            (ICLOUD / HOSTS_PATH).unlink(missing_ok=True)
            if (ICLOUD / HOSTS_PATH).parent.is_dir():
                (ICLOUD / HOSTS_PATH).parent.rmdir()
        print(f"{len(suite.passed)} 項通過（macOS 原生捷徑、本機模擬電腦；不代表 iPhone、Tailscale 或 Cloudflare 網路）")


if __name__ == "__main__":
    main()
