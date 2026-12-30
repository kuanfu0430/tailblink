"""多電腦清單動作組合與 M3 QA 捷徑的結構測試。

以小型模擬器依序執行產生的動作，抓出引用、分支與順序錯誤；它只反映本專案對原生動作的假設，
不能取代 Mac 或 iPhone 的實際執行結果。
"""
import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import qa_m3
from hosts import HostsWorkflow, NAME_PATTERN
from qa_m3 import DEV, DEV_NEW, HOSTS_PATH, OFFICE_A, OFFICE_B, QA_DIR, STUDY, build_list, build_share, lines
from test_build import walk

DISPLAY = (".showresult", ".output")


class Stop(Exception):
    pass


def icu(pattern):
    """把用到的 ICU 語法轉成 Python re。"""
    pattern = re.sub(r"\\Q(.*?)\\E", lambda m: re.escape(m[1]), pattern, flags=re.S)
    for old, new in ((r"\z", r"\Z"), (r"\p{Cc}", r"\x00-\x1f\x7f-\x9f"), (r"\p{Zl}", "\u2028"), (r"\p{Zp}", "\u2029")):
        pattern = pattern.replace(old, new)
    return pattern


class Simulator:
    def __init__(self, workflow, *, share=None, files=None, choose=None, readback=lambda text: text):
        self.actions = [(a["WFWorkflowActionIdentifier"].removeprefix("is.workflow.actions."),
                         a["WFWorkflowActionParameters"]) for a in workflow["WFWorkflowActions"]]
        self.share, self.files, self.choose, self.readback = share, dict(files or {}), choose, readback
        self.outputs, self.variables, self.writes, self.menus, self.shown = {}, {}, [], [], None
        self.cancelled = False

    def items(self, value):
        value = value.get("Value", value) if isinstance(value, dict) else value
        if not isinstance(value, dict):
            return [value]
        if "string" in value:
            return [self.string(value)]
        if value["Type"] == "ExtensionInput":
            return [] if self.share is None else [self.share]
        if value["Type"] == "Variable" and "Variable" in value:
            return self.items(value["Variable"])
        if value["Type"] == "Variable":
            return self.variables.get(value["VariableName"], [])
        return self.outputs.get(value["OutputUUID"], [])

    def string(self, value):
        if isinstance(value, dict) and "Value" in value:
            value = value["Value"]
        if isinstance(value, str):
            return value
        if "string" not in value:
            return "\n".join(map(str, self.items(value)))
        raw, out, start = value["string"].encode("utf-16-le"), "", 0
        spans = {int(key[1:].split(",")[0]): part for key, part in value.get("attachmentsByRange", {}).items()}
        for offset in sorted(spans):
            out += raw[start * 2:offset * 2].decode("utf-16-le")
            out += "\n".join(map(str, self.items(spans[offset])))
            start = offset + 1
        return out + raw[start * 2:].decode("utf-16-le")

    def run(self):
        try:
            self.block(0, len(self.actions))
        except Stop:
            pass
        return self

    def close(self, start):
        group = self.actions[start][1]["GroupingIdentifier"]
        marks = [i for i, (_, p) in enumerate(self.actions) if p.get("GroupingIdentifier") == group]
        return marks

    def block(self, start, end):
        """執行一段動作，回傳最後一個動作的輸出（If 結果與重複結果的來源）。"""
        last, index = [], start
        while index < end:
            kind, params = self.actions[index]
            if kind == "conditional":
                marks = self.close(index)
                value = self.items(params["WFInput"])
                truth = {100: lambda: bool(value), 101: lambda: not value,
                         2: lambda: float(value[0]) > float(params["WFNumberValue"])}[params["WFCondition"]]()
                last = (self.block(index + 1, marks[1]) if truth else
                        self.block(marks[1] + 1, marks[-1]) if len(marks) == 3 else [])
                index = marks[-1]
            elif kind == "repeat.each":
                marks = self.close(index)
                saved, last = dict(self.variables), []
                for number, item in enumerate(self.items(params["WFInput"]), 1):
                    self.variables = {**saved, "Repeat Item": [item], "Repeat Index": [number]}
                    last += self.block(index + 1, marks[1])
                self.variables, index = saved, marks[1]
            else:
                last = self.perform(kind, params)
            self.outputs[self.actions[index][1]["UUID"]] = last
            index += 1
        return last

    def perform(self, kind, p):
        if kind in ("comment", "nothing"):
            return []
        if kind == "gettext":
            return [self.string(p["WFTextActionText"])]
        if kind == "text.match":
            return [m[0] for m in re.finditer(icu(self.string(p["WFMatchTextPattern"])), self.string(p["text"]))]
        if kind == "text.combine":
            return ["\n".join(map(str, self.items(p["text"])))]
        if kind == "detect.text":
            return self.items(p["WFInput"])
        if kind == "detect.dictionary":
            return [json.loads(self.string(p["WFInput"]))]
        if kind == "getvalueforkey":
            found = self.items(p["WFInput"])
            return [found[0][p["WFDictionaryKey"]]] if found and p["WFDictionaryKey"] in found[0] else []
        if kind == "count":
            found = self.items(p["Input"])
            return [len(found) if p["WFCountType"] == "Items" else len("".join(found))]
        if kind == "getitemfromlist":
            return [self.items(p["WFInput"])[int(self.items(p["WFItemIndex"])[0]) - 1]]
        if kind == "choosefromlist":
            self.menus.append(self.items(p["WFInput"]))
            if self.choose is None:
                self.cancelled = True
                raise Stop
            return [self.menus[-1][self.choose]]
        if kind == "documentpicker.open":
            text = self.files.get(p["WFGetFilePath"])
            return [] if text is None else [self.readback(text)]
        if kind == "setitemname":
            self.name = p["WFName"]
            return self.items(p["WFInput"])
        if kind == "documentpicker.save":
            path = p["WFFileDestinationPath"]
            assert path.endswith("/" + self.name)
            self.files[path] = self.string(p["WFInput"])
            self.writes.append(path)
            return [self.files[path]]
        if kind == "getdevicedetails":
            return ["模擬器"]
        if kind in ("showresult", "output"):
            self.shown = self.string(p.get("Text", p.get("WFOutput")))
            return []
        if kind == "exit":
            raise Stop
        raise AssertionError("未支援的動作：" + kind)


