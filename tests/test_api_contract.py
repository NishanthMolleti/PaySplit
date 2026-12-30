"""Request bodies and response handling, checked against the mock Splitwise API."""
import json
import re
import subprocess
import sys
import unittest
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from mock_splitwise import MockSplitwise  # noqa: E402

EXAMPLES = HERE.parent / "examples"
NO_RESPONSE = "No response / unexpected response from Splitwise"


def interpret(response):
    """Reference for the shortcut's success rule. Returns (logged, message).

    Logged only if expenses[0].id is present and non-empty. Otherwise the message
    is `errors` if non-empty, else `error`, else a generic one.
    """
    if not isinstance(response, dict):
        return False, NO_RESPONSE
    expenses = response.get("expenses")
    first = expenses[0] if isinstance(expenses, list) and expenses else None
    if isinstance(first, dict) and first.get("id") not in (None, ""):
        return True, ""
    for key in ("errors", "error"):
        value = response.get(key)
        if value:
            return False, value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return False, NO_RESPONSE


def example(name, **changes):
    """An example body with changes applied; a value of None removes the field."""
    body = json.loads((EXAMPLES / name).read_text(encoding="utf-8"))
    body.update(changes)
    return {k: v for k, v in body.items() if v is not None}


class ApiTestCase(unittest.TestCase):
    def setUp(self):
        self.api = MockSplitwise().start()
        self.addCleanup(self.api.stop)

    def call(self, endpoint, body=None, key=None, content_type="application/json"):
        """Returns (status, parsed JSON, or raw text if it isn't JSON)."""
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.api.url + "/" + endpoint, data=data, headers={
            "Authorization": "Bearer " + (self.api.valid_key if key is None else key),
            "Content-Type": content_type})
        try:
            with urllib.request.urlopen(request, timeout=5) as r:
                status, raw = r.status, r.read()
        except urllib.error.HTTPError as e:
            with e:
                status, raw = e.code, e.read()
        try:
            return status, json.loads(raw)
        except ValueError:
            return status, raw.decode()

    def assertRejected(self, body, mentions, status=200):
        before = len(self.api.expenses)
        got_status, response = self.call("create_expense", body)
        self.assertEqual(got_status, status)
        self.assertEqual(response["expenses"], [])
        logged, message = interpret(response)
        self.assertFalse(logged)
        self.assertIn(mentions, message)
        self.assertEqual(len(self.api.expenses), before)


class ExampleTests(ApiTestCase):
    def test_every_example_is_accepted(self):
        paths = sorted(EXAMPLES.glob("*.json"))
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(path.name):
                body = example(path.name)
                status, response = self.call("create_expense", body)
                self.assertEqual(status, 200)
                self.assertEqual(response["errors"], {})
                self.assertEqual(interpret(response), (True, ""))
                self.assertEqual(self.api.requests[-1], body)

    def owed(self, body):
        _, response = self.call("create_expense", body)
        return {u["user_id"]: u["owed_share"] for u in response["expenses"][0]["users"]}

    def test_examples_split_as_described(self):
        self.assertEqual(self.owed(example("group-equal.json")),
                         {1000001: "11.7", 2000002: "11.7"})
        self.assertEqual(self.owed(example("friend-equal.json")),
                         {1000001: "11.71", 2000002: "11.7"})
        self.assertEqual(self.owed(example("friend-owes-full.json")),
                         {1000001: "0.0", 2000002: "23.4"})


class ValidationTests(ApiTestCase):
    def test_equal_split_needs_a_real_group(self):
        self.assertRejected(example("group-equal.json", group_id=0), "non-zero group_id")
        self.assertRejected(example("group-equal.json", group_id=999), "group_id")
        self.assertRejected(example("group-equal.json", group_id="12345"), "group_id")

    def test_required_fields(self):
        for field in ("cost", "description", "group_id"):
            for name in ("group-equal.json", "friend-equal.json"):
                with self.subTest(field=field, example=name):
                    self.assertRejected(example(name, **{field: None}), field)
        self.assertRejected(example("group-equal.json", description="  "), "description")
        self.assertRejected(example("group-equal.json", split_equally=None), "split_equally")

    def test_money_format(self):
        for cost in ("23.405", "$23.40", "23,40", "1,234.00", "-5", "0", "0.00", "", "abc", 23.4, 23):
            with self.subTest(cost=cost):
                self.assertRejected(example("group-equal.json", cost=cost), "cost")
        self.assertRejected(example("friend-equal.json", users__1__owed_share="11.705"),
                            "users__1__owed_share")

    def test_shares_must_sum_exactly(self):
        # 23.41 / 2 rounded up on both sides: the classic one-cent error.
        self.assertRejected(example("friend-equal.json", users__1__owed_share="11.71"), "owed")
        self.assertRejected(example("friend-equal.json", users__0__paid_share="23.40"), "paid")

    def test_exact_decimal_sums(self):
        # 0.1 + 0.2 != 0.3 in binary floating point.
        body = example("friend-equal.json", cost="0.30", users__0__paid_share="0.3",
                       users__0__owed_share="0.10", users__1__owed_share="0.20")
        self.assertTrue(interpret(self.call("create_expense", body)[1])[0])

    def test_share_fields_are_required(self):
        for field in ("user_id", "paid_share", "owed_share"):
            with self.subTest(field):
                self.assertRejected(example("friend-equal.json", **{"users__1__" + field: None}),
                                    "users__1__" + field)

    def test_share_users(self):
        self.assertRejected(example("friend-equal.json", users__0__user_id=42), "users__0__user_id")
        self.assertRejected(example("friend-equal.json", users__1__user_id=1000001), "twice")
        # A friend, but not in group 12345.
        self.assertRejected(example("friend-equal.json", group_id=12345,
                                    users__1__user_id=2000003), "users__1__user_id")

    def test_bad_requests_are_400(self):
        self.assertRejected(example("group-equal.json", merchant="x"), "merchant", status=400)
        self.assertRejected([], "JSON object", status=400)
        status, response = self.call("create_expense", example("group-equal.json"),
                                     content_type="application/x-www-form-urlencoded")
        self.assertEqual(status, 400)
        self.assertFalse(interpret(response)[0])


