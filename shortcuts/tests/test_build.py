"""正式兩支捷徑的結構、流程與成品一致性；原生執行另由 native_test.py 驗證。"""
import hashlib
import json
import plistlib
import re
import sys
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build import HOSTS_PATH, NAMES, ROOT, TARGETS, build
from hosts import TOKEN_PATTERN, HostsWorkflow
from simulator import LIFETIMES, Computer, Simulator, icu, walk
from test_hosts import damaged, lines
from workflow import rich

DIRECTIONS = ("send", "pull")
CONNECT = "io.tailscale.ipn.ios.ConnectIntent"
TICKET = "k" * 43
REJECTED = "配對已失效，請在電腦上重新顯示配對 QR。"


def actions(direction):
    return [(a["WFWorkflowActionIdentifier"], a["WFWorkflowActionParameters"]) for a in build(direction)["WFWorkflowActions"]]


def pairing_links(invite):
    """配對頁網址與「加入這台電腦」連結，格式同 internal/pairing/invite.go 與 internal/webui/webui.go。"""
    data = json.loads(invite)
    return (data["base_url"].removesuffix("/v1") + "/setup/" + data["ticket"],
            "shortcuts://run-shortcut?" + urlencode({"input": "text", "name": NAMES["pull"], "text": invite.replace(": ", ":").replace(", ", ",")}))


def saved(computer):
    return dict(device_id=computer.device_id, device_name=computer.name, transport=computer.transport,
                base_url=computer.base_url, token=computer.token)


