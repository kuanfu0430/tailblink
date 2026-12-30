"""hosts.txt 動作組合：讀取、原地更新、移除、保存讀回與選擇。"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hosts import FIELDS, HostsWorkflow, NAME_PATTERN
from simulator import Simulator, icu
from workflow import rich

PATH = "Test/hosts.txt"


def host(tail, name, transport="tailscale"):
    return dict(zip(FIELDS, ("h_" + "0" * 28 + tail, name, transport, f"https://{tail}.example/v1", "T" * 43)))


def lines(*items):
    return "\n".join(json.dumps(item, ensure_ascii=False, separators=(",", ":")) for item in items)


STUDY, DEV = host("a1a1", "書房電腦 🖥️"), host("b2b2", "Dev $1 v2.0")
OFFICE_A, OFFICE_B = host("c3c3", "Office PC"), host("d4d4", "Office PC", "cloudflare")
DEV_NEW = host("b2b2", "R&D ${2} $0 v2.1 🚀", "cloudflare")


def run(build, **options):
    """build(w) 回傳要觀察的輸出；以方括號包住，空值也看得出來。"""
    w = HostsWorkflow("test")
    w.action("output", "out", WFOutput=rich("[", build(w), "]"))
    return Simulator({"WFWorkflowActions": w.actions}, **options).run()


class HostsTests(unittest.TestCase):
    def check(self, build, expected, **options):
        result = run(build, **options)
        self.assertEqual(result.notices, [f"[{expected}]"])
        return result

    def test_lines_ignore_blank_lines_and_missing_file(self):
        for text, count in ((None, 0), ("", 0), ("\n \n", 0), (lines(STUDY), 1), (lines(STUDY) + "\n", 1),
                            (f"\n{lines(STUDY)}\n\n{lines(DEV)}\n   \n\n{lines(OFFICE_A)}\n\n", 3)):
            self.check(lambda w: w.count("n", w.lines("l", w.load("f", PATH))), count,
                       files={} if text is None else {PATH: text})

    def test_upsert_keeps_position_and_other_lines(self):
        def upsert(old, item):
            return lambda w: w.upsert("u", w.text("t", old), w.text("line", lines(item)), w.text("id", item["device_id"]))
        self.check(upsert("", STUDY), lines(STUDY))
        self.check(upsert(f"\n{lines(STUDY)}\n\n{lines(DEV)}\n", OFFICE_A), lines(STUDY, DEV, OFFICE_A))
        self.check(upsert(lines(STUDY, DEV, OFFICE_A), DEV_NEW), lines(STUDY, DEV_NEW, OFFICE_A))
        self.check(upsert(lines(STUDY, OFFICE_A), OFFICE_B), lines(STUDY, OFFICE_A, OFFICE_B))

    def test_remove_only_affects_one_of_same_name(self):
        self.check(lambda w: w.remove("r", w.text("t", lines(STUDY, OFFICE_A, OFFICE_B)), w.text("id", OFFICE_A["device_id"])),
                   lines(STUDY, OFFICE_B))

    def test_compose_requires_exact_roundtrip(self):
        def compose(item):
            return lambda w: w.compose("c", {key: w.text("in/" + key, value) for key, value in item.items()})
        for item in (STUDY, DEV, DEV_NEW):
            self.check(compose(item), lines(item))
        for name in ('a"b', 'a","token":"x'):
            self.check(compose({**STUDY, "device_name": name}), "")

    def test_save_reports_mismatch(self):
        def save(w):
            return w.save("s", w.text("t", lines(STUDY, DEV)), PATH)
        self.check(save, lines(STUDY, DEV))
        for damage in (lambda t: t.replace("🖥️", "?"), lambda t: t + "\n", lambda t: t.lower()):
            self.check(save, "", readback=damage)

    def test_name_rule(self):
        for name in ("書房電腦 🖥️", "Dev $1 v2.0", "a" * 64):
            self.assertRegex(name, icu(NAME_PATTERN))
        for name in ("", 'a"b', "a\\b", "a\nb", "a\rb", "a\tb", "a\u2028b", "a\u2029b", "a\x85b", "a" * 65):
            self.assertNotRegex(name, icu(NAME_PATTERN))

    def test_select_zero_one_many(self):
        def select(text):
            return lambda w: w.select("s", w.text("t", text), "？")
        for text, expected in (("", ""), (lines(STUDY) + "\n\n", lines(STUDY))):
            self.assertEqual(self.check(select(text), expected).menus, [])
        hosts = (STUDY, DEV, OFFICE_A, OFFICE_B)
        for index, item in enumerate(hosts):
            result = self.check(select(lines(*hosts)), lines(item), choose=[index])
            self.assertEqual(result.menus, [("？", ["1. 書房電腦 🖥️", "2. Dev $1 v2.0", "3. Office PC（Tailscale・c3c3）",
                                                    "4. Office PC（簡易連線・d4d4）"])])

    def test_select_extra_option_only_with_several_hosts(self):
        def select(text):
            def handle(options, found):
                w.action("output", "handled", WFOutput=rich("移除：", w.pick("p", found, w.choose("c", options, "哪一台？"))))
            w = HostsWorkflow("test")
            w.action("output", "out", WFOutput=rich("[", w.select("s", w.text("t", text), "？", "移除電腦…", handle), "]"))
            return {"WFWorkflowActions": w.actions}
        self.assertEqual(Simulator(select(lines(STUDY))).run().menus, [])
        result = Simulator(select(lines(STUDY, DEV)), choose=[2, 1]).run()
        self.assertEqual([menu[1] for menu in result.menus],
                         [["1. 書房電腦 🖥️", "2. Dev $1 v2.0", "移除電腦…"], ["1. 書房電腦 🖥️", "2. Dev $1 v2.0"]])
        self.assertEqual(result.notices, ["移除：" + lines(DEV)])
        self.assertEqual(Simulator(select(lines(STUDY, DEV)), choose=[1]).run().notices, [f"[{lines(DEV)}]"])


if __name__ == "__main__":
    unittest.main()
