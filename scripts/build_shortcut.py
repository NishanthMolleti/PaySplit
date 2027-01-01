#!/usr/bin/env python3
"""Build the PaySplit shortcuts: the free one and the one for Splitwise Pro.

    python3 scripts/build_shortcut.py                       # dist/*.shortcut (signed, macOS only)
    python3 scripts/build_shortcut.py --only free           # just one of them: free or pro
    python3 scripts/build_shortcut.py --only free --unsigned out.plist  # unsigned, any OS

"Split Payment Free" copies the amount and opens Splitwise. It needs no key.
"Split Payment" logs the expense through the API, which needs Splitwise Pro. The file
holds no key, ID or name: Shortcuts asks for them when it is imported.

Money is handled as digits in text, never as a decimal number, because Shortcuts
writes decimal numbers with the separator of the phone's region ("23,41").
"""
import argparse
import plistlib
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

NAME = "Split Payment"
FREE_NAME = "Split Payment Free"
API_URL = "https://secure.splitwise.com/api/v3.0/create_expense"
DIST = Path(__file__).resolve().parent.parent / "dist"
SPLITWISE_APP = {"BundleIdentifier": "com.Splitwise.SplitwiseMobile", "Name": "Splitwise"}

SKIP = "Skip"
OPEN = "Split in Splitwise"
EQUAL = "Split equally"
FULL = "They owe full amount"
KEY_PLACEHOLDER = "PASTE_YOUR_SPLITWISE_API_KEY"
ID_PLACEHOLDER = "YOUR_ID"
TARGETS_PLACEHOLDER = ('{"🏠 Example group":{"type":"group","id":0},'
                       '"👤 Example friend":{"type":"friend","id":0}}')

ACTION = "is.workflow.actions."
SLOT = "\ufffc"  # stands for a variable inside a text parameter
ANY_VALUE = 100  # WFCondition "has any value"
IS = 4           # WFCondition "is"

# What the shortcut accepts as input. Without the Wallet class the transaction is dropped.
INPUT_CLASSES = [
    "WFWalletTransactionContentItem", "WFStringContentItem", "WFNumberContentItem",
    "WFDictionaryContentItem", "WFRichTextContentItem", "WFURLContentItem",
]


# -- encoding -----------------------------------------------------------------

def attachment(ref):
    return {"Value": ref, "WFSerializationType": "WFTextTokenAttachment"}


def text(*parts):
    """A text parameter made of strings and variable references."""
    string, attachments, position = "", {}, 0
    for part in parts:
        if isinstance(part, dict):
            attachments["{%d, 1}" % position] = part
            part = SLOT
        string += part
        position += len(part.encode("utf-16-le")) // 2  # ranges count UTF-16 units
    value = {"string": string}
    if attachments:
        value["attachmentsByRange"] = attachments
    return {"Value": value, "WFSerializationType": "WFTextTokenString"}


def as_text(value):
    return text(*(value if isinstance(value, tuple) else (value,)))


def field(key, value, kind="text"):
    if kind == "bool":
        encoded = {"Value": value, "WFSerializationType": "WFNumberSubstitutableState"}
    else:
        encoded = as_text(value)
    return {"WFKey": text(key), "WFItemType": {"text": 0, "number": 3, "bool": 4}[kind],
            "WFValue": encoded}


def dictionary(*fields):
    return {"Value": {"WFDictionaryFieldValueItems": list(fields)},
            "WFSerializationType": "WFDictionaryFieldValue"}


def variable(name):
    return {"Type": "Variable", "VariableName": name}


def transaction(prop):
    return {"Type": "ExtensionInput", "Aggrandizements": [
        {"Type": "WFPropertyVariableAggrandizement", "PropertyName": prop}]}


# -- builder ------------------------------------------------------------------

