"""多電腦清單 hosts.txt 的讀取、原地更新、移除、保存與選擇（SPEC 15.4）。

每行一筆 JSON。資料一律不放進正則的取代字串；放進比對樣式時以 \\Q…\\E 包住，
因此名稱必須先通過 NAME_PATTERN（不含反斜線），才不會提前結束引用。
"""
from __future__ import annotations

from workflow import Workflow, attachment, rich

FIELDS = ("device_id", "device_name", "transport", "base_url", "token")
# 只認整行的 JSON 物件，空行、空白行與檔尾換行自然不算一台。
LINE_PATTERN = r"(?m)^\{[^\r\n]+\}$"
OPTION_PATTERN = r"(?m)^[^\r\n]+$"
DEVICE_ID_PATTERN = r"\Ah_[0-9a-f]{32}\z"
# Zl／Zp（U+2028、U+2029）在 ICU 也算換行，會讓一筆被切成兩行。
NAME_PATTERN = r'\A[^"\\\p{Cc}\p{Zl}\p{Zp}]{1,64}\z'


def variable(name: str) -> dict:
    return attachment({"Type": "Variable", "VariableName": name})


REPEAT_ITEM = variable("Repeat Item")
REPEAT_INDEX = variable("Repeat Index")


class HostsWorkflow(Workflow):
    # ---- 基本動作 ----

    def repeat(self, label, items):
        self.action("repeat.each", label, WFInput=items, WFControlFlowMode=0,
                    GroupingIdentifier=self.uid(label))

    def end_repeat(self, label):
        """回傳「重複結果」：每一輪最後一個動作的輸出，依序組成清單。"""
        return self.action("repeat.each", label + "/end", WFControlFlowMode=2,
                           GroupingIdentifier=self.uid(label))

    def count(self, label, items, kind="Items"):
        return self.action("count", label, Input=items, WFCountType=kind)

    def join(self, label, items):
        return self.action("text.combine", label, text=items, WFTextSeparator="New Lines",
                           ShowWhenRun=False)

    def equals(self, label, value, expected):
        """逐字相等才有輸出；「如果」的文字比較不保證區分大小寫，所以不用。"""
        return self.match(label, value, rich(r"\A\Q", expected, r"\E\z"))

    # ---- 讀寫 ----

    def load(self, label, path):
        """讀取文字檔；檔案不存在時輸出為空，不報錯。"""
        file = self.action("documentpicker.open", label + "/open", WFGetFilePath=path,
                           WFFileErrorIfNotFound=False, WFFileStorageService="iCloud Drive",
                           WFShowFilePicker=False)
        return self.action("detect.text", label + "/text", WFInput=file)

    def save(self, label, text, path):
        """覆寫後讀回；完全一致才有輸出，呼叫端以 If has any value 判斷。"""
        named = self.action("setitemname", label + "/name", WFInput=text,
                            WFName=path.rsplit("/", 1)[-1], WFDontIncludeFileExtension=False)
        self.action("documentpicker.save", label + "/save", WFInput=named,
                    WFAskWhereToSave=False, WFSaveFileOverwrite=True,
                    WFFileStorageService="iCloud Drive", WFFileDestinationPath=path)
        return self.equals(label + "/verified", self.load(label + "/readback", path), text)

    def lines(self, label, text):
        return self.match(label, text, LINE_PATTERN)

    def compose(self, label, values):
        """組出一行 JSON，解析回原欄位都相同才有輸出。values 須先各自通過格式檢查。"""
        parts = []
        for index, key in enumerate(FIELDS):
            parts += ["{" if index == 0 else ",", f'"{key}":"', values[key], '"']
        line = self.text(label + "/line", *parts, "}")
        parsed = self.action("detect.dictionary", label + "/parsed", WFInput=line)
        original = self.text(label + "/original", *self._joined(values))
        restored = self.text(label + "/restored", *self._joined(
            {key: self.value(f"{label}/{key}", parsed, key) for key in FIELDS}))
        same = self.equals(label + "/same", restored, original)
        self.begin(label + "/roundtrip", same)
        self.text(label + "/verified-line", line)
        self.otherwise(label + "/roundtrip")
        self.action("nothing", label + "/rejected")
        return self.end(label + "/roundtrip")

    @staticmethod
    def _joined(values):
        return [part for key in FIELDS for part in (values[key], "\n")]

    def upsert(self, label, text, line, device_id):
        """同一 device_id 原地替換，沒有才附加在最後；其他行逐字保留。"""
        self.repeat(label + "/each", self.lines(label + "/lines", text))
        self.begin(label + "/hit", self._has_id(label + "/id", REPEAT_ITEM, device_id))
        self.text(label + "/new", line)
        self.otherwise(label + "/hit")
        self.text(label + "/keep", REPEAT_ITEM)
        self.end(label + "/hit")
        kept = self.join(label + "/kept", self.end_repeat(label + "/each"))
        self.begin(label + "/found", self._has_id(label + "/exists", text, device_id))
        self.text(label + "/replaced", kept)
        self.otherwise(label + "/found")
        self.text(label + "/appended", kept, "\n", line)
        return self._clean(label, self.end(label + "/found"))

    def remove(self, label, text, device_id):
        self.repeat(label + "/each", self.lines(label + "/lines", text))
        self.begin(label + "/hit", self._has_id(label + "/id", REPEAT_ITEM, device_id))
        self.action("nothing", label + "/drop")
        self.otherwise(label + "/hit")
        self.text(label + "/keep", REPEAT_ITEM)
        self.end(label + "/hit")
        return self._clean(label, self.join(label + "/kept", self.end_repeat(label + "/each")))

    def _has_id(self, label, value, device_id):
        # 所有欄位都不含引號，所以鍵名不可能由電腦名稱偽造。
        return self.match(label, value, rich('"device_id":"', device_id, '"'))

    def _clean(self, label, text):
        return self.join(label + "/clean", self.lines(label + "/clean-lines", text))

    # ---- 選擇 ----

    def labels(self, label, text, lines):
        """清單選項：「序號. 名稱」，同名時加上連線方式與識別碼末四碼。序號使選項必定唯一。"""
        self.repeat(label + "/each", lines)
        host = self.action("detect.dictionary", label + "/host", WFInput=REPEAT_ITEM)
        name = self.value(label + "/name", host, "device_name")
        same_name = rich(r'(?s)"device_name":"\Q', name, r'\E".*"device_name":"\Q', name, r'\E"')
        self.begin(label + "/duplicate", self.match(label + "/same-name", text, same_name))
        transport = self.value(label + "/transport", host, "transport")
        self.begin(label + "/kind", self.match(label + "/tailscale", transport, r"\Atailscale\z"))
        self.text(label + "/kind-a", "Tailscale")
        self.otherwise(label + "/kind")
        self.text(label + "/kind-b", "簡易連線")
        kind = self.end(label + "/kind")
        tail = self.match(label + "/tail", self.value(label + "/device-id", host, "device_id"),
                          r"[0-9a-f]{4}\z")
        self.text(label + "/long", REPEAT_INDEX, ". ", name, "（", kind, "・", tail, "）")
        self.otherwise(label + "/duplicate")
        self.text(label + "/short", REPEAT_INDEX, ". ", name)
        self.end(label + "/duplicate")
        return self.end_repeat(label + "/each")

    def pick(self, label, lines, chosen):
        """以選項開頭的序號取回那一行，不靠名稱反查。"""
        index = self.match(label + "/index", chosen, r"\A[0-9]+")
        return self.action("getitemfromlist", label + "/line", WFInput=lines,
                           WFItemSpecifier="Item At Index", WFItemIndex=index)

    def choose(self, label, options, prompt):
        """使用者取消時會直接結束整支捷徑，後面的動作都不執行；呼叫前只能讀、不能有副作用。"""
        return self.action("choosefromlist", label, WFInput=options,
                           WFChooseFromListActionPrompt=prompt,
                           WFChooseFromListActionSelectMultiple=False)

    def select(self, label, text, prompt, extra=None, handle=None):
        """一台直接回傳；兩台以上跳一次清單。沒有電腦時輸出為空，由呼叫端處理。

        extra 是只在兩台以上時附在清單最後的選項；選到時執行 handle(選項, 各行)，
        該段必須自行結束捷徑。
        """
        lines = self.lines(label + "/lines", text)
        self.begin(label + "/multiple", self.count(label + "/count", lines), 2, WFNumberValue="1")
        options = menu = self.labels(label + "/labels", text, lines)
        if extra:
            listed = self.text(label + "/menu", self.join(label + "/listed", options), "\n", extra)
            menu = self.match(label + "/options", listed, OPTION_PATTERN)
        chosen = self.choose(label + "/choose", menu, prompt)
        if extra:
            self.begin(label + "/extra", self.equals(label + "/is-extra", chosen, extra))
            handle(options, lines)
            self.end(label + "/extra")
        self.text(label + "/picked", self.pick(label + "/pick", lines, chosen))
        self.otherwise(label + "/multiple")
        self.text(label + "/only", lines)
        return self.end(label + "/multiple")