class StructureTests(unittest.TestCase):
    def test_references_groups_and_isolation(self):
        for name, build in qa_m3.BUILDERS.items():
            seen, groups = set(), []
            for action in build()["WFWorkflowActions"]:
                kind, params = action["WFWorkflowActionIdentifier"], action["WFWorkflowActionParameters"]
                for item in walk(params):
                    if item.get("Type") == "ActionOutput":
                        self.assertIn(item["OutputUUID"], seen, name)
                    if "VariableName" in item:
                        self.assertTrue(any(g[0].endswith(".repeat.each") for g in groups), "重複變數只能在迴圈內使用")
                self.assertNotIn(params["UUID"], seen)
                seen.add(params["UUID"])
                if "GroupingIdentifier" in params:
                    entry = (kind, params["GroupingIdentifier"])
                    if params["WFControlFlowMode"] == 0:
                        groups.append(entry)
                    else:
                        self.assertEqual(groups[-1], entry)
                        if params["WFControlFlowMode"] == 2:
                            groups.pop()
                # 資料不得進入取代字串，也不得碰剪貼簿、腳本或正式設定。
                for banned in ("text.replace", "text.split", "clipboard", "script", "javascript", "ssh", "file.delete"):
                    self.assertNotIn(banned, kind)
                if name != "tunnel":
                    self.assertFalse(kind.endswith((".downloadurl", ".url", ".openurl")), "交付手機的 QA 不得連網")
                for key in ("WFGetFilePath", "WFFileDestinationPath"):
                    if key in params:
                        self.assertTrue(params[key].startswith(QA_DIR + "/"))
            self.assertEqual(groups, [])

    def test_mac_variant_only_changes_display(self):
        for name, build in qa_m3.BUILDERS.items():
            for a, b in zip(build()["WFWorkflowActions"], qa_m3.for_mac(build())["WFWorkflowActions"], strict=True):
                if a != b:
                    self.assertTrue(a["WFWorkflowActionIdentifier"].endswith((".showresult", ".notification")))
                    self.assertTrue(b["WFWorkflowActionIdentifier"].endswith(".output"))

    def test_fixtures_are_fake(self):
        for item in (STUDY, DEV, DEV_NEW, OFFICE_A, OFFICE_B):
            self.assertRegex(item["token"], r"\AQA_FAKE_TOKEN_[A-Za-z0-9_]+\Z")
            self.assertEqual(len(item["token"]), 43)
            self.assertIn("//qa-fake-", item["base_url"])

    def test_name_rule(self):
        for name in qa_m3.GOOD_NAMES + ["a" * 64]:
            self.assertRegex(name, icu(NAME_PATTERN))
        for name in [*qa_m3.BAD_NAMES.values(), "a" * 65, "bad\u2029name", "bad\x85name"]:
            self.assertNotRegex(name, icu(NAME_PATTERN))


