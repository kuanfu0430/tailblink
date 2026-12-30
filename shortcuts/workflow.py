"""產生原生捷徑動作的基本工具；不含 TailBlink 的流程。"""
from __future__ import annotations

import json
import uuid


def attachment(value: dict) -> dict:
    return {"Value": value, "WFSerializationType": "WFTextTokenAttachment"}


def rich(*parts) -> dict:
    """文字與變數混排；變數位置以 UTF-16 計算，否則 Emoji 後面的變數會錯位。"""
    text, attachments = "", {}
    for part in parts:
        if isinstance(part, dict):
            offset = len(text.encode("utf-16-le")) // 2
            attachments[f"{{{offset}, 1}}"] = part["Value"]
            text += "\ufffc"
        else:
            text += str(part)
    value = {"string": text}
    if attachments:
        value["attachmentsByRange"] = attachments
    return {"Value": value, "WFSerializationType": "WFTextTokenString"}


def fields(items: dict) -> dict:
    return {"WFSerializationType": "WFDictionaryFieldValue", "Value": {
        "WFDictionaryFieldValueItems": [
            {"WFItemType": 0, "WFKey": rich(key),
             "WFValue": rich(*value) if isinstance(value, tuple) else rich(value)}
            for key, value in items.items()
        ]}}


SHORTCUT_INPUT = attachment({"Type": "ExtensionInput"})


class Workflow:
    def __init__(self, direction: str):
        self.direction = direction
        self.actions = []

    def uid(self, label: str) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"tailblink/multi-host/{self.direction}/{label}")).upper()

    def action(self, kind: str, label: str, **params) -> dict:
        identifier = kind if kind.startswith("io.") else "is.workflow.actions." + kind
        params["UUID"] = self.uid(label)
        self.actions.append({"WFWorkflowActionIdentifier": identifier,
                             "WFWorkflowActionParameters": params})
        output_names = {"detect.dictionary": "辭典", "getvalueforkey": "辭典值",
                        "url": "URL", "downloadurl": "URL內容", "conditional": "如果結果",
                        "documentpicker.open": "檔案", "getclipboard": "剪貼板",
                        "text.match": "符合項目"}
        return attachment({"Type": "ActionOutput", "OutputUUID": params["UUID"],
                           "OutputName": output_names.get(kind, "文字")})

    def text(self, label, *parts):
        return self.action("gettext", label, WFTextActionText=rich(*parts))

    def value(self, label, dictionary, key):
        return self.action("getvalueforkey", label, WFInput=dictionary, WFDictionaryKey=key)

    def match(self, label, value, pattern):
        return self.action("text.match", label, text=rich(value), WFMatchTextPattern=pattern,
                           WFMatchTextCaseSensitive=True, ShowWhenRun=False)

    # ---- 分支與結束 ----

    def begin(self, label, value, condition=100, **params):
        """預設條件為「有任何值」；101 為「沒有任何值」。"""
        self.action("conditional", label, WFInput={"Type": "Variable", "Variable": value},
                    WFCondition=condition, WFControlFlowMode=0,
                    GroupingIdentifier=self.uid(label), **params)

    def otherwise(self, label):
        self.action("conditional", label + "/else", WFControlFlowMode=1,
                    GroupingIdentifier=self.uid(label))

    def end(self, label):
        return self.action("conditional", label + "/end", WFControlFlowMode=2,
                           GroupingIdentifier=self.uid(label))

    def notify(self, label, *message):
        self.action("notification", label + "/notice", WFNotificationActionTitle="TailBlink",
                    WFNotificationActionBody=rich(*message), WFNotificationActionSound=False)

    def stop(self, label, *message):
        self.notify(label, *message)
        self.action("exit", label + "/stop")

    def stop_unless(self, label, value, *message):
        self.begin(label, value, 101)
        self.stop(label, *message)
        self.end(label)

    def require(self, label, value, pattern, *message):
        self.stop_unless(label, self.match(label + "/match", value, pattern), *message)

    # ---- 網路 ----

    def request(self, label, base, path, *, invalid, token=None, body=None, rejected=None):
        """回傳已確認 ok 的辭典；其他回應一律通知並結束。body 有值時為 POST。

        rejected(回應) 可在顯示電腦回報的錯誤之前加入動作。
        """
        address = self.text(label + "/address", base, path)
        url = self.action("url", label + "/url", WFURLActionURL=rich(address))
        params = dict(WFURL=rich(url), WFHTTPMethod="GET", ShowHeaders=True,
                      WFHTTPHeaders=fields({"Authorization": ("Bearer ", token)} if token else {}))
        if body is not None:
            params.update(WFHTTPMethod="POST", WFHTTPBodyType="JSON", WFJSONValues=fields(body))
        response = self.action("downloadurl", label + "/request", **params)
        parsed = self.action("detect.dictionary", label + "/response", WFInput=response)
        # 明確轉為布林，用單一 native boolean 條件，false 分支一律停止。
        ok = json.loads(json.dumps(self.value(label + "/ok", parsed, "ok")))
        ok["Value"]["Aggrandizements"] = [
            {"Type": "WFCoercionVariableAggrandizement", "CoercionItemClass": "WFBooleanContentItem"}]
        self.begin(label + "/success", ok, 4)
        self.action("nothing", label + "/continue")
        self.otherwise(label + "/success")
        error = self.value(label + "/error", parsed, "error.message")
        self.begin(label + "/error-message", error)
        if rejected:
            rejected(parsed)
        self.stop(label + "/api-error", error)
        self.otherwise(label + "/error-message")
        self.stop(label + "/invalid-response", invalid)
        self.end(label + "/error-message")
        self.end(label + "/success")
        return parsed