class Builder:
    def __init__(self):
        self.actions = []
        self.questions = []
        self._ids = 0

    def _uuid(self):  # stable, so rebuilding gives the same file
        self._ids += 1
        return str(uuid.uuid5(uuid.NAMESPACE_URL, "paysplit/%d" % self._ids)).upper()

    def add(self, action, output=None, **params):
        """Append an action. With an output name, return a reference to its result."""
        ref = None
        if output:
            params.update(UUID=self._uuid(), CustomOutputName=output)
            ref = {"Type": "ActionOutput", "OutputUUID": params["UUID"], "OutputName": output}
        self.actions.append({"WFWorkflowActionIdentifier": ACTION + action,
                             "WFWorkflowActionParameters": params})
        return ref

    def comment(self, words):
        self.add("comment", WFCommentActionText=words)

    def text(self, output, *parts):
        return self.add("gettext", output, WFTextActionText=text(*parts))

    def ask_on_import(self, output, question, default):
        self.questions.append({"ActionIndex": len(self.actions), "Category": "Parameter",
                               "ParameterKey": "WFTextActionText", "Text": question,
                               "DefaultValue": default})
        return self.add("gettext", output, WFTextActionText=default)

    def set(self, name, value):
        self.add("setvariable", WFVariableName=name, WFInput=attachment(value))
        return variable(name)

    def replace(self, output, pattern, replacement, *parts):
        return self.add("text.replace", output, WFInput=text(*parts), WFReplaceTextFind=pattern,
                        WFReplaceTextReplace=replacement, WFReplaceTextRegularExpression=True,
                        WFReplaceTextCaseSensitive=True)

    def match(self, output, pattern, *parts):
        """Parts must never add up to empty text: start them with a literal character."""
        return self.add("text.match", output, WFMatchTextPattern=pattern, text=text(*parts),
                        WFMatchTextCaseSensitive=True)

    def lookup(self, output, source, *key):
        return self.add("getvalueforkey", output, WFInput=attachment(source),
                        WFGetDictionaryValueType="Value", WFDictionaryKey=text(*key))

    def ask(self, output, prompt, default):
        return self.add("ask", output, WFAskActionPrompt=prompt, WFInputType="Text",
                        WFAskActionDefaultAnswer=as_text(default))

    def alert(self, title, *message):
        self.add("alert", WFAlertActionTitle=title, WFAlertActionMessage=text(*message),
                 WFAlertActionCancelButtonShown=False)

    def stop(self):
        self.add("exit")

    def _flow(self, action, group, mode, **params):
        self.add(action, GroupingIdentifier=group, WFControlFlowMode=mode, **params)

    def when(self, ref, then, otherwise=None, equals=None):
        """If ref has any value, or is exactly `equals`."""
        group = self._uuid()
        test = {"WFCondition": ANY_VALUE}
        if equals is not None:
            test = {"WFCondition": IS, "WFConditionalActionString": equals}
        self._flow("conditional", group, 0,
                   WFInput={"Type": "Variable", "Variable": attachment(ref)}, **test)
        then()
        if otherwise:
            self._flow("conditional", group, 1)
            otherwise()
        self._flow("conditional", group, 2)

    def menu(self, prompt, choices):
        group = self._uuid()
        self._flow("choosefrommenu", group, 0, WFMenuPrompt=prompt, WFMenuItems=list(choices))
        for title, body in choices.items():
            self._flow("choosefrommenu", group, 1, WFMenuItemTitle=title)
            body()
        self._flow("choosefrommenu", group, 2)


# -- the shortcuts ------------------------------------------------------------

def workflow(name, b):
    return {
        "WFWorkflowName": name,
        "WFWorkflowActions": b.actions,
        "WFWorkflowImportQuestions": b.questions,
        "WFWorkflowInputContentItemClasses": INPUT_CLASSES,
        "WFWorkflowOutputContentItemClasses": [],
        "WFWorkflowHasShortcutInputVariables": True,
        "WFWorkflowHasOutputFallback": False,
        "WFWorkflowTypes": [],
        "WFQuickActionSurfaces": [],
        "WFWorkflowIcon": {"WFWorkflowIconStartColor": 463140863,
                           "WFWorkflowIconGlyphNumber": 61592},
        "WFWorkflowClientVersion": "4018.0.4",
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
    }


