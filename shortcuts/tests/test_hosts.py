"""hosts.txt 動作組合：讀取、原地更新、移除、保存讀回與選擇。"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build import TARGETS
from hosts import FIELDS, HostsWorkflow, NAME_PATTERN
from simulator import Simulator, icu
from workflow import rich

PATH = "Test/hosts.txt"


URLS = {"tailscale": "https://{}.example.ts.net/tailblink/v1", "cloudflare": "https://{}.trycloudflare.com/v1"}


def host(tail, name, transport="tailscale"):
    return dict(zip(FIELDS, ("h_" + "0" * 28 + tail, name, transport, URLS[transport].format(tail), "T" * 43)))


def lines(*items):
    return "\n".join(json.dumps(item, ensure_ascii=False, separators=(",", ":")) for item in items)


STUDY, DEV = host("a1a1", "書房電腦 🖥️"), host("b2b2", "Dev $1 v2.0")
OFFICE_A, OFFICE_B = host("c3c3", "Office PC"), host("d4d4", "Office PC", "cloudflare")
DEV_NEW = host("b2b2", "R&D ${2} $0 v2.1 🚀", "cloudflare")


def damaged(line):
    """同一行的各種損壞；只要不是捷徑自己寫出的完整格式就無效。"""
    item = json.loads(line)
    swapped = {**{"token": item["token"]}, **item}
    return {"少了結尾": line[:-1], "少了開頭": line[1:], "截斷": line[:60], "冒號後有空白": line.replace(":", ": ", 1),
            "逗號後有空白": json.dumps(item, ensure_ascii=False), "行首空白": " " + line, "行尾空白": line + " ",
            "少一欄": lines({k: v for k, v in item.items() if k != "transport"}), "多一欄": lines({**item, "x": "1"}),
            "順序不同": lines(swapped), "兩筆黏在一起": line + line, "其他文字": "conflict",
            "識別碼": lines({**item, "device_id": "h_1"}), "名稱": lines({**item, "device_name": ""}),
            "憑證": lines({**item, "token": "短"}), "網址": lines({**item, "base_url": "https://evil.example/v1"}),
            "連線方式與網址不符": lines({**item, "transport": "cloudflare" if item["transport"] == "tailscale" else "tailscale"})}


def upsert(old, item):
    return lambda w: w.upsert("u", w.text("t", old), w.text("line", lines(item)), w.text("id", item["device_id"]))


def run(build, **options):
    """build(w) 回傳要觀察的輸出；以方括號包住，空值也看得出來。"""
    w = HostsWorkflow("test", TARGETS)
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

    def test_only_the_exact_written_format_is_a_line(self):
        for item in (DEV, OFFICE_B):
            for name, bad in damaged(lines(item)).items():
                for text, valid in ((bad, ""), (lines(STUDY) + "\n" + bad, lines(STUDY)), (bad + "\n\n" + lines(STUDY), lines(STUDY))):
                    with self.subTest(name, text=text):
                        self.check(lambda w: w.lines("l", w.text("t", text)), valid)
                        self.check(lambda w: w.count("n", w.damaged_lines("d", w.text("t", text))), 1)
        for text in ("", "\n \t\n", lines(STUDY), f"\n{lines(STUDY, DEV)}\n  \n{lines(OFFICE_B)}\n"):
            self.check(lambda w: w.damaged_lines("d", w.text("t", text)), "")

    def test_upsert_drops_damaged_lines_and_leaves_exactly_one(self):
        for name, bad in damaged(lines(DEV)).items():
            for item in (DEV, DEV_NEW):
                with self.subTest(name):
                    self.check(upsert(lines(STUDY) + "\n" + bad, item), lines(STUDY, item))
                    self.check(upsert(bad + "\n" + lines(STUDY), item), lines(STUDY, item))
        for old in ((DEV, DEV), (DEV, STUDY, DEV_NEW), (DEV, DEV_NEW, DEV, STUDY)):
            result = run(upsert(lines(*old), DEV_NEW)).notices[0]
            self.assertEqual(sorted(result[1:-1].split("\n")), sorted(lines(*{i["device_id"]: i for i in (*old, DEV_NEW)}.values()).split("\n")))

    def test_has_exactly_one(self):
        for old, expected in (((), False), ((STUDY,), False), ((STUDY, DEV), True), ((DEV,), True), ((DEV, STUDY, DEV_NEW), False)):
            result = run(lambda w: w.has_one("one", w.text("t", lines(*old)), w.text("id", DEV["device_id"])))
            self.assertEqual(result.notices != ["[]"], expected)

    def test_remove_drops_damaged_lines(self):
        for bad in damaged(lines(DEV)).values():
            self.check(lambda w: w.remove("r", w.text("t", f"{bad}\n{lines(STUDY, OFFICE_A)}"), w.text("id", STUDY["device_id"])), lines(OFFICE_A))

    def test_upsert_keeps_position_and_other_lines(self):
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
            w = HostsWorkflow("test", TARGETS)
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
