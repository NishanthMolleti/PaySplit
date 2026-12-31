import plistlib
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]

import build_shortcut  # noqa: E402
from shortcut_sim import Simulator, Transaction  # noqa: E402

OPEN, SKIP = build_shortcut.OPEN, build_shortcut.SKIP
SPLITWISE = "com.Splitwise.SplitwiseMobile"


class FreeShortcutTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = plistlib.loads(plistlib.dumps(build_shortcut.build_free()))

    def run_shortcut(self, answers, paid=("Chipotle", "$23.40")):
        return Simulator(self.workflow, None, answers, paid and Transaction(*paid)).run()

    def assertNothingDone(self, sim):
        self.assertEqual((sim.clipboard, sim.opened, sim.notifications), (None, [], []))

    def test_copies_the_amount_and_opens_splitwise(self):
        sim = self.run_shortcut([("menu", OPEN)])
        self.assertEqual(sim.waited, 10)
        self.assertEqual(sim.prompts, [("menu", "Split Chipotle – $23.40?", [OPEN, SKIP])])
        self.assertEqual((sim.clipboard, sim.opened, sim.alerts), ("23.40", [SPLITWISE], []))
        self.assertEqual(sim.notifications, [
            "Copied $23.40 – Chipotle. Paste it as the amount in Splitwise."])

    def test_skip_does_nothing(self):
        sim = self.run_shortcut([("menu", SKIP)])
        self.assertNothingDone(sim)
        self.assertEqual(sim.alerts, [])

    def test_manual_run_asks_for_merchant_and_amount(self):
        sim = self.run_shortcut([("ask", "Café 🍕"), ("ask", "12.5"), ("menu", OPEN)], paid=None)
        self.assertEqual((sim.clipboard, sim.opened), ("12.50", [SPLITWISE]))
        self.assertIn("Café 🍕", sim.notifications[0])

    def test_missing_wallet_details_are_asked_for(self):
        sim = self.run_shortcut([("ask", "Shop"), ("ask", "5"), ("menu", OPEN)], paid=("", ""))
        self.assertEqual(sim.clipboard, "5.00")

    def test_amount_formats(self):
        for shown, copied in (("$1,234.56", "1234.56"), ("US$0.99", "0.99"), ("$0.01", "0.01"),
                              ("23,41 $", "23.41"), ("$7", "7.00"), ("$1,234", "1234.00")):
            with self.subTest(shown=shown):
                sim = self.run_shortcut([("menu", OPEN)], paid=("Shop", shown))
                self.assertEqual(sim.clipboard, copied)

    def test_bad_amounts_stop_with_an_alert(self):
        for shown in ("$0.00", "-$5.00", "free", "$1.234"):
            with self.subTest(shown=shown):
                sim = self.run_shortcut([("menu", OPEN)], paid=("Shop", shown))
                self.assertNothingDone(sim)
                self.assertEqual(len(sim.alerts), 1)

    def test_needs_no_setup_and_never_uses_the_network(self):
        self.assertEqual(self.workflow["WFWorkflowImportQuestions"], [])
        used = {a["WFWorkflowActionIdentifier"] for a in self.workflow["WFWorkflowActions"]}
        self.assertNotIn("is.workflow.actions.downloadurl", used)
        self.assertNotIn(b"splitwise.com", plistlib.dumps(self.workflow))


if __name__ == "__main__":
    unittest.main()
