"""依序執行 builder 產生的動作，抓出引用、分支與副作用錯誤。

只反映本專案對原生動作的假設，不能取代 Mac 或 iPhone 的實際執行結果（見 native_test.py）。
"""
import json
import re
import secrets


class Stop(Exception):
    """捷徑結束：停止動作、使用者取消或原生錯誤。"""


def icu(pattern):
    """把用到的 ICU 語法轉成 Python re。"""
    pattern = re.sub(r"\\Q(.*?)\\E", lambda m: re.escape(m[1]), pattern, flags=re.S)
    for old, new in ((r"\z", r"\Z"), (r"\p{Cc}", r"\x00-\x1f\x7f-\x9f"), (r"\p{Zl}", "\u2028"), (r"\p{Zp}", "\u2029")):
        pattern = pattern.replace(old, new)
    return pattern


def walk(value):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from walk(item)


# 票券效期（秒），與 internal/pairing 及 internal/simple 相同。
LIFETIMES = {"tailscale": 15 * 60, "cloudflare": 5 * 60}


class Computer:
    """一台電腦的 API；行為對應 internal/api、internal/pairing 與 internal/simple。"""

    def __init__(self, device_id, name, transport, base_url, token):
        self.device_id, self.name, self.transport, self.base_url, self.token = device_id, name, transport, base_url, token
        self.text, self.tickets, self.now, self.online, self.override = "", {}, 0, True, {}

    def invite(self, ticket):
        if self.transport == "cloudflare":
            self.tickets.clear()  # 簡易連線只保留最新一張
        self.tickets[ticket] = self.now + LIFETIMES[self.transport]
        return json.dumps({"version": 2, "transport": self.transport, "base_url": self.base_url, "ticket": ticket})

    def handle(self, method, path, headers, body):
        if "raw" in self.override:
            return self.override["raw"]
        if path == "/pair":
            assert method == "POST" and "Authorization" not in headers
            assert set(body) == {"version", "ticket"} and body["version"] == "2"
            if self.now >= self.tickets.get(body["ticket"], self.now):
                return {"ok": False, "error": {"code": "not_paired", "message": "配對已失效，請在電腦上重新顯示配對 QR。"}}
            del self.tickets[body["ticket"]]
            if self.transport == "cloudflare":
                self.token = secrets.token_urlsafe(32)  # 每次兌換都換新憑證，舊的立即失效
            # base_url 故意不同：捷徑只能保存自己驗證過的網址。
            return {"ok": True, "version": 2, "transport": self.transport, "base_url": "https://response.invalid/v1",
                    "device_id": self.device_id, "device_name": self.name, "token": self.token, **self.override}
        assert path == "/clipboard/text"
        if headers.get("Authorization") != "Bearer " + self.token:
            return {"ok": False, "error": {"code": "not_paired", "message": "配對已失效，請在電腦上重新顯示配對 QR。"}}
        if method == "POST":
            self.text = body["text"]
            return {"ok": True, "device_name": self.name, "bytes": len(self.text.encode())}
        return {"ok": True, "device_name": self.name, **({"text": self.text} if self.text else {"empty": True})}