def clean_amount(b, raw):
    """"$1,234.56" -> "01234.56". A comma or point stays only as the decimal separator."""
    kept = b.replace("Amount Characters", "[^0-9.,\\-−]", "", "0", raw)
    no_commas = b.replace("Amount Without Commas", ",(?=[0-9]{3}(?:[.,]|$))", "", kept)
    return b.replace("Amount Without Points", "\\.(?=[0-9]{3}[.,])", "", no_commas)


def cents_to_money(b, output, cents):
    """1170 -> "11.70"."""
    digits = b.replace("Digits", "[^0-9]", "", "00", cents)
    return b.replace(output, "^0*([0-9]+)([0-9]{2})$", "$1.$2", digits)


def read_transaction(b):
    """Wait, then return the merchant and the raw amount. Without a transaction, ask."""
    b.comment("Let the Wallet \"Done\" screen clear, then read the transaction. "
              "Without one (a manual run) ask instead.")
    b.add("delay", WFDelayTime=10)

    def from_input_or_ask(name, prompt):
        value = b.text("Transaction " + name, transaction(name))
        found = b.match("%s Found" % name, "^:\\s*\\S", ":", value)
        b.when(found, lambda: b.set(name, value),
               lambda: b.set(name, b.ask("Typed " + name, prompt, "")))
        return variable(name)

    return from_input_or_ask("Merchant", "Merchant?"), from_input_or_ask("Amount", "Amount in USD?")


def shown_amount(b, raw_amount):
    return b.replace("Shown Amount", "^0+(?=[0-9\\-−])", "", clean_amount(b, raw_amount))


def checked_cost(b, typed):
    """Set and return Cost as "23.40", or alert and stop if the amount makes no sense."""
    valid = b.match("Valid Amount", "^(?=.*[1-9])[0-9]+(?:[.,][0-9]{0,2})?$", typed)

    def bad_amount():
        b.alert("Not logged", "The amount must be more than 0, with at most 2 decimals.")
        b.stop()

    def set_cost():
        pointed = b.replace("Amount With Point", "^([0-9]+)$", "$1.", typed)
        b.set("Cost", b.replace("Cost Text", "^0*([0-9]+)[.,]([0-9]{2})[0-9]*$", "$1.$2",
                                pointed, "00"))

    b.when(valid, set_cost, bad_amount)
    return variable("Cost")


def build_free():
    """No API: copy the amount and open the Splitwise app."""
    b = Builder()
    b.comment("PaySplit Free: copies an Apple Pay amount and opens Splitwise, where you add the "
              "expense yourself. It uses no API key and sends nothing.")
    merchant, raw_amount = read_transaction(b)
    amount = shown_amount(b, raw_amount)

    def hand_over():
        cost = checked_cost(b, clean_amount(b, amount))
        b.add("setclipboard", WFInput=attachment(cost))
        b.add("notification", WFNotificationActionTitle="PaySplit",
              WFNotificationActionBody=text("Copied $", cost, " – ", merchant,
                                            ". Paste it as the amount in Splitwise."))
        b.add("openapp", WFAppIdentifier=SPLITWISE_APP["BundleIdentifier"],
              WFSelectedApp=SPLITWISE_APP)

    b.menu(text("Split ", merchant, " – $", amount, "?"), {OPEN: hand_over, SKIP: b.stop})
    return workflow(FREE_NAME, b)