class StructureTests(unittest.TestCase):
    def test_references_groups_and_conditions_are_complete(self):
        for direction in DIRECTIONS:
            seen, groups = {}, []
            for kind, params in actions(direction):
                for item in walk(params):
                    if item.get("Type") == "ActionOutput":
                        self.assertIn(item["OutputUUID"], seen)
                    if "VariableName" in item:
                        self.assertIn(item["VariableName"], ("Repeat Item", "Repeat Index"))
                        self.assertTrue(any(kind.endswith(".repeat.each") for kind, _ in groups), "重複變數只能在迴圈內使用")
                self.assertNotIn(params["UUID"], seen)
                seen[params["UUID"]] = kind
                if "GroupingIdentifier" in params:
                    entry = (kind, params["GroupingIdentifier"])
                    if params["WFControlFlowMode"] == 0:
                        groups.append(entry)
                    else:
                        self.assertEqual(groups[-1], entry)
                        if params["WFControlFlowMode"] == 2:
                            groups.pop()
                if kind.endswith(".conditional") and params["WFControlFlowMode"] == 0:
                    self.assertIn("Variable", params["WFInput"])
                    self.assertIn(params["WFCondition"], (2, 4, 100, 101))
                    self.assertEqual("WFNumberValue" in params, params["WFCondition"] == 2)
                    if params["WFCondition"] == 4:
                        self.assertIn("WFBooleanContentItem", str(params["WFInput"]))
                if kind.endswith(".getvalueforkey"):
                    self.assertTrue(seen[params["WFInput"]["Value"]["OutputUUID"]].endswith(".detect.dictionary"))
            self.assertEqual(groups, [])

    def test_only_expected_actions_and_no_replacement_text(self):
        for direction in DIRECTIONS:
            for kind, params in actions(direction):
                for banned in ("text.replace", "text.split", "applescript", "shellscript", "javascript", ".ssh", "file.delete"):
                    self.assertNotIn(banned, kind)
                if kind.startswith("io."):
                    self.assertEqual(kind, CONNECT)
                if kind.endswith(".setclipboard"):
                    self.assertTrue(params["WFLocalOnly"])
                if kind.endswith(".text.match"):
                    # 本機 Apple action metadata 的輸入鍵是小寫 text，WFText 會被忽略。
                    self.assertEqual(params["text"]["WFSerializationType"], "WFTextTokenString")

    def test_files_are_only_the_shared_host_list_with_readback(self):
        for direction in DIRECTIONS:
            found = actions(direction)
            for index, (kind, params) in enumerate(found):
                if kind.endswith(".documentpicker.open"):
                    self.assertEqual((params["WFGetFilePath"], params["WFFileErrorIfNotFound"]), (HOSTS_PATH, False))
                if kind.endswith(".documentpicker.save"):
                    name, readback = found[index - 1][1], found[index + 1]
                    self.assertEqual(params["WFFileDestinationPath"], HOSTS_PATH)
                    self.assertEqual((name["WFName"], name["WFDontIncludeFileExtension"]), ("hosts.txt", False))
                    self.assertFalse(params["WFAskWhereToSave"])
                    self.assertTrue(readback[0].endswith(".documentpicker.open"))
            self.assertEqual(sum(kind.endswith(".documentpicker.save") for kind, _ in found), 1 if direction == "send" else 2)

    def test_network_inputs_are_explicit(self):
        for direction in DIRECTIONS:
            found = actions(direction)
            kinds = {params["UUID"]: kind for kind, params in found}
            for index, (kind, params) in enumerate(found):
                if kind.endswith(".downloadurl"):
                    source = params["WFURL"]["Value"]["attachmentsByRange"]["{0, 1}"]["OutputUUID"]
                    self.assertTrue(kinds[source].endswith(".actions.url"))
                    self.assertTrue(found[index + 1][0].endswith(".detect.dictionary"))
                    if params["WFHTTPMethod"] == "POST":
                        self.assertEqual(params["WFHTTPBodyType"], "JSON")

    def test_notices_never_reference_credentials_and_always_end_the_run(self):
        allowed = {"device_name", "error.message"}
        for direction in DIRECTIONS:
            found = actions(direction)
            by_id = {params["UUID"]: (kind, params) for kind, params in found}

            def sources(value):
                """通知引用的最終來源；只接受電腦名稱與電腦回報的錯誤文字。"""
                for item in walk(value):
                    if item.get("Type") == "ActionOutput":
                        kind, params = by_id[item["OutputUUID"]]
                        if kind.endswith(".getvalueforkey"):
                            yield params["WFDictionaryKey"]
                        elif kind.endswith((".gettext", ".text.match", ".conditional")):
                            if kind.endswith(".conditional"):
                                group = [i for i, (_, p) in enumerate(found) if p.get("GroupingIdentifier") == params["GroupingIdentifier"]]
                                for end in group[1:]:
                                    yield from sources(found[end - 1][1])
                            else:
                                yield from sources(params.get("WFTextActionText", params.get("text")))
                        else:
                            yield kind
                    elif item.get("Type") in ("ExtensionInput", "Clipboard"):
                        yield item["Type"]

            for index, (kind, params) in enumerate(found):
                if kind.endswith(".notification"):
                    self.assertLessEqual(set(sources(params["WFNotificationActionBody"])), allowed)
                    self.assertTrue(index == len(found) - 1 or found[index + 1][0].endswith(".exit"))

    def test_target_and_token_formats(self):
        good = {"tailscale": "https://work-pc.example.ts.net/tailblink/v1", "cloudflare": "https://quiet-river.trycloudflare.com/v1"}
        for transport, url in good.items():
            pattern = icu(rf"\A{TARGETS[transport]}\z")
            self.assertRegex(url, pattern)
            for bad in ("", url + "\n", url + "/", url + "?x=1", url.replace("https:", "http:"), url.replace("https://", "https://user@"),
                        url.replace("/v1", ":1234/v1"), url.replace(".net/", ".net.evil.com/").replace(".com/", ".com.evil/"),
                        *(other for key, other in good.items() if key != transport)):
                self.assertNotRegex(bad, pattern)
        self.assertRegex("A" * 43, icu(TOKEN_PATTERN))
        for bad in ("", "A" * 42, "A" * 44, "A" * 42 + "=", "A" * 43 + "\n"):
            self.assertNotRegex(bad, icu(TOKEN_PATTERN))

    def test_token_ranges_use_utf16_offsets(self):
        token = {"Value": {"Type": "ExtensionInput"}, "WFSerializationType": "WFTextTokenAttachment"}
        self.assertEqual(list(rich("測試🐾", token)["Value"]["attachmentsByRange"]), ["{4, 1}"])

    def test_entry_points_match_pairing_page(self):
        page = (ROOT.parent / "internal/webui/webui.go").read_text(encoding="utf-8")
        self.assertIn('"name": {"%s"}' % NAMES["pull"], page)
        for direction in DIRECTIONS:
            workflow = build(direction)
            self.assertEqual(workflow["WFWorkflowName"], NAMES[direction])
            self.assertIn(f'filename = "{NAMES[direction]}.shortcut"', page)
            self.assertIn(f'case "TailBlink-{direction.title()}.shortcut":', page)
            self.assertIn(NAMES[direction].removeprefix("TailBlink："), page)
            self.assertTrue(workflow["WFWorkflowHasShortcutInputVariables"])
            self.assertEqual(workflow["WFWorkflowInputContentItemClasses"], ["WFStringContentItem", "WFURLContentItem"])
        self.assertEqual([build(d)["WFWorkflowTypes"] for d in DIRECTIONS], [["ActionExtension"], []])

    def test_doubles_use_the_real_ticket_lifetimes(self):
        for source, pattern, transport in (("internal/pairing/manager.go", r"const Lifetime = (\d+) \* time\.Minute", "tailscale"),
                                           ("internal/simple/service.go", r"const inviteLifetime = (\d+) \* time\.Minute", "cloudflare"),
                                           ("shortcuts/testhost/main.go", r"const simpleLifetime = (\d+) \* time\.Minute", "cloudflare")):
            found = re.search(pattern, (ROOT.parent / source).read_text(encoding="utf-8"))
            self.assertIsNotNone(found, source)
            self.assertEqual(int(found[1]) * 60, LIFETIMES[transport], source)

    def test_signed_artifacts_match_current_sources(self):
        dist = ROOT / "dist"
        manifest = json.loads((dist / "manifest.json").read_text())
        self.assertEqual({p.name for p in dist.iterdir()}, {"manifest.json", *manifest})
        self.assertEqual(set(manifest), {"TailBlink-Send.shortcut", "TailBlink-Pull.shortcut"})
        for direction in DIRECTIONS:
            workflow, name = build(direction), f"TailBlink-{direction.title()}.shortcut"
            source = plistlib.dumps(workflow, fmt=plistlib.FMT_BINARY, sort_keys=True)
            artifact = (dist / name).read_bytes()
            self.assertEqual(artifact[:4], b"AEA1")
            self.assertEqual(manifest[name], {"actions": len(workflow["WFWorkflowActions"]),
                                              "source_sha256": hashlib.sha256(source).hexdigest(),
                                              "artifact_sha256": hashlib.sha256(artifact).hexdigest()})


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.study = Computer("h_" + "a" * 32, "書房 🖥️", "tailscale", "https://study.example.ts.net/tailblink/v1", "A" * 43)
        self.office = Computer("h_" + "b" * 32, "Office $1", "tailscale", "https://office.example.ts.net/tailblink/v1", "B" * 43)
        self.laptop = Computer("h_" + "c" * 32, "筆電", "cloudflare", "https://quiet-river.trycloudflare.com/v1", "C" * 43)
        self.all = (self.study, self.office, self.laptop)

    def hosts(self, *computers):
        return {HOSTS_PATH: lines(*map(saved, computers))}

    def run_shortcut(self, direction, **options):
        options.setdefault("computers", self.all)
        tokens = [c.token for c in self.all]
        result = Simulator(build(direction), **options).run()
        for secret in [TICKET, *tokens, *(c.token for c in self.all)]:
            self.assertNotIn(secret, "".join(result.notices))
        self.assertLessEqual(len(result.notices), 1)
        return result

    def assert_untouched(self, result, options):
        self.assertEqual(result.writes, [])
        self.assertEqual(result.files, options.get("files", {}))
        self.assertEqual(result.clipboard, options.get("clipboard", ""))

    # ---- 加入 ----

    def test_pair_from_link_keeps_clipboard_and_does_not_transfer(self):
        for direction in DIRECTIONS:
            for computer in (self.study, self.laptop):
                result = self.run_shortcut(direction, share=computer.invite(TICKET), clipboard="手機原文")
                self.assertEqual(result.notices, [f"已加入「{computer.name}」"])
                self.assertEqual(result.files, self.hosts(computer))
                self.assertEqual(result.requests, [(computer.name, "POST", "/pair")])
                self.assertEqual(result.clipboard, "手機原文")
                self.assertNotIn("getclipboard", result.trace)
                self.assertEqual(result.trace.count(CONNECT), computer.transport == "tailscale")

    def test_pair_from_clipboard_clears_it_on_success(self):
        for direction in DIRECTIONS:
            result = self.run_shortcut(direction, clipboard=self.study.invite(TICKET))
            self.assertEqual((result.notices, result.clipboard), (["已加入「書房 🖥️」"], ""))

    def test_rejected_ticket_is_cleared_only_from_clipboard(self):
        for direction in DIRECTIONS:
            for computer in (self.study, self.laptop):
                files, dead = self.hosts(computer), computer.invite(TICKET)
                computer.tickets.clear()
                result = self.run_shortcut(direction, clipboard=dead, files=files)
                self.assertEqual(result.notices, [REJECTED])
                self.assert_untouched(result, dict(files=files))
                # 清除要在通知之前；使用者看到提示時，剪貼簿已經可以正常使用。
                self.assertEqual([kind for kind in result.trace if kind in ("setclipboard", "notification")],
                                 ["setclipboard", "notification"])
                self.assertEqual(result.requests, [(computer.name, "POST", "/pair")])
                for clipboard in ("手機原文", dead):
                    options = dict(clipboard=clipboard, files=files)
                    result = self.run_shortcut(direction, share=dead, **options)
                    self.assertEqual(result.notices, [REJECTED])
                    self.assertNotIn("getclipboard", result.trace)
                    self.assert_untouched(result, options)

    def test_text_copied_while_pairing_is_kept(self):
        def copies(text):
            def on_request(simulator):
                simulator.clipboard = text
            return on_request
        for direction in DIRECTIONS:
            for computer in (self.study, self.laptop):
                for expired in (False, True):
                    for text, expected in (("期間新複製的文字", "期間新複製的文字"), ("", ""), (computer.invite("n" * 43), None),
                                           (f"同一張票券 {TICKET}", "")):
                        invite = computer.invite(TICKET)
                        if expired:
                            computer.tickets.clear()
                        result = self.run_shortcut(direction, clipboard=invite, on_request=copies(text))
                        self.assertEqual(result.notices, [REJECTED if expired else f"已加入「{computer.name}」"])
                        self.assertEqual(result.clipboard, text if expected is None else expected)

    def test_ticket_lifetime_depends_on_transport(self):
        for computer in (self.study, self.laptop):
            for age, valid in ((LIFETIMES[computer.transport] - 1, True), (LIFETIMES[computer.transport], False)):
                invite = computer.invite(TICKET)
                computer.now += age
                result = self.run_shortcut("pull", share=invite)
                self.assertEqual(result.notices, [f"已加入「{computer.name}」" if valid else REJECTED])

    def test_pairing_same_address_again_replaces_only_simple_credentials(self):
        for computer in (self.study, self.laptop):
            first = self.run_shortcut("pull", share=computer.invite(TICKET)).files
            second = self.run_shortcut("pull", share=computer.invite(TICKET), files=first).files
            self.assertEqual(second, self.hosts(computer))
            self.assertEqual(first == second, computer.transport == "tailscale")
            self.assertEqual(self.run_shortcut("send", clipboard="新", files=second).notices, [f"已傳到「{computer.name}」"])
            notice = f"已傳到「{computer.name}」" if computer.transport == "tailscale" else REJECTED
            options = dict(clipboard="舊", files=first)
            result = self.run_shortcut("send", **options)
            self.assertEqual((result.notices, computer.text), ([notice], "舊" if computer.transport == "tailscale" else "新"))
            self.assert_untouched(result, options)

    def test_other_pair_errors_keep_the_ticket(self):
        def error(**values):
            return {"raw": {"ok": False, "error": values}}
        cases = {"限流": error(code="rate_limited", message="配對嘗試太頻繁，請稍候再試。"),
                 "未啟用": error(code="simple_unavailable", message="配對已失效，請重新掃描電腦 QR"),
                 "相似的碼": error(code="not_paired_yet", message="其他錯誤"),
                 "沒有碼": error(message="其他錯誤"), "沒有訊息": error(code="not_paired")}
        for direction in DIRECTIONS:
            for computer in (self.study, self.laptop):
                for name, override in cases.items():
                    computer.override = override
                    options = dict(clipboard=computer.invite(TICKET), files=self.hosts(self.office))
                    result = self.run_shortcut(direction, **options)
                    self.assertEqual(len(result.notices), 1, name)
                    self.assertNotIn("setclipboard", result.trace, name)
                    self.assert_untouched(result, options)
                computer.override = {}

    def test_rejected_credential_never_clears_clipboard(self):
        self.study.token, files = "Z" * 43, self.hosts(self.study)
        for direction in DIRECTIONS:
            options = dict(clipboard="手機原文", files=files)
            result = self.run_shortcut(direction, **options)
            self.assertEqual(result.notices, [REJECTED])
            self.assert_untouched(result, options)

    def test_pair_adds_in_order_and_updates_in_place(self):
        files = self.hosts(self.study, self.office)
        files = self.run_shortcut("pull", share=self.laptop.invite(TICKET), files=files).files
        self.assertEqual(files, self.hosts(*self.all))
        # 同一台改名、換網址、換憑證、換連線方式，位置不變。
        self.office.name, self.office.token = "辦公室", "D" * 43
        self.office.transport, self.office.base_url = "cloudflare", "https://new-lake.trycloudflare.com/v1"
        files = self.run_shortcut("send", share=self.office.invite(TICKET), files=files).files
        self.assertEqual(files, self.hosts(*self.all))
        self.assertIn("new-lake", files[HOSTS_PATH].split("\n")[1])

    def test_pair_failures_never_write(self):
        bad = {"error page": {"raw": "<html>530</html>"}, "id": {"device_id": "h_1"}, "token": {"token": "short"},
               "version": {"version": 3}, "not ok": {"ok": False}}
        for direction in DIRECTIONS:
            for transport, computer in (("A", self.study), ("B", self.laptop)):
                for name, override in bad.items():
                    computer.override = override
                    options = dict(clipboard=computer.invite(TICKET), files=self.hosts(self.office))
                    result = self.run_shortcut(direction, **options)
                    self.assertEqual("重新掃描電腦上的 QR" in result.notices[0], True, (name, transport))
                    self.assertEqual("Tailscale" in result.notices[0], transport == "A" and name in ("error page", "not ok"), name)
                    self.assert_untouched(result, options)
                computer.override, computer.online = {}, False
                options = dict(clipboard=computer.invite(TICKET), files=self.hosts(self.office))
                result = self.run_shortcut(direction, **options)
                self.assertTrue(result.failed)
                self.assert_untouched(result, options)
                computer.online = True

    def test_pair_reports_unverified_save_and_keeps_ticket_text(self):
        invite = self.study.invite(TICKET)
        result = self.run_shortcut("pull", clipboard=invite, readback=lambda t: t + "x")
        self.assertIn("無法保存", result.notices[0])
        self.assertEqual(result.clipboard, invite)

    def test_unusable_name_falls_back(self):
        for name in ('a"b', "a\nb", "", "x" * 65):
            self.study.name = name
            result = self.run_shortcut("pull", share=self.study.invite(TICKET))
            self.assertEqual(result.notices, ["已加入「TailBlink 電腦」"])
            self.assertEqual(json.loads(result.files[HOSTS_PATH])["device_name"], "TailBlink 電腦")

    def test_invalid_pairing_data_stops_before_network(self):
        good = json.loads(self.study.invite(TICKET))
        for change in ({"version": 3}, {"transport": "cloudflare"}, {"transport": "other"}, {"ticket": "short"},
                       {"base_url": "https://evil.example/tailblink/v1"}, {"base_url": "http://study.example.ts.net/tailblink/v1"}):
            for direction in DIRECTIONS:
                options = dict(clipboard=json.dumps({**good, **change}), files=self.hosts(self.office))
                result = self.run_shortcut(direction, **options)
                self.assertIn("配對資料無效", result.notices[0])
                self.assertEqual(result.requests, [])
                self.assertNotIn(CONNECT, result.trace)
                self.assert_untouched(result, options)

    def test_legacy_pairing_data_asks_to_update_the_computer(self):
        legacy = ({"version": 1, "base_url": self.study.base_url, "token": "A" * 43, "device_name": "舊"},
                  {"base_url": self.study.base_url, "token": "A" * 43},
                  {"version": 1, "transport": "cloudflare", "base_url": self.laptop.base_url, "ticket": TICKET})
        for data in legacy:
            for direction in DIRECTIONS:
                options = dict(clipboard=json.dumps(data, indent=2), files=self.hosts(self.office))
                result = self.run_shortcut(direction, **options)
                self.assertIn("更新該電腦的 TailBlink", result.notices[0])
                self.assertIn("先複製其他文字", result.notices[0])
                self.assertEqual(result.requests, [])
                self.assert_untouched(result, options)

    # ---- 傳送與取回 ----

    def test_no_hosts_asks_to_scan(self):
        for direction in DIRECTIONS:
            options = dict(clipboard="文字")
            result = self.run_shortcut(direction, **options)
            self.assertIn("掃描", result.notices[0])
            self.assertEqual((result.requests, result.menus), ([], []))
            self.assert_untouched(result, options)

    def test_single_host_runs_without_menu(self):
        for computer in (self.study, self.laptop):
            files = self.hosts(computer)
            result = self.run_shortcut("send", clipboard="內容", files=files)
            self.assertEqual((computer.text, result.menus, result.notices), ("內容", [], [f"已傳到「{computer.name}」"]))
            self.assert_untouched(result, dict(clipboard="內容", files=files))
            computer.text = "電腦\r\n文字 🐾"
            result = self.run_shortcut("pull", clipboard="內容", files=files)
            self.assertEqual((result.clipboard, result.menus, result.notices), (computer.text, [], [f"已從「{computer.name}」取回"]))
            self.assertEqual(result.writes, [])
            self.assertEqual(result.trace.count(CONNECT), computer.transport == "tailscale")

    def test_many_hosts_choose_once_and_only_contact_the_chosen_one(self):
        files, names = self.hosts(*self.all), [f"{i}. {c.name}" for i, c in enumerate(self.all, 1)]
        for index, computer in enumerate(self.all):
            text = f"網址 https://example.com/?q={index}\n第二行 $1 \\ \"引號\" 🐾"
            result = self.run_shortcut("send", share=text, clipboard="手機原文", files=files, choose=[index])
            self.assertEqual(result.menus, [("要傳到哪一台？", names)])
            self.assertEqual((computer.text, result.clipboard), (text, "手機原文"))
            self.assertEqual(result.requests, [(computer.name, "POST", "/clipboard/text")])
            self.assertEqual(result.trace.count(CONNECT), computer.transport == "tailscale")
            result = self.run_shortcut("pull", files=files, choose=[index])
            self.assertEqual(result.menus, [("要從哪一台取回？", [*names, "移除電腦…"])])
            self.assertEqual((result.clipboard, result.writes), (text, []))
            self.assertEqual(result.requests, [(computer.name, "GET", "/clipboard/text")])

    def test_cancel_has_no_side_effects(self):
        for direction in DIRECTIONS:
            options = dict(clipboard="手機原文", files=self.hosts(*self.all))
            result = self.run_shortcut(direction, **options)
            self.assertTrue(result.cancelled)
            self.assertEqual((result.requests, result.notices), ([], []))
            self.assertNotIn(CONNECT, result.trace)
            self.assert_untouched(result, options)

    def test_empty_values(self):
        options = dict(clipboard="", files=self.hosts(*self.all))
        result = self.run_shortcut("send", **options)
        self.assertIn("沒有可傳送的文字", result.notices[0])
        self.assertEqual((result.menus, result.requests), ([], []))
        for text in (None, ""):
            self.study.override = {} if text is None else {"raw": {"ok": True, "text": ""}}
            options = dict(clipboard="手機原文", files=self.hosts(self.study))
            result = self.run_shortcut("pull", **options)
            self.assertIn("沒有文字", result.notices[0])
            self.assert_untouched(result, options)

    def test_stale_ticket_in_clipboard_does_not_block_sharing(self):
        clip = json.dumps({"version": 2, "transport": "tailscale", "base_url": self.study.base_url, "ticket": TICKET})
        result = self.run_shortcut("send", share="分享內容", clipboard=clip, files=self.hosts(self.study))
        self.assertEqual((self.study.text, result.clipboard), ("分享內容", clip))

    def test_credentials_are_never_sent_as_text(self):
        files = self.hosts(*self.all)
        for secret in (files[HOSTS_PATH], files[HOSTS_PATH].split("\n")[0], self.hosts(self.laptop)[HOSTS_PATH] + "\n"):
            result = self.run_shortcut("send", share=secret, files=files)
            self.assertEqual((result.requests, result.writes, result.menus), ([], [], []))

    def test_pairing_page_address_and_join_link_are_not_sent(self):
        for files in ({}, self.hosts(self.office), self.hosts(*self.all)):
            for computer in (self.study, self.laptop):
                for link in pairing_links(computer.invite(TICKET)):
                    for text in (link, f"\n {link}\r\n"):
                        for options in (dict(clipboard=text, files=files), dict(share=text, clipboard="手機原文", files=files)):
                            result = self.run_shortcut("send", **options)
                            self.assertIn("按「加入這台電腦」", result.notices[0])
                            self.assertIn("沒有送出", result.notices[0])
                            self.assertEqual((result.requests, result.menus), ([], []))
                            self.assertNotIn(CONNECT, result.trace)
                            self.assert_untouched(result, options)

    def test_similar_links_and_articles_are_still_sent(self):
        texts = ["https://example.com/setup/" + TICKET, "https://study.example.ts.net/", "https://study.example.ts.net/tailblink/setup/short",
                 "https://quiet-river.trycloudflare.com/", f"https://evil.example/?u=https://quiet-river.trycloudflare.com/setup/{TICKET}",
                 "shortcuts://run-shortcut?name=Other&input=text&text=hi", "shortcuts://run-shortcut?name=" + NAMES["pull"],
                 "shortcuts://open-shortcut?name=x"]
        for computer in (self.study, self.laptop):
            address, link = pairing_links(computer.invite(TICKET))
            texts += [f"請開啟 {address}", f"{address} 是配對頁", f"{address}\n{address}", f"說明：\n{link}", f"{link} 這是連結", f"{link}\n第二行"]
        for text in texts:
            result = self.run_shortcut("send", clipboard=text, files=self.hosts(self.office))
            self.assertEqual((result.notices, self.office.text), (["已傳到「Office $1」"], text))

    def test_pairing_links_do_not_affect_pull(self):
        self.office.text = pairing_links(self.study.invite(TICKET))[0]
        for text in pairing_links(self.laptop.invite(TICKET)):
            result = self.run_shortcut("pull", clipboard=text, files=self.hosts(self.office))
            self.assertEqual((result.notices, result.clipboard), (["已從「Office $1」取回"], self.office.text))

    def test_failures_keep_clipboard_and_never_try_another_host(self):
        for index, computer in enumerate(self.all):
            hint = "Tailscale" if computer.transport == "tailscale" else "重新掃描電腦上的 QR"
            for state in ("offline", "error page", "revoked"):
                computer.online, computer.override, token = state != "offline", {}, computer.token
                files = self.hosts(*self.all)
                if state == "error page":
                    computer.override = {"raw": "<html>530</html>"}
                if state == "revoked":
                    computer.token = "Z" * 43
                for direction in DIRECTIONS:
                    options = dict(clipboard="手機原文", files=files)
                    result = self.run_shortcut(direction, choose=[index], **options)
                    self.assertEqual({request[0] for request in result.requests}, {computer.name})
                    self.assertEqual(len(result.requests), 1)
                    self.assertEqual(result.failed, state == "offline")
                    if state == "error page":
                        self.assertIn(hint, result.notices[0])
                        self.assertEqual("Tailscale" in result.notices[0], computer.transport == "tailscale")
                    self.assert_untouched(result, options)
                computer.online, computer.override, computer.token = True, {}, token

    def test_damaged_list_stops_before_network(self):
        for computer in (self.study, self.laptop):
            for name, bad in damaged(lines(saved(computer))).items():
                for text in (bad, f"{lines(saved(self.office))}\n{bad}", f"{bad}\n\n{lines(saved(self.office))}\n"):
                    for direction in DIRECTIONS:
                        with self.subTest(name, direction=direction, text=text):
                            options = dict(clipboard="文字", files={HOSTS_PATH: text})
                            result = self.run_shortcut(direction, **options)
                            self.assertIn("重新掃描電腦上的 QR", result.notices[0])
                            self.assertIn("少了的電腦也要重新加入", result.notices[0])
                            self.assertEqual((result.requests, result.menus), ([], []))
                            self.assertNotIn(CONNECT, result.trace)
                            self.assert_untouched(result, options)

    def test_pairing_again_repairs_a_damaged_list(self):
        for computer in (self.study, self.laptop):
            for name, bad in damaged(lines(saved(computer))).items():
                for direction in DIRECTIONS:
                    with self.subTest(name, direction=direction):
                        files = {HOSTS_PATH: f"{lines(saved(self.office))}\n{bad}"}
                        result = self.run_shortcut(direction, share=computer.invite(TICKET), files=files)
                        self.assertEqual(result.notices, [f"已加入「{computer.name}」"])
                        self.assertEqual(result.files, self.hosts(self.office, computer))
                        for index, chosen in enumerate((self.office, computer)):
                            sent = self.run_shortcut("send", clipboard=name, files=result.files, choose=[index])
                            self.assertEqual((sent.notices, chosen.text), ([f"已傳到「{chosen.name}」"], name))

    def test_pair_leaves_exactly_one_entry_or_does_not_write(self):
        files = self.hosts(self.office, self.study, self.office)
        self.assertEqual(self.run_shortcut("send", share=self.office.invite(TICKET), files=files).files, self.hosts(self.study, self.office))
        for broken in (lambda w, label, text, line, device_id: text,
                       lambda w, label, text, line, device_id: w.text(label + "/twice", line, "\n", line)):
            with mock.patch.object(HostsWorkflow, "upsert", broken):
                options = dict(clipboard=self.study.invite(TICKET), files=self.hosts(self.office))
                result = self.run_shortcut("pull", **options)
            self.assertIn("無法保存", result.notices[0])
            self.assert_untouched(result, options)

    # ---- 移除 ----

    def test_remove_one_host(self):
        options = dict(clipboard="手機原文", files=self.hosts(*self.all))
        result = self.run_shortcut("pull", choose=[3, 1], **options)
        self.assertEqual([menu[0] for menu in result.menus], ["要從哪一台取回？", "要移除哪一台？"])
        self.assertEqual(result.notices, ["已移除「Office $1」"])
        self.assertEqual(result.files, self.hosts(self.study, self.laptop))
        self.assertEqual((result.requests, result.clipboard), ([], "手機原文"))
        self.assertNotIn(CONNECT, result.trace)
        result = self.run_shortcut("pull", choose=[3], **options)
        self.assertTrue(result.cancelled)
        self.assert_untouched(result, options)

    def test_remove_reports_success_only_when_the_host_is_gone(self):
        options = dict(clipboard="手機原文", files=self.hosts(*self.all))
        with mock.patch.object(HostsWorkflow, "remove", lambda w, label, text, device_id: text):
            result = self.run_shortcut("pull", choose=[3, 1], **options)
        self.assertIn("無法", result.notices[0])
        self.assert_untouched(result, options)


if __name__ == "__main__":
    unittest.main()