class FlowTests(unittest.TestCase):
    def test_list_all_pass_and_leaves_hosts_for_share(self):
        run = Simulator(build_list()).run()
        self.assertTrue(run.shown.startswith("✅ 全部通過"), run.shown)
        self.assertEqual(run.menus, [])
        self.assertEqual(run.files[HOSTS_PATH], lines(STUDY, DEV_NEW, OFFICE_B, OFFICE_A))
        self.assertEqual(run.files[QA_DIR + "/list-report.txt"], run.shown)

    def test_list_reports_damage_instead_of_passing(self):
        for damage in (lambda t: t.replace("🖥️", "?"), lambda t: t.replace("$1", ""), lambda t: t + "\n",
                       lambda t: "\n".join(reversed(t.split("\n")))):
            shown = Simulator(build_list(), readback=damage).run().shown
            self.assertTrue(shown.startswith("❌ 有項目失敗"), shown)

    def test_share_keeps_content_and_returns_the_tapped_host(self):
        hosts = (STUDY, DEV_NEW, OFFICE_B, OFFICE_A)
        for index, item in enumerate(hosts):
            text = f"https://example.com/?q={index}#段落 🐾"
            run = Simulator(build_share(), share=text, files={HOSTS_PATH: lines(*hosts)}, choose=index).run()
            self.assertEqual(len(run.menus), 1)
            self.assertIn("✅ 選到的電腦正確", run.shown)
            self.assertIn(f"實際取到：{item['device_name']}・{item['device_id'][-4:]}", run.shown)
            self.assertIn(f"✅ 收到分享內容，{len(text)} 字", run.shown)
            self.assertTrue(run.shown.endswith("開頭：" + text))
            self.assertNotIn("example.com", run.files[QA_DIR + "/share-report.txt"], "分享內容不得留存")
            self.assertEqual(run.files[HOSTS_PATH], lines(*hosts))

    def test_share_cancel_writes_nothing(self):
        run = Simulator(build_share(), share="內容", files={HOSTS_PATH: lines(STUDY, DEV)}).run()
        self.assertTrue(run.cancelled)
        self.assertEqual((run.writes, run.shown), ([], None))

    def test_share_without_content_or_hosts(self):
        run = Simulator(build_share(), files={HOSTS_PATH: lines(STUDY, DEV)}, choose=0).run()
        self.assertIn("❌ 沒有收到分享內容", run.shown)
        run = Simulator(build_share(), share="內容").run()
        self.assertIn("請先執行", run.shown)
        self.assertEqual((run.writes, run.menus), ([], []))

    def select(self, text, choose=None):
        w = HostsWorkflow("test")
        w.action("output", "out", WFOutput=qa_m3.rich("[", w.select("s", w.text("t", text), "？"), "]"))
        return Simulator({"WFWorkflowActions": w.actions}, choose=choose).run()

    def test_select_zero_one_many(self):
        for text, expected in (("", "[]"), ("\n \n", "[]"), (lines(STUDY) + "\n\n", f"[{lines(STUDY)}]")):
            run = self.select(text)
            self.assertEqual((run.shown, run.menus), (expected, []))
        run = self.select(lines(OFFICE_A, OFFICE_B), 1)
        self.assertEqual(run.shown, f"[{lines(OFFICE_B)}]")
        self.assertEqual(run.menus, [["1. Office PC（Tailscale・c3c3）", "2. Office PC（簡易連線・d4d4）"]])


if __name__ == "__main__":
    unittest.main()