def build():
    b = Builder()

    b.comment("PaySplit: logs an Apple Pay purchase to Splitwise.\n"
              "The next three Text actions hold your API key, your ID and your targets. "
              "Remove the key before you share this shortcut.")
    raw_key = b.ask_on_import("API Key Text", "Your Splitwise API key", KEY_PLACEHOLDER)
    raw_id = b.ask_on_import("Your ID Text", "YOUR_ID, as printed by get-ids.sh", ID_PLACEHOLDER)
    raw_targets = b.ask_on_import(
        "Targets Text", "Targets, the one line of JSON printed by get-ids.sh", TARGETS_PLACEHOLDER)
    key = b.replace("API Key", "\\s", "", " ", raw_key)
    my_id = b.replace("Your ID", "[^0-9]", "", " ", raw_id)

    b.comment("Get Dictionary Value reads a dot in a key as a path, so \"St. Louis\" would not be "
              "found. Dots in target names become the lookalike \"․\" (U+2024).")
    safe_targets = b.replace("Safe Targets", "\\.(?=(?:[^\"\\\\]|\\\\.)*\"\\s*:\\s*\\{)", "․",
                             " ", raw_targets)
    targets = b.add("detect.dictionary", "Targets", WFInput=attachment(safe_targets))

    merchant, raw_amount = read_transaction(b)
    amount = shown_amount(b, raw_amount)

    names = b.add("getvalueforkey", "Target Names", WFInput=attachment(targets),
                  WFGetDictionaryValueType="All Keys")
    b.add("appendvariable", WFVariableName="Choices", WFInput=attachment(names))
    b.add("appendvariable", WFVariableName="Choices", WFInput=attachment(b.text("Skip", SKIP)))
    chosen = b.add("choosefromlist", "Chosen Target", WFInput=attachment(variable("Choices")),
                   WFChooseFromListActionPrompt=text("Split ", merchant, " – $", amount, "?"))
    b.when(chosen, b.stop, equals=SKIP)

    b.comment("Never guess: without a known type and an ID, stop.")
    kind = b.text("Target Type", b.lookup("Type Value", targets, chosen, ".type"))
    raw_target_id = b.lookup("ID Value", targets, chosen, ".id")
    usable = b.match("Usable Target", "^(?:group|friend):.*[1-9]", kind, ":", raw_target_id)

    def bad_target():
        b.alert("Not logged", "“", chosen, "” has no usable type or ID. Run get-ids.sh again and "
                "paste its Targets line into the Targets Text action of this shortcut.")
        b.stop()

    b.when(usable, lambda: b.set("Target ID", b.replace(
        "Target ID Digits", "[^0-9]", "", " ", raw_target_id)), bad_target)
    target_id = variable("Target ID")

    desc = b.ask("Description", "Description", merchant)
    typed = clean_amount(b, b.ask("Typed Cost", "Amount in USD", amount))
    cost = checked_cost(b, typed)

    def post(*fields):
        response = b.add(
            "downloadurl", "Splitwise Response", WFURL=API_URL, WFHTTPMethod="POST",
            ShowHeaders=True, WFHTTPHeaders=dictionary(field("Authorization", ("Bearer ", key))),
            WFHTTPBodyType="JSON", WFJSONValues=dictionary(
                field("cost", cost), field("description", desc),
                field("currency_code", "USD"), *fields))
        b.set("Response", response)

    def group_expense():
        post(field("group_id", target_id, "number"), field("split_equally", True, "bool"))

    def equal_shares():
        cents = b.replace("Cents", "[^0-9]", "", cost)
        half = b.add("math", "Half", WFInput=attachment(cents), WFMathOperation="÷",
                     WFMathOperand="2")
        theirs = b.replace("Their Cents", "[.,][0-9]$", "", "0", half)  # you pay the odd cent
        mine = b.add("math", "My Cents", WFInput=attachment(cents), WFMathOperation="-",
                     WFMathOperand=attachment(theirs))
        b.set("TheirShare", cents_to_money(b, "Their Share Text", theirs))
        b.set("MyShare", cents_to_money(b, "My Share Text", mine))

    def full_shares():
        b.set("TheirShare", cost)
        b.set("MyShare", b.text("Zero", "0"))

    def bad_id():
        b.alert("Not logged", "Your ID is missing. Run get-ids.sh and paste YOUR_ID into the "
                "Your ID Text action of this shortcut.")
        b.stop()

    def friend_expense():
        b.when(b.match("Your ID Found", "[1-9]", ":", my_id), lambda: None, bad_id)
        b.menu("Split how?", {EQUAL: equal_shares, FULL: full_shares})
        post(field("group_id", "0", "number"),
             field("users__0__user_id", my_id, "number"),
             field("users__0__paid_share", cost),
             field("users__0__owed_share", variable("MyShare")),
             field("users__1__user_id", target_id, "number"),
             field("users__1__paid_share", "0"),
             field("users__1__owed_share", variable("TheirShare")))

    b.comment("Groups and friends need different request bodies. A group is always split equally.")
    b.when(kind, group_expense, friend_expense, equals="group")

    b.comment("Only an expense ID in the reply means it was logged.")
    response = variable("Response")
    b.set("Problem", b.text("Unknown Problem", "Splitwise did not confirm the expense. "
                            "Check the Splitwise app before you try again."))

    def report(source):
        """Set Problem from this part of the reply, if it says anything."""
        def show(otherwise=None):
            value = b.lookup(source.capitalize() + " Value", variable("Reply"), source)
            message = b.replace("Message", "[{}\\[\\]\"]", "", "Splitwise said: ", value)
            said = b.match("Message Found", "^Splitwise said:\\s*\\S", message)
            b.when(said, lambda: b.set("Problem", message), otherwise)
        return show

    def read_reply():
        b.set("Reply", b.add("detect.dictionary", "Reply Dictionary",
                             WFInput=attachment(response)))
        expense = b.lookup("Expense ID", variable("Reply"), "expenses.1.id")  # lists start at 1

        def logged():
            b.add("notification", WFNotificationActionTitle="PaySplit",
                  WFNotificationActionBody=text("✅ Logged $", cost, " – ", desc))
            b.stop()

        b.when(b.match("Expense Found", "[1-9]", ":", expense), logged)
        report("errors")(report("error"))

    b.when(b.match("JSON Reply", "^:\\s*\\{", ":", response), read_reply)
    b.alert("Not logged", variable("Problem"))

    return workflow(NAME, b)