class ServerTests(ApiTestCase):
    def test_bad_key(self):
        for endpoint, body in (("get_current_user", None), ("get_groups", None),
                               ("get_friends", None),
                               ("create_expense", example("group-equal.json"))):
            for key in ("wrong", ""):
                with self.subTest(endpoint=endpoint, key=key):
                    status, response = self.call(endpoint, body, key=key)
                    self.assertEqual(status, 401)
                    self.assertEqual(
                        response, {"error": "Invalid API Request: you are not logged in"})
        self.assertEqual(self.api.expenses, [])

    def test_default_fixture(self):
        self.assertEqual(self.call("get_current_user")[1]["user"]["id"], 1000001)
        friends = self.call("get_friends")[1]["friends"]
        first_names = [f["first_name"] for f in friends]
        self.assertLess(len(set(first_names)), len(first_names))
        self.assertIn(None, [f["last_name"] for f in friends])
        self.assertIn("Zoë", first_names)
        groups = self.call("get_groups")[1]["groups"]
        self.assertIn((0, "Non-group expenses"), [(g["id"], g["name"]) for g in groups])
        names = [g["name"] for g in groups]
        self.assertLess(len(set(names)), len(names))

    def test_fixture_overrides(self):
        with MockSplitwise(friends=[], groups=[], valid_key="other") as api:
            self.api = api
            self.assertEqual(self.call("get_friends"), (200, {"friends": []}))
            self.assertEqual(self.call("get_groups"), (200, {"groups": []}))

    def test_runs_as_a_script(self):
        process = subprocess.Popen(
            [sys.executable, str(HERE / "mock_splitwise.py"), "--port", "0"],
            stdout=subprocess.PIPE, text=True)
        try:
            url = re.search(r"http://\S+", process.stdout.readline()).group()
            self.assertTrue(url.endswith("/api/v3.0"))
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(url + "/get_groups", timeout=5)
            self.assertEqual(caught.exception.code, 401)
            caught.exception.close()
        finally:
            process.terminate()
            process.wait(timeout=5)
            process.stdout.close()


class SuccessRuleTests(ApiTestCase):
    def test_bad_key_is_not_success(self):
        """The original bug: a 401 has `error` and no `errors`, so it looked logged."""
        _, response = self.call("create_expense", example("group-equal.json"), key="wrong")
        self.assertNotIn("errors", response)
        self.assertEqual(interpret(response),
                         (False, "Invalid API Request: you are not logged in"))

    def test_non_json_server_error(self):
        self.api.force_next(502, "<html>Bad Gateway</html>")
        status, response = self.call("create_expense", example("group-equal.json"))
        self.assertEqual(status, 502)
        self.assertEqual(interpret(response), (False, NO_RESPONSE))

    def test_response_shapes(self):
        cases = [
            ({"expenses": [{"id": 1}], "errors": {}}, True, ""),
            ({"expenses": [{"id": 1}]}, True, ""),
            ({"expenses": [], "errors": {"base": ["Nope"]}}, False, '{"base": ["Nope"]}'),
            ({"errors": {"base": ["Nope"]}, "error": "Other"}, False, '{"base": ["Nope"]}'),
            ({"errors": {}, "error": "Other"}, False, "Other"),
            ({"errors": ["Nope"]}, False, '["Nope"]'),
            ({"expenses": [], "errors": {}}, False, NO_RESPONSE),
            ({"expenses": [{}], "errors": {}}, False, NO_RESPONSE),
            ({"expenses": [{"id": None}]}, False, NO_RESPONSE),
            ({"expenses": [{"id": ""}]}, False, NO_RESPONSE),
            ({"expenses": None}, False, NO_RESPONSE),
            ({}, False, NO_RESPONSE),
            ([], False, NO_RESPONSE),
            ("", False, NO_RESPONSE),
            (None, False, NO_RESPONSE),
        ]
        for response, logged, message in cases:
            with self.subTest(response=response):
                self.assertEqual(interpret(response), (logged, message))


if __name__ == "__main__":
    unittest.main()
