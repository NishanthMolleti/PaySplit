"""Runs a generated workflow plist with scripted answers.

This is a model of Shortcuts, not Shortcuts. Where Apple's behaviour is not
documented it raises instead of guessing: unknown actions or parameters, empty
input to a text action, unset variables, and comparing plain text with "has any
value" (an empty text may or may not count as a value).
"""
import json
import re
import urllib.error
import urllib.request

PREFIX = "is.workflow.actions."
SLOT = "\ufffc"
REAL_API = "https://secure.splitwise.com/api/v3.0"


class SimError(Exception):
    pass


class _Exit(Exception):
    pass


class Transaction:
    """The Wallet transaction. Amount is text as the phone would show it."""

    def __init__(self, merchant, amount):
        self.properties = {"Merchant": merchant, "Amount": amount}


class Matches(list):
    """Result of Match Text; empty means it has no value."""


ALLOWED = {
    "comment": {"WFCommentActionText"},
    "gettext": {"WFTextActionText"},
    "setvariable": {"WFVariableName", "WFInput"},
    "appendvariable": {"WFVariableName", "WFInput"},
    "text.replace": {"WFInput", "WFReplaceTextFind", "WFReplaceTextReplace",
                     "WFReplaceTextRegularExpression", "WFReplaceTextCaseSensitive"},
    "text.match": {"WFMatchTextPattern", "text", "WFMatchTextCaseSensitive"},
    "detect.dictionary": {"WFInput"},
    "getvalueforkey": {"WFInput", "WFGetDictionaryValueType", "WFDictionaryKey"},
    "delay": {"WFDelayTime"},
    "math": {"WFInput", "WFMathOperation", "WFMathOperand"},
    "ask": {"WFAskActionPrompt", "WFInputType", "WFAskActionDefaultAnswer"},
    "choosefromlist": {"WFInput", "WFChooseFromListActionPrompt"},
    "choosefrommenu": {"GroupingIdentifier", "WFControlFlowMode", "WFMenuPrompt", "WFMenuItems",
                       "WFMenuItemTitle"},
    "conditional": {"GroupingIdentifier", "WFControlFlowMode", "WFInput", "WFCondition",
                    "WFConditionalActionString"},
    "downloadurl": {"WFURL", "WFHTTPMethod", "ShowHeaders", "WFHTTPHeaders", "WFHTTPBodyType",
                    "WFJSONValues"},
    "alert": {"WFAlertActionTitle", "WFAlertActionMessage", "WFAlertActionCancelButtonShown"},
    "notification": {"WFNotificationActionTitle", "WFNotificationActionBody"},
    "setclipboard": {"WFInput"},
    "openapp": {"WFAppIdentifier", "WFSelectedApp"},
    "exit": set(),
}


def key_path(value, path):
    """Get Dictionary Value: dots always separate keys and lists start at 1."""
    for part in path.split("."):
        if isinstance(value, dict):
            value = value.get(part)
        elif isinstance(value, list) and re.fullmatch("[0-9]+", part):
            index = int(part) - 1
            value = value[index] if 0 <= index < len(value) else None
        else:
            return None
    return value