BUILDS = {"free": (FREE_NAME, build_free), "pro": (NAME, build)}


def sign(plist, output):
    """Sign with Apple's own tool. Raises CalledProcessError if it refuses."""
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        unsigned = Path(folder) / output.name
        unsigned.write_bytes(plistlib.dumps(plist, fmt=plistlib.FMT_BINARY))
        signed = Path(folder) / "signed.shortcut"
        subprocess.run(["/usr/bin/shortcuts", "sign", "--mode", "anyone",
                        "--input", str(unsigned), "--output", str(signed)],
                       check=True, capture_output=True, text=True, timeout=120)
        output.write_bytes(signed.read_bytes())


def main():
    parser = argparse.ArgumentParser(description="Build the PaySplit shortcuts.")
    parser.add_argument("--only", choices=list(BUILDS), help="build just this one")
    parser.add_argument("--unsigned", type=Path, metavar="FILE",
                        help="write only the unsigned workflow (XML plist) to FILE; needs --only")
    args = parser.parse_args()
    if args.unsigned:
        if not args.only:
            parser.error("--unsigned needs --only free or --only pro")
        args.unsigned.write_bytes(plistlib.dumps(BUILDS[args.only][1]()))
        print("Wrote unsigned", args.unsigned)
        return
    for name, make in [BUILDS[args.only]] if args.only else BUILDS.values():
        output = DIST / (name + ".shortcut")
        try:
            sign(make(), output)
        except (OSError, subprocess.SubprocessError) as error:
            sys.exit("Signing failed: %s\n%s" % (error, getattr(error, "stderr", None) or ""))
        print("Wrote", output)


if __name__ == "__main__":
    main()
