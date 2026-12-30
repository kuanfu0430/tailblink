#!/usr/bin/env python3
"""M3 動工前的捷徑可行性驗證（SPEC 15.7）：只用合成資料，不碰正式設定。

「TailBlink QA：清單」自動判斷 hosts.txt 讀寫案例；「TailBlink QA：分享」驗證分享選單加電腦清單。
兩支都不連網、不讀寫剪貼簿，資料只放 iCloud Drive/Shortcuts/TailBlink-QA-M3/。
「TailBlink QA：隧道」只供 Mac 代測 P0-4，不交付手機。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import plistlib
from pathlib import Path

from build import ROOT, attachment, rich
from hosts import FIELDS, NAME_PATTERN, REPEAT_ITEM, HostsWorkflow

QA_DIR = "TailBlink-QA-M3"
HOSTS_PATH = QA_DIR + "/hosts.txt"
NAMES = {"list": "TailBlink QA：清單", "share": "TailBlink QA：分享", "tunnel": "TailBlink QA：隧道"}
OUTPUT = ROOT.parent / "build" / "qa-m3"


def host(tail, name, transport):
    """合成電腦；憑證一律是看得出來的假值，網址指向保留或不存在的名稱。"""
    site = f"qa-fake-{tail}"
    base = (f"https://{site}.example.ts.net/tailblink/v1" if transport == "tailscale"
            else f"https://{site}.trycloudflare.com/v1")
    return dict(zip(FIELDS, ("h_" + "0" * 28 + tail, name, transport, base,
                             f"QA_FAKE_TOKEN_{tail}_".ljust(43, "0"))))


STUDY = host("a1a1", "書房電腦 🖥️", "tailscale")
DEV = host("b2b2", "Dev $1 v2.0", "tailscale")
OFFICE_A = host("c3c3", "Office PC", "tailscale")
OFFICE_B = host("d4d4", "Office PC", "cloudflare")
# 改名、換連線方式、換憑證，device_id 不變。
DEV_NEW = {**host("b2b2", "R&D ${2} $0 v2.1 🚀", "cloudflare"),
           "token": "QA_FAKE_TOKEN_NEW_".ljust(43, "0")}
BAD_NAMES = {"引號": 'bad"name', "反斜線": "bad\\name", "換行": "bad\nname", "歸位": "bad\rname",
             "行分隔符": "bad\u2028name", "定位字元": "bad\tname", "空白名稱": ""}
GOOD_NAMES = [STUDY["device_name"], DEV["device_name"], DEV_NEW["device_name"]]


def line(item):
    return json.dumps(item, ensure_ascii=False, separators=(",", ":"))


def lines(*items):
    return "\n".join(map(line, items))


class QAWorkflow(HostsWorkflow):
    def __init__(self, name):
        super().__init__("qa-m3/" + name)
        self.results = []

    def flag(self, label, value, yes, no):
        self.begin(label, value)
        self.text(label + "/yes", yes)
        self.otherwise(label)
        self.text(label + "/no", no)
        return self.end(label)

    def check(self, label, title, actual, expected, shown=None):
        """逐字比對；前後加方括號，讓空值與頭尾空白也比得出來。"""
        wrapped = self.text(label + "/actual", "[", actual, "]")
        same = self.match(label + "/compare", wrapped, r"\A\Q[" + expected + r"]\E\z")
        self.begin(label + "/check", same)
        self.text(label + "/pass", "✅ ", title, "：", actual if shown is None else shown)
        self.otherwise(label + "/check")
        self.text(label + "/fail", "❌ ", title, "\n預期 [" + expected + "]\n實際 ", wrapped)
        self.results.append(self.end(label + "/check"))

    def response(self, label, item):
        """模擬配對回應：由 JSON 解析出欄位，和正式流程的資料來源一致。"""
        parsed = self.action("detect.dictionary", label,
                             WFInput=self.text(label + "/json", json.dumps(item, ensure_ascii=False)))
        return {key: self.value(f"{label}/{key}", parsed, key) for key in item}

    def store(self, label, text):
        """保存並重新讀檔；後續案例一律用讀回的內容，不用記憶體中的值。"""
        saved = self.save(label, text, HOSTS_PATH)
        word = self.flag(label + "/word", saved, "讀回一致", "讀回不符")
        return word, self.load(label + "/again", HOSTS_PATH)

    def finish(self, text, report):
        """結果留一份在 QA 資料夾，方便從同一個 iCloud 帳號的 Mac 核對。"""
        self.save("report", text, QA_DIR + "/" + report)
        self.action("showresult", "show", Text=rich(text))

    def device(self):
        model = self.action("getdevicedetails", "device-model", WFDeviceDetail="Device Model")
        system = self.action("getdevicedetails", "device-system", WFDeviceDetail="System Version")
        return self.text("device", model, " ", system)

    def workflow(self, name, share=False):
        return {
            "WFWorkflowName": NAMES[name],
            "WFWorkflowClientVersion": "3036.0.4.2", "WFWorkflowMinimumClientVersion": 1106,
            "WFWorkflowMinimumClientVersionString": "1106",
            "WFWorkflowIcon": {"WFWorkflowIconStartColor": 4274264319, "WFWorkflowIconGlyphNumber": 61440},
            "WFWorkflowActions": self.actions,
            "WFWorkflowInputContentItemClasses": ["WFStringContentItem", "WFURLContentItem"],
            "WFWorkflowTypes": ["ActionExtension"] if share else [],
            "WFWorkflowHasShortcutInputVariables": share or name == "tunnel",
            "WFWorkflowImportQuestions": [], "WFQuickActionSurfaces": [],
            "WFWorkflowOutputContentItemClasses": [], "WFWorkflowHasOutputFallback": False,
        }


def build_list():
    w = QAWorkflow("list")
    w.action("comment", "about", WFCommentActionText=
             "TailBlink QA｜自動檢查電腦清單檔的讀寫。只用假資料，不連網、不碰剪貼簿與正式設定。")

    # 讀取
    missing = w.lines("r1/lines", w.load("r1", QA_DIR + "/missing.txt"))
    w.check("r1", "讀取・沒有檔案，台數", w.count("r1/count", missing), "0")
    word, single = w.store("r2", w.text("r2/raw", line(STUDY)))
    w.check("r2-save", "保存・首次建立", word, "讀回一致")
    w.check("r2", "讀取・一台，台數", w.count("r2/count", w.lines("r2/lines", single)), "1")
    blanks = f"\n{line(STUDY)}\n\n{line(DEV)}\n   \n\n{line(OFFICE_A)}\n\n"
    word, multi = w.store("r3", w.text("r3/raw", blanks))
    w.check("r3-save", "保存・含空行", word, "讀回一致")
    found = w.lines("r3/lines", multi)
    w.check("r3", "讀取・三台夾雜空行，台數", w.count("r3/count", found), "3")
    w.check("r3-text", "讀取・三台內容與順序", w.join("r3/join", found),
            lines(STUDY, DEV, OFFICE_A), "逐字相同")

    # 寫入：每次都從檔案讀出、改寫、保存、再讀回。
    def upsert(label, title, text, item, expected):
        values = w.response(label + "/response", item)
        composed = w.compose(label + "/compose", values)
        updated = w.upsert(label + "/upsert", text, composed, values["device_id"])
        word, again = w.store(label, updated)
        w.check(label + "-save", "保存・" + title, word, "讀回一致")
        w.check(label, "寫入・" + title, again, lines(*expected), "逐字相同")
        return again

    text = upsert("w1", "新增同名電腦排最後", multi, OFFICE_B, (STUDY, DEV, OFFICE_A, OFFICE_B))
    text = upsert("w2", "更新第二台，位置不變", text, DEV_NEW, (STUDY, DEV_NEW, OFFICE_A, OFFICE_B))
    word, text = w.store("w3", w.remove("w3/remove", text, w.text("w3/id", OFFICE_A["device_id"])))
    w.check("w3-save", "保存・移除一台", word, "讀回一致")
    w.check("w3", "寫入・只移除同名中的一台", text, lines(STUDY, DEV_NEW, OFFICE_B), "逐字相同")
    text = upsert("w4", "移除後重新加入排最後", text, OFFICE_A, (STUDY, DEV_NEW, OFFICE_B, OFFICE_A))

    # 名稱
    def names(label, title, values, expected):
        parsed = w.response(label, {f"n{i}": value for i, value in enumerate(values)})
        words = []
        for index, value in enumerate(parsed.values()):
            matched = w.match(f"{label}/{index}", value, NAME_PATTERN)
            words += [w.flag(f"{label}/{index}/word", matched, "接受", "擋下"), " "]
        w.check(label, title, w.text(label + "/words", *words[:-1]), expected)

    names("n1", "名稱・" + "、".join(BAD_NAMES), BAD_NAMES.values(), " ".join(["擋下"] * len(BAD_NAMES)))
    names("n2", "名稱・中文、Emoji、$1、句點", GOOD_NAMES, " ".join(["接受"] * len(GOOD_NAMES)))

    # 選擇
    w.check("s1", "選擇・一台不跳清單", w.select("s1/select", single, "不應該出現這個清單"),
            line(STUDY), "直接取得該台")
    found = w.lines("s2/lines", text)
    labels = w.labels("s2/labels", text, found)
    w.check("s2", "選擇・清單文字與順序", w.join("s2/join", labels), "\n".join((
        "1. " + STUDY["device_name"], "2. " + DEV_NEW["device_name"],
        "3. Office PC（簡易連線・d4d4）", "4. Office PC（Tailscale・c3c3）")))
    w.repeat("s3/each", labels)
    w.text("s3/line", w.pick("s3/pick", found, REPEAT_ITEM))
    picked = w.join("s3/join", w.end_repeat("s3/each"))
    w.check("s3", "選擇・每個選項都取回自己那台", picked,
            lines(STUDY, DEV_NEW, OFFICE_B, OFFICE_A), "逐字相同")

    body = w.text("body", *[part for result in w.results for part in (result, "\n")])
    failed = w.match("failed", body, r"(?m)^❌")
    title = w.flag("title", failed, "❌ 有項目失敗", f"✅ 全部通過（{len(w.results)} 項）")
    w.finish(w.text("final", title, "\n", w.device(), "\n\n", body), "list-report.txt")
    return w.workflow("list")


def build_share():
    w = QAWorkflow("share")
    w.action("comment", "about", WFCommentActionText=
             "TailBlink QA｜從分享選單執行，確認選完電腦後分享內容還在。不連網、不傳送、不碰剪貼簿。")
    shared = attachment({"Type": "ExtensionInput"})
    # 分享內容必須在顯示清單前取得（SPEC 15.3）。
    w.begin("source", shared)
    w.action("detect.text", "shared-text", WFInput=shared)
    w.otherwise("source")
    w.text("no-share", "")
    received = w.end("source")
    text = w.load("hosts", HOSTS_PATH)
    w.begin("no-hosts", w.lines("any-host", text), 101)
    w.action("showresult", "need-list", Text=rich("請先執行「TailBlink QA：清單」，再測分享。"))
    w.action("exit", "need-list/stop")
    w.end("no-hosts")

    chosen_line = w.select("select", text, "要傳到哪一台？")
    # 清單只在 select 內出現一次；這裡引用同一個動作的輸出，核對點的和取到的是同一筆。
    chosen = attachment({"Type": "ActionOutput", "OutputUUID": w.uid("select/choose"),
                         "OutputName": "選擇的項目"})
    parsed = w.action("detect.dictionary", "chosen-host", WFInput=chosen_line)
    name = w.value("chosen-name", parsed, "device_name")
    tail = w.match("chosen-tail", w.value("chosen-id", parsed, "device_id"), r"[0-9a-f]{4}\z")
    agrees = w.match("agrees", chosen, rich(r"\A[0-9]+\. \Q", name, r"\E(?:（[^）]*・", tail, "）)?\\z"))
    verdict = w.flag("verdict", agrees, "✅ 選到的電腦正確", "❌ 選到的電腦不符")
    w.begin("length", w.match("not-empty", received, r"(?s)\A.+\z"))
    size = w.text("size", "✅ 收到分享內容，", w.count("characters", received, "Characters"), " 字")
    w.otherwise("length")
    w.text("size-none", "❌ 沒有收到分享內容")
    size = w.end("length")
    summary = w.text("summary", verdict, "\n你點的：", chosen, "\n實際取到：", name, "・", tail,
                     "\n", size)
    # 檔案只記選擇與字數；使用者分享的文字只顯示在畫面，不留存。
    old = w.load("history", QA_DIR + "/share-report.txt")
    w.save("report", w.text("entry", old, "\n", w.device(), "\n", summary, "\n"),
           QA_DIR + "/share-report.txt")
    w.action("showresult", "show", Text=rich(
        summary, "\n開頭：", w.match("start", received, r"(?s)\A.{1,60}")))
    return w.workflow("share", share=True)


def build_tunnel():
    """輸入網址，沿用正式版的請求與回應處理，觀察隧道停止後會走到哪個分支。

    另接受 loopback，用來重播擷取到的 Cloudflare 錯誤頁。
    """
    w = QAWorkflow("tunnel")
    base = w.action("detect.text", "base", WFInput=attachment({"Type": "ExtensionInput"}))
    w.require("base-valid", base, r"\A(?:https://[a-z0-9-]+\.trycloudflare\.com|http://127\.0\.0\.1:[0-9]+)/v1\z",
              "測試網址無效")
    w.request("probe", base, "QA_FAKE_TOKEN".ljust(43, "0"), "/clipboard/text")
    w.stop("done", "電腦回應成功")
    return w.workflow("tunnel")


BUILDERS = {"list": build_list, "share": build_share, "tunnel": build_tunnel}


def for_mac(workflow):
    """命令列無法讀取畫面結果，所以 Mac 版只把顯示改成輸出；其他動作與交付版相同。"""
    for action in workflow["WFWorkflowActions"]:
        kind, params = action["WFWorkflowActionIdentifier"], action["WFWorkflowActionParameters"]
        if kind.endswith((".showresult", ".notification")):
            action["WFWorkflowActionIdentifier"] = "is.workflow.actions.output"
            action["WFWorkflowActionParameters"] = {
                "WFOutput": params.get("Text", params.get("WFNotificationActionBody")),
                "UUID": params["UUID"]}
    return workflow


def variants():
    """檔名就是匯入後的捷徑名稱：簽署器會移除 WFWorkflowName。"""
    for name in ("list", "share"):
        yield NAMES[name], BUILDERS[name]()
    for name in BUILDERS:
        yield NAMES[name] + " Mac", for_mac(BUILDERS[name]())


def main():
    from sign import command, semantic, unpack
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("build", "sign", "verify"),
                        help="sign／verify 需在 macOS 執行，sign 另需登入 iCloud")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    (args.output / "unsigned").mkdir(parents=True, exist_ok=True)
    manifest = {}
    for name, workflow in variants():
        raw = plistlib.dumps(workflow, fmt=plistlib.FMT_BINARY, sort_keys=True)
        source = args.output / "unsigned" / f"{name}.shortcut"
        source.write_bytes(raw)
        entry = manifest[name] = {"actions": len(workflow["WFWorkflowActions"]),
                                  "source_sha256": hashlib.sha256(raw).hexdigest()}
        if args.mode != "build":
            artifact = args.output / f"{name}.shortcut"
            if args.mode == "sign":
                command(["shortcuts", "sign", "--mode", "anyone", "--input", str(source),
                         "--output", str(artifact)])
            if semantic(unpack(artifact)) != semantic(workflow):
                raise ValueError(f"簽署後內容與來源不同：{artifact.name}")
            entry["artifact_sha256"] = hashlib.sha256(artifact.read_bytes()).hexdigest()
        print(name, json.dumps(entry))
    (args.output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