class Simulator:
    """answers: a list of (kind, answer) with kind "ask", "list" or "menu".

    An answer of None accepts the default of an "ask". Every prompt is recorded in
    .prompts as (kind, prompt, default or options); leftover answers are an error.
    """

    def __init__(self, workflow, api_url, answers=(), shortcut_input=None, setup=None,
                 decimal_separator="."):
        self.actions = workflow["WFWorkflowActions"]
        self.api_url = api_url
        self.answers = list(answers)
        self.input = shortcut_input
        self.separator = decimal_separator
        self.variables, self.outputs = {}, {}
        self.prompts, self.alerts, self.notifications = [], [], []
        self.clipboard, self.opened = None, []
        self.waited = 0
        self.setup = {}
        for question, answer in zip(workflow["WFWorkflowImportQuestions"], setup or ()):
            self.setup[question["ActionIndex"], question["ParameterKey"]] = answer
        self.flow = self._control_flow()

    # -- structure ----------------------------------------------------------

    def _control_flow(self):
        """Map each group to its action indexes, checking that groups nest properly."""
        groups, stack = {}, []
        for index, action in enumerate(self.actions):
            params = action["WFWorkflowActionParameters"]
            if "WFControlFlowMode" not in params:
                continue
            group, mode = params["GroupingIdentifier"], params["WFControlFlowMode"]
            kind = action["WFWorkflowActionIdentifier"]
            if mode == 0:
                if group in groups:
                    raise SimError("group %s starts twice" % group)
                stack.append((group, kind))
                groups[group] = [index]
            elif not stack or stack[-1] != (group, kind):
                raise SimError("action %d is not in the innermost group" % index)
            else:
                groups[group].append(index)
                if mode == 2:
                    stack.pop()
        if stack:
            raise SimError("unclosed groups: %s" % stack)
        return groups

    # -- values -------------------------------------------------------------

    def resolve(self, ref):
        kind = ref["Type"]
        if kind == "ActionOutput":
            if ref["OutputUUID"] not in self.outputs:
                raise SimError("output not available: %s" % ref["OutputName"])
            value = self.outputs[ref["OutputUUID"]]
        elif kind == "Variable":
            if ref["VariableName"] not in self.variables:
                raise SimError("variable not set: %s" % ref["VariableName"])
            value = self.variables[ref["VariableName"]]
        elif kind == "ExtensionInput":
            value = self.input
        else:
            raise SimError("unknown reference %r" % ref)
        for step in ref.get("Aggrandizements", ()):
            if step["Type"] != "WFPropertyVariableAggrandizement":
                raise SimError("unknown aggrandizement %r" % step)
            if value is not None:
                if step["PropertyName"] not in value.properties:
                    raise SimError("no property %s" % step["PropertyName"])
                value = value.properties[step["PropertyName"]]
        return value

    def to_text(self, value):
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, bool):
            return "Yes" if value else "No"
        if isinstance(value, float):
            return ("%r" % value).replace(".0", "").replace(".", self.separator) \
                if value.is_integer() else ("%r" % value).replace(".", self.separator)
        if isinstance(value, int):
            return str(value)
        if isinstance(value, dict):
            return json.dumps(value, ensure_ascii=False)
        if isinstance(value, list):
            return "\n".join(self.to_text(item) for item in value)
        raise SimError("cannot turn %r into text" % value)

    def param(self, value):
        """Evaluate a text or attachment parameter."""
        if not isinstance(value, dict):
            return value
        kind = value["WFSerializationType"]
        if kind == "WFTextTokenAttachment":
            return self.resolve(value["Value"])
        if kind == "WFNumberSubstitutableState":
            return value["Value"]
        if kind != "WFTextTokenString":
            raise SimError("unknown serialization %s" % kind)
        units = value["Value"]["string"].encode("utf-16-le")
        result, position, slots = b"", 0, 0
        ranges = value["Value"].get("attachmentsByRange", {})
        for key, ref in sorted(ranges.items(), key=lambda i: int(i[0][1:].split(",")[0])):
            start, length = map(int, re.fullmatch(r"\{(\d+), (\d+)\}", key).groups())
            if units[2 * start:2 * (start + length)].decode("utf-16-le", "replace") != SLOT:
                raise SimError("range %s is not a variable slot" % key)
            result += units[2 * position:2 * start]
            result += self.to_text(self.resolve(ref)).encode("utf-16-le")
            position, slots = start + length, slots + 1
        if value["Value"]["string"].count(SLOT) != slots:
            raise SimError("variable slot without a reference")
        return (result + units[2 * position:]).decode("utf-16-le")

    def number(self, value):
        value = self.param(value)
        if isinstance(value, str):
            if not re.fullmatch("[0-9]+", value):
                raise SimError("%r depends on the region to become a number" % value)
            return int(value)
        return value

    def fields(self, value):
        if value["WFSerializationType"] != "WFDictionaryFieldValue":
            raise SimError("not a dictionary parameter")
        result = {}
        for item in value["Value"]["WFDictionaryFieldValueItems"]:
            data = self.param(item["WFValue"])
            kind = item["WFItemType"]
            if kind == 3:
                if not re.fullmatch("[0-9]+", data):
                    raise SimError("%r is not a whole number" % data)
                data = int(data)
            elif kind != (4 if isinstance(data, bool) else 0):
                raise SimError("item type %r does not fit %r" % (kind, data))
            result[self.param(item["WFKey"])] = data
        return result

    def answer(self, kind, prompt, extra):
        self.prompts.append((kind, prompt, extra))
        if not self.answers:
            raise SimError("unexpected %s prompt: %s" % (kind, prompt))
        expected, answer = self.answers.pop(0)
        if expected != kind:
            raise SimError("expected a %s prompt, got %s: %s" % (expected, kind, prompt))
        if kind == "ask":
            return extra if answer is None else answer
        if answer not in extra:
            raise SimError("%r is not offered: %r" % (answer, extra))
        return answer

    # -- running ------------------------------------------------------------

    def run(self):
        index = 0
        try:
            while index < len(self.actions):
                index = self._step(index)
        except _Exit:
            pass
        if self.answers:
            raise SimError("unused answers: %r" % self.answers)
        return self

    def _step(self, index):
        action = self.actions[index]
        name = action["WFWorkflowActionIdentifier"]
        if not name.startswith(PREFIX) or name[len(PREFIX):] not in ALLOWED:
            raise SimError("unknown action %s" % name)
        name = name[len(PREFIX):]
        params = dict(action["WFWorkflowActionParameters"])
        uuid = params.pop("UUID", None)
        params.pop("CustomOutputName", None)
        if set(params) - ALLOWED[name]:
            raise SimError("unknown parameters of %s: %s" % (name, set(params) - ALLOWED[name]))
        for (question_index, key), value in self.setup.items():
            if question_index == index:
                params[key] = value
        if name in ("conditional", "choosefrommenu"):
            return self._branch(name, index, params)
        result = getattr(self, "_do_" + name.replace(".", "_"))(params)
        if uuid:
            self.outputs[uuid] = result
        return index + 1

    def _branch(self, name, index, params):
        marks = self.flow[params["GroupingIdentifier"]]
        if params["WFControlFlowMode"] == 2:
            return index + 1
        if params["WFControlFlowMode"] == 1:  # end of the branch that ran
            return marks[-1] + 1
        if name == "choosefrommenu":
            titles = [self.actions[i]["WFWorkflowActionParameters"]["WFMenuItemTitle"]
                      for i in marks[1:-1]]
            if titles != params["WFMenuItems"]:
                raise SimError("menu items and branches differ")
            choice = self.answer("menu", self.param(params["WFMenuPrompt"]), titles)
            return marks[1 + titles.index(choice)] + 1
        if params["WFInput"]["Type"] != "Variable":
            raise SimError("bad condition input")
        value = self.param(params["WFInput"]["Variable"])
        if params["WFCondition"] == 100:
            if not isinstance(value, Matches):
                raise SimError("\"has any value\" is only certain for match results")
            passed = bool(value)
        elif params["WFCondition"] == 4:
            passed = self.to_text(value) == params["WFConditionalActionString"]
        else:
            raise SimError("unknown condition %r" % params["WFCondition"])
        if passed:
            return index + 1
        return marks[1] + 1

    def _do_comment(self, params):
        pass

    def _do_gettext(self, params):
        return self.param(params["WFTextActionText"])

    def _do_setvariable(self, params):
        self.variables[params["WFVariableName"]] = self.param(params["WFInput"])

    def _do_appendvariable(self, params):
        value = self.param(params["WFInput"])
        items = self.variables.setdefault(params["WFVariableName"], [])
        items.extend(value if isinstance(value, list) else [] if value is None else [value])

    def _nonempty(self, value):
        value = self.param(value)
        if not value:
            raise SimError("text action with empty input")
        return value

    def _do_text_replace(self, params):
        if params["WFReplaceTextRegularExpression"] is not True:
            raise SimError("only regular expressions are modelled")
        template = re.sub(r"\$(\d)", r"\\g<\1>", params["WFReplaceTextReplace"])
        return re.sub(params["WFReplaceTextFind"], template, self._nonempty(params["WFInput"]))

    def _do_text_match(self, params):
        text = self._nonempty(params["text"])
        return Matches(m.group() for m in re.finditer(params["WFMatchTextPattern"], text))

    def _do_detect_dictionary(self, params):
        value = self.param(params["WFInput"])
        if isinstance(value, dict):
            return value
        try:
            value = json.loads(value)
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def _do_getvalueforkey(self, params):
        source = self.param(params["WFInput"])
        if source is None:
            return None
        if not isinstance(source, dict):
            raise SimError("not a dictionary: %r" % source)
        if params["WFGetDictionaryValueType"] == "All Keys":
            return list(source)
        return key_path(source, self.param(params["WFDictionaryKey"]))

    def _do_delay(self, params):
        self.waited += params["WFDelayTime"]

    def _do_math(self, params):
        left, right = self.number(params["WFInput"]), self.number(params["WFMathOperand"])
        return {"÷": lambda: left / right, "-": lambda: left - right}[params["WFMathOperation"]]()

    def _do_ask(self, params):
        if params["WFInputType"] != "Text":
            raise SimError("only text prompts are modelled")
        return self.answer("ask", self.param(params["WFAskActionPrompt"]),
                           self.param(params["WFAskActionDefaultAnswer"]))

    def _do_choosefromlist(self, params):
        return self.answer("list", self.param(params["WFChooseFromListActionPrompt"]),
                           list(self.param(params["WFInput"])))

    def _do_downloadurl(self, params):
        url = self.param(params["WFURL"])
        if not url.startswith(REAL_API + "/"):
            raise SimError("unexpected URL %s" % url)
        if params["WFHTTPBodyType"] != "JSON":
            raise SimError("only JSON bodies are modelled")
        request = urllib.request.Request(
            self.api_url + url[len(REAL_API):], method=params["WFHTTPMethod"],
            data=json.dumps(self.fields(params["WFJSONValues"])).encode(),
            headers=dict(self.fields(params["WFHTTPHeaders"]),
                         **{"Content-Type": "application/json"}))
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                body = response.read().decode()
        except urllib.error.HTTPError as error:  # Shortcuts returns the body of a 4xx too
            with error:
                body = error.read().decode()
        try:
            return json.loads(body)
        except ValueError:
            return body

    def _do_alert(self, params):
        self.alerts.append((self.param(params["WFAlertActionTitle"]),
                            self.param(params["WFAlertActionMessage"])))

    def _do_notification(self, params):
        self.notifications.append(self.param(params["WFNotificationActionBody"]))

    def _do_setclipboard(self, params):
        self.clipboard = self.param(params["WFInput"])

    def _do_openapp(self, params):
        if params["WFSelectedApp"]["BundleIdentifier"] != params["WFAppIdentifier"]:
            raise SimError("the two app identifiers differ")
        self.opened.append(params["WFAppIdentifier"])

    def _do_exit(self, params):
        raise _Exit