class Simulator:
    def __init__(self, workflow, *, share=None, clipboard="", files=None, choose=(), computers=(), readback=lambda t: t,
                 on_request=lambda simulator: None):
        self.actions = [(a["WFWorkflowActionIdentifier"].removeprefix("is.workflow.actions."),
                         a["WFWorkflowActionParameters"]) for a in workflow["WFWorkflowActions"]]
        self.share, self.clipboard, self.files, self.readback = share, clipboard, dict(files or {}), readback
        self.choose, self.computers, self.on_request = list(choose), list(computers), on_request
        self.outputs, self.variables = {}, {}
        self.writes, self.menus, self.notices, self.requests, self.trace = [], [], [], [], []
        self.failed = self.cancelled = False

    # ---- 取值 ----

    def items(self, value):
        coercions = []
        if isinstance(value, dict):
            value = value.get("Value", value)
            coercions = value.get("Aggrandizements", [])
        if not isinstance(value, dict):
            return [value]
        if "string" in value:
            return [self.string(value)]
        if value["Type"] == "ExtensionInput":
            return [] if self.share is None else [self.share]
        if value["Type"] == "Variable":
            return self.items(value["Variable"]) if "Variable" in value else self.variables.get(value["VariableName"], [])
        found = self.outputs.get(value["OutputUUID"], [])
        return [bool(item) for item in found] if coercions else found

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

    def fields(self, value):
        return {self.string(item["WFKey"]): self.string(item["WFValue"])
                for item in value["Value"]["WFDictionaryFieldValueItems"]}

    # ---- 執行 ----

    def run(self):
        try:
            self.block(0, len(self.actions))
        except Stop:
            pass
        return self

    def marks(self, start):
        group = self.actions[start][1]["GroupingIdentifier"]
        return [i for i, (_, p) in enumerate(self.actions) if p.get("GroupingIdentifier") == group]

    def block(self, start, end):
        """執行一段動作，回傳最後一個動作的輸出（If 結果與重複結果的來源）。"""
        last, index = [], start
        while index < end:
            kind, params = self.actions[index]
            if kind == "conditional":
                marks = self.marks(index)
                value = self.items(params["WFInput"])
                truth = {100: lambda: bool(value), 101: lambda: not value, 4: lambda: value == [True],
                         2: lambda: float(value[0]) > float(params["WFNumberValue"])}[params["WFCondition"]]()
                last = (self.block(index + 1, marks[1]) if truth else
                        self.block(marks[1] + 1, marks[-1]) if len(marks) == 3 else [])
                index = marks[-1]
            elif kind == "repeat.each":
                marks = self.marks(index)
                saved, last = dict(self.variables), []
                for number, item in enumerate(self.items(params["WFInput"]), 1):
                    self.variables = {**saved, "Repeat Item": [item], "Repeat Index": [number]}
                    last += self.block(index + 1, marks[1])
                self.variables, index = saved, marks[1]
            else:
                self.trace.append(kind)
                last = self.perform(kind, params)
            self.outputs[self.actions[index][1]["UUID"]] = last
            index += 1
        return last

    def perform(self, kind, p):
        if kind in ("comment", "nothing", "delay", "io.tailscale.ipn.ios.ConnectIntent"):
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
            try:
                found = json.loads(self.string(p["WFInput"]))
            except json.JSONDecodeError:
                return []
            return [found] if isinstance(found, dict) else []
        if kind == "getvalueforkey":
            found = self.items(p["WFInput"])
            for key in p["WFDictionaryKey"].split("."):
                found = [found[0][key]] if found and key in found[0] else []
            return found
        if kind == "count":
            return [len(self.items(p["Input"]))]
        if kind == "getitemfromlist":
            return [self.items(p["WFInput"])[int(self.items(p["WFItemIndex"])[0]) - 1]]
        if kind == "choosefromlist":
            self.menus.append((p["WFChooseFromListActionPrompt"], self.items(p["WFInput"])))
            if not self.choose:
                self.cancelled = True
                raise Stop
            return [self.menus[-1][1][self.choose.pop(0)]]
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
        if kind == "getclipboard":
            return [self.clipboard] if self.clipboard else []
        if kind == "setclipboard":
            assert p["WFLocalOnly"] is True
            self.clipboard = self.string(p["WFInput"])
            return []
        if kind == "url":
            return [self.string(p["WFURLActionURL"])]
        if kind == "downloadurl":
            return self.download(p)
        if kind == "notification":
            self.notices.append(self.string(p["WFNotificationActionBody"]))
            return []
        if kind == "output":
            self.notices.append(self.string(p["WFOutput"]))
            raise Stop
        if kind == "exit":
            raise Stop
        raise AssertionError("未支援的動作：" + kind)

    def download(self, p):
        url = self.string(p["WFURL"])
        headers = self.fields(p["WFHTTPHeaders"])
        body = self.fields(p["WFJSONValues"]) if p["WFHTTPMethod"] == "POST" else None
        for computer in self.computers:
            if url.startswith(computer.base_url + "/"):
                path = url.removeprefix(computer.base_url)
                self.requests.append((computer.name, p["WFHTTPMethod"], path))
                self.on_request(self)
                if not computer.online:
                    break
                answer = computer.handle(p["WFHTTPMethod"], path, headers, body)
                return [answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)]
        self.failed = True  # 名稱解析或連線失敗：由系統中止，捷徑無法攔截。
        raise Stop
