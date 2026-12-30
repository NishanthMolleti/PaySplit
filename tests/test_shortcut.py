import json
import plistlib
import re
import sys
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]

import build_shortcut  # noqa: E402
from mock_splitwise import DEFAULT_FRIENDS, DEFAULT_GROUPS, MockSplitwise  # noqa: E402
from shortcut_sim import SimError, Simulator, Transaction  # noqa: E402

ME, ALEX, FLAT = 1000001, 2000002, 12345
GROUP, FRIEND = "🏠 Flat", "👤 Zoë 👩‍👩‍👧 Núñez"
TARGETS = {GROUP: {"type": "group", "id": FLAT}, FRIEND: {"type": "friend", "id": ALEX}}
EQUAL, FULL = build_shortcut.EQUAL, build_shortcut.FULL
KEEP = [("ask", None), ("ask", None)]  # accept description and amount


def example(name):
    return json.loads((ROOT / "examples" / name).read_text())


class ShortcutTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Through the plist format, as Shortcuts would read it.
        cls.workflow = plistlib.loads(plistlib.dumps(build_shortcut.build()))

    def setUp(self):
        self.api = MockSplitwise().start()
        self.addCleanup(self.api.stop)

    def run_shortcut(self, answers, paid=("Chipotle", "$23.41"), targets=TARGETS, key=None,
                     my_id=str(ME), **options):
        if not isinstance(targets, str):
            targets = json.dumps(targets, ensure_ascii=False)
        return Simulator(self.workflow, self.api.url, answers, paid and Transaction(*paid),
                         [key or self.api.valid_key, my_id, targets], **options).run()

    def assertLogged(self, sim, message):
        self.assertEqual((sim.notifications, sim.alerts), ([message], []))
        self.assertEqual(len(self.api.expenses), 1)

    def assertNotLogged(self, sim, pattern, sent=1):
        self.assertEqual(sim.notifications, [])
        self.assertEqual(len(sim.alerts), 1)
        self.assertEqual(sim.alerts[0][0], "Not logged")
        self.assertRegex(sim.alerts[0][1], pattern)
        self.assertEqual((len(self.api.requests), self.api.expenses), (sent, []))

    # -- branches -----------------------------------------------------------

    def test_group(self):
        sim = self.run_shortcut([("list", GROUP)] + KEEP, paid=("Chipotle", "$23.40"))
        self.assertLogged(sim, "✅ Logged $23.40 – Chipotle")
        self.assertEqual(self.api.requests, [example("group-equal.json")])
        self.assertEqual(sim.waited, 10)
        self.assertEqual(sim.prompts, [
            ("list", "Split Chipotle – $23.40?", [GROUP, FRIEND, "Skip"]),
            ("ask", "Description", "Chipotle"), ("ask", "Amount in USD", "23.40")])

    def test_friend_equal(self):
        sim = self.run_shortcut([("list", FRIEND)] + KEEP + [("menu", EQUAL)])
        self.assertLogged(sim, "✅ Logged $23.41 – Chipotle")
        self.assertEqual(self.api.requests, [example("friend-equal.json")])
        self.assertEqual(sim.prompts[-1], ("menu", "Split how?", [EQUAL, FULL]))

    def test_friend_owes_full(self):
        sim = self.run_shortcut([("list", FRIEND)] + KEEP + [("menu", FULL)],
                                paid=("Chipotle", "$23.40"))
        self.assertLogged(sim, "✅ Logged $23.40 – Chipotle")
        self.assertEqual(self.api.requests, [example("friend-owes-full.json")])

    def test_group_never_shows_split_menu(self):
        with self.assertRaisesRegex(SimError, "unused answers"):
            self.run_shortcut([("list", GROUP)] + KEEP + [("menu", FULL)])

    def test_skip(self):
        sim = self.run_shortcut([("list", "Skip")])
        self.assertEqual((sim.notifications, sim.alerts, self.api.requests), ([], [], []))

    def test_edited_description_and_amount(self):
        words = 'Crème "brûlée" 🍮 \\ 50%'
        sim = self.run_shortcut([("list", GROUP), ("ask", words), ("ask", "30")])
        self.assertLogged(sim, "✅ Logged $30.00 – " + words)
        self.assertEqual(self.api.requests[0]["description"], words)

    def test_manual_run_asks_for_merchant_and_amount(self):
        sim = self.run_shortcut([("ask", "Café 🍕"), ("ask", "12.5"), ("list", GROUP)] + KEEP,
                                paid=None)
        self.assertLogged(sim, "✅ Logged $12.50 – Café 🍕")
        self.assertEqual([p[2] for p in sim.prompts[:2]], ["", ""])
        self.assertEqual(sim.prompts[2][1], "Split Café 🍕 – $12.5?")

    # -- targets ------------------------------------------------------------

    def test_dotted_names(self):
        targets = {"🏠 St. Louis v2.0": {"type": "group", "id": FLAT},
                   '👤 J.R. "Bob" Jr.': {"type": "friend", "id": ALEX}}
        for separators in ((",", ":"), (", ", " : ")):
            line = json.dumps(targets, ensure_ascii=False, separators=separators)
            for index, extra in ((0, []), (1, [("menu", EQUAL)])):
                with self.subTest(line=line, index=index):
                    shown = list(targets)[index].replace(".", "․")
                    self.api.requests.clear()
                    self.api.expenses.clear()
                    sim = self.run_shortcut([("list", shown)] + KEEP + extra, targets=line)
                    self.assertLogged(sim, "✅ Logged $23.41 – Chipotle")
                    body = self.api.requests[0]
                    self.assertEqual((body["group_id"], body.get("users__1__user_id")),
                                     [(FLAT, None), (0, ALEX)][index])

    def test_target_without_type_or_id_stops(self):
        for target in ({}, {"type": "group"}, {"type": "friend"}, {"id": 5}, {"type": "team", "id": 5},
                       {"type": "friend", "id": 0}, {"type": "group", "id": None}, "group", None):
            with self.subTest(target=target):
                sim = self.run_shortcut([("list", "X")], targets={"X": target})
                self.assertNotLogged(sim, "“X” has no usable type or ID", sent=0)

    def test_untouched_placeholders_stop(self):
        sim = self.run_shortcut([("list", "👤 Example friend")],
                                targets=build_shortcut.TARGETS_PLACEHOLDER)
        self.assertNotLogged(sim, "get-ids.sh", sent=0)

    def test_missing_own_id_stops_friend_expense(self):
        sim = self.run_shortcut([("list", FRIEND)] + KEEP, my_id="YOUR_ID")
        self.assertNotLogged(sim, "Your ID is missing", sent=0)

    def test_pasted_whitespace_is_ignored(self):
        sim = self.run_shortcut([("list", FRIEND)] + KEEP + [("menu", FULL)],
                                key=" %s\n" % self.api.valid_key, my_id=" %d\n" % ME)
        self.assertLogged(sim, "✅ Logged $23.41 – Chipotle")

    # -- money --------------------------------------------------------------

    def test_shares_add_up_in_any_region(self):
        cases = {"23.41": ("11.71", "11.70"), "0.01": ("0.01", "0.00"), "10.05": ("5.03", "5.02"),
                 "1,234.56": ("617.28", "617.28"), "1234567.89": ("617283.95", "617283.94"),
                 "0.10": ("0.05", "0.05"), "2": ("1.00", "1.00"), "2.00": ("1.00", "1.00"),
                 "19.99": ("10.00", "9.99"), "100": ("50.00", "50.00")}
        for separator in ".,":
            for amount, (mine, theirs) in cases.items():
                with self.subTest(amount=amount, separator=separator):
                    self.api.requests.clear()
                    self.run_shortcut([("list", FRIEND)] + KEEP + [("menu", EQUAL)],
                                      paid=("Shop", "$" + amount), decimal_separator=separator)
                    body = self.api.requests[0]
                    cost = "%.2f" % Decimal(amount.replace(",", ""))
                    self.assertEqual(
                        (body["cost"], body["users__0__paid_share"], body["users__0__owed_share"],
                         body["users__1__owed_share"]), (cost, cost, mine, theirs))
                    self.assertEqual(Decimal(mine) + Decimal(theirs), Decimal(cost))

    def test_every_cent_up_to_3_dollars(self):
        for cents in range(1, 301):
            self.api.requests.clear()
            self.run_shortcut([("list", FRIEND)] + KEEP + [("menu", EQUAL)],
                              paid=("Shop", "$%d.%02d" % divmod(cents, 100)))
            body = self.api.requests[0]
            self.assertEqual(Decimal(body["users__0__owed_share"])
                             + Decimal(body["users__1__owed_share"]), Decimal(cents) / 100)
        self.assertEqual(len(self.api.expenses), 300)

    def test_amount_formats(self):
        for typed, cost in {"23,41": "23.41", "1.234,56": "1234.56", "23,41 $": "23.41",
                            "US$ 7.5": "7.50", ".5": "0.50", "5.": "5.00", "1,234": "1234.00",
                            "1,234,567.8": "1234567.80", "007": "7.00"}.items():
            with self.subTest(typed=typed):
                self.api.requests.clear()
                self.run_shortcut([("list", GROUP), ("ask", None), ("ask", typed)])
                self.assertEqual(self.api.requests[0]["cost"], cost)

    def test_bad_amounts_are_rejected(self):
        for typed in ("0", "0.00", "-5", "−5", "-$5.00", "", "abc", "1.234", "1.2.3", "5-3"):
            with self.subTest(typed=typed):
                sim = self.run_shortcut([("list", FRIEND), ("ask", None), ("ask", typed)])
                self.assertNotLogged(sim, "more than 0", sent=0)

    # -- replies ------------------------------------------------------------

    def test_bad_key(self):
        sim = self.run_shortcut([("list", GROUP)] + KEEP, key="wrong")
        self.assertNotLogged(sim, "^Splitwise said: Invalid API Request: you are not logged in$")

    def test_validation_error(self):
        sim = self.run_shortcut([("list", "X")] + KEEP,
                                targets={"X": {"type": "group", "id": 999}})
        self.assertNotLogged(sim, "^Splitwise said: group_id: ?group_id is not one of your groups$")

    def test_replies_that_do_not_confirm(self):
        generic = "^Splitwise did not confirm"
        replies = ["", "garbage", "<html>Bad gateway</html>", "{\"expenses\": [", "[]", {},
                   {"errors": {}}, {"expenses": []}, {"expenses": [], "errors": {}},
                   {"expenses": None}, {"expenses": [{}]}, {"expenses": [{"id": ""}]},
                   {"expenses": [{"id": None}], "errors": []}]
        for reply in replies:
            for status in (200, 502):
                with self.subTest(reply=reply, status=status):
                    self.api.requests.clear()
                    self.api.force_next(status, reply)
                    self.assertNotLogged(self.run_shortcut([("list", GROUP)] + KEEP), generic)

    def test_errors_win_over_error(self):
        self.api.force_next(200, {"errors": {"base": ["first"]}, "error": "second"})
        self.assertNotLogged(self.run_shortcut([("list", GROUP)] + KEEP), "base: ?first$")

    # -- the file -----------------------------------------------------------

    def test_import_questions(self):
        questions = self.workflow["WFWorkflowImportQuestions"]
        self.assertEqual(len(questions), 3)
        for question in questions:
            action = self.workflow["WFWorkflowActions"][question["ActionIndex"]]
            self.assertEqual(action["WFWorkflowActionIdentifier"], "is.workflow.actions.gettext")
            self.assertEqual(action["WFWorkflowActionParameters"][question["ParameterKey"]],
                             question["DefaultValue"])

    def test_references_point_to_earlier_actions(self):
        seen, uuids = set(), []

        def walk(value):
            if isinstance(value, dict):
                if value.get("Type") == "ActionOutput":
                    self.assertIn(value["OutputUUID"], seen)
                for child in value.values():
                    walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)

        for action in self.workflow["WFWorkflowActions"]:
            params = action["WFWorkflowActionParameters"]
            walk(params)
            if "UUID" in params:
                uuids.append(params["UUID"])
                seen.add(params["UUID"])
        self.assertEqual(len(uuids), len(set(uuids)))

    def test_control_flow_is_balanced(self):
        groups = Simulator(self.workflow, "").flow  # raises when badly nested
        for marks in groups.values():
            modes = [self.workflow["WFWorkflowActions"][i]["WFWorkflowActionParameters"]
                     ["WFControlFlowMode"] for i in marks]
            self.assertEqual(modes, [0] + [1] * (len(marks) - 2) + [2])

    def test_no_secrets(self):
        xml = plistlib.dumps(self.workflow).decode()
        people = [str(p["id"]) for p in DEFAULT_FRIENDS + DEFAULT_GROUPS if p["id"]]
        for secret in people + [str(ME), self.api.valid_key]:
            self.assertNotIn(secret, xml)
        bare = re.sub(r"[0-9A-F]{8}(-[0-9A-F]{4}){3}-[0-9A-F]{12}", "", xml)
        self.assertEqual(re.findall(r"(?=[A-Za-z]*[0-9])[A-Za-z0-9]{32,}", bare), [])
        self.assertNotRegex(xml, r"[\w.]+@[\w.]+\.\w+|/Users/")
        self.assertIn(build_shortcut.KEY_PLACEHOLDER, xml)

    def test_build_is_reproducible(self):
        self.assertEqual(build_shortcut.build(), build_shortcut.build())


if __name__ == "__main__":
    unittest.main()
