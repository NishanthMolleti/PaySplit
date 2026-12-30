#!/usr/bin/env python3
"""Offline stand-in for the parts of the Splitwise API that PaySplit uses.

    with MockSplitwise() as api:
        ...  # POST to api.url + "/create_expense" with "Bearer " + api.valid_key
        api.requests   # every JSON body sent to create_expense, accepted or not
        api.expenses   # only the expenses that were created

Or by hand:  python3 tests/mock_splitwise.py --port 8080

Validation follows https://dev.splitwise.com. The spec does not give the wording
of validation errors, so tests should not depend on the exact text (the 401 body
is the exception: it was captured from the live API).
"""
import argparse
import copy
import json
import re
import threading
from datetime import datetime, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

API_PREFIX = "/api/v3.0"
DEFAULT_KEY = "mock-valid-key"
UNAUTHORIZED = {"error": "Invalid API Request: you are not logged in"}


def _user(id, first_name, last_name):
    return {
        "id": id,
        "first_name": first_name,
        "last_name": last_name,
        "email": "user%d@example.com" % id,
        "registration_status": "confirmed",
        "picture": {"small": None, "medium": None, "large": None},
        "custom_picture": False,
    }


def _friend(id, first_name, last_name):
    return dict(_user(id, first_name, last_name), groups=[], balance=[],
                updated_at="2026-01-01T00:00:00Z")


def _group(id, name, members):
    return {
        "id": id,
        "name": name,
        "group_type": "other",
        "updated_at": "2026-01-01T00:00:00Z",
        "simplify_by_default": False,
        "members": [dict(m, balance=[]) for m in members],
        "original_debts": [],
        "simplified_debts": [],
    }


# IDs match examples/*.json, so the examples work against the default fixture.
DEFAULT_USER = dict(_user(1000001, "Test", "User"), default_currency="USD", locale="en")
DEFAULT_FRIENDS = [
    _friend(2000002, "Alex", "Smith"),
    _friend(2000003, "Alex", "Jones"),  # duplicate first name
    _friend(2000004, "Sam", None),      # null last name
    _friend(2000005, "Zoë", "Núñez"),   # accents
]
_ME = _user(1000001, "Test", "User")
_ALEX, _ALEX2, _SAM, _ZOE = (
    _user(f["id"], f["first_name"], f["last_name"]) for f in DEFAULT_FRIENDS)
DEFAULT_GROUPS = [
    _group(0, "Non-group expenses", [_ME, _ALEX, _ALEX2, _SAM, _ZOE]),
    _group(12345, "Apartment", [_ME, _ALEX]),
    _group(12346, "Trip", [_ME, _SAM, _ZOE]),
    _group(12347, "Trip", [_ME, _ALEX2]),  # duplicate name
]

_COMMON_FIELDS = {"cost", "description", "details", "date", "repeat_interval",
                  "currency_code", "category_id", "group_id", "split_equally"}
_SHARE_FIELD = re.compile(
    r"users__(\d+)__(user_id|first_name|last_name|email|paid_share|owed_share)")
_MONEY = re.compile(r"\d+(\.\d{1,2})?", re.ASCII)


class _Invalid(Exception):
    def __init__(self, message, field="base", status=200):
        super().__init__(message)
        self.field, self.message, self.status = field, message, status


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _money(value, field):
    if not isinstance(value, str) or not _MONEY.fullmatch(value):
        raise _Invalid("%s must be a decimal string with at most 2 decimal places, got %s"
                       % (field, json.dumps(value)), field)
    return Decimal(value)


def _money_out(value):
    """Format as in the spec's examples: "25.0", "23.4", "11.71"."""
    text = "%.2f" % value
    return text[:-1] if text.endswith("0") else text


class MockSplitwise:
    """The server. Use as a context manager, or call start() and stop()."""

    def __init__(self, user=None, friends=None, groups=None, valid_key=DEFAULT_KEY, port=0):
        self.user = copy.deepcopy(DEFAULT_USER if user is None else user)
        self.friends = copy.deepcopy(DEFAULT_FRIENDS if friends is None else friends)
        self.groups = copy.deepcopy(DEFAULT_GROUPS if groups is None else groups)
        self.valid_key = valid_key
        self.requests = []
        self.expenses = []
        self._forced = []
        self._lock = threading.Lock()
        self._thread = None
        self._server = ThreadingHTTPServer(("127.0.0.1", port), _handler_for(self))
        self._server.daemon_threads = True
        self.url = "http://127.0.0.1:%d%s" % (self._server.server_port, API_PREFIX)

    def start(self):
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        if self._thread:
            self._server.shutdown()
            self._thread.join()
            self._thread = None
        self._server.server_close()

    __enter__ = start

    def __exit__(self, *exc):
        self.stop()

    def force_next(self, status, body):
        """Answer the next request with this instead. body: str (raw) or JSON value."""
        self._forced.append((status, body))

    # -- request handling ---------------------------------------------------

    def _respond(self, method, path, headers, raw):
        with self._lock:
            endpoint = path[len(API_PREFIX) + 1:] if path.startswith(API_PREFIX + "/") else None
            body = None
            if method == "POST" and endpoint == "create_expense":
                try:
                    body = json.loads(raw.decode("utf-8"))
                    self.requests.append(body)
                except ValueError:
                    pass
            if self._forced:
                return self._forced.pop(0)

            routes = {("GET", "get_current_user"): lambda: {"user": self.user},
                      ("GET", "get_groups"): lambda: {"groups": self.groups},
                      ("GET", "get_friends"): lambda: {"friends": self.friends}}
            is_create = (method, endpoint) == ("POST", "create_expense")
            if not is_create and (method, endpoint) not in routes:
                return 404, {"errors": {"base": ["Invalid API Request: record not found"]}}
            if headers.get("Authorization") != "Bearer " + self.valid_key:
                return 401, UNAUTHORIZED
            if not is_create:
                return 200, routes[method, endpoint]()
            try:
                if headers.get_content_type() != "application/json":
                    raise _Invalid("Content-Type must be application/json", status=400)
                expense = self._create(body)
            except _Invalid as e:
                return e.status, {"expenses": [], "errors": {e.field: [e.message]}}
            self.expenses.append(expense)
            return 200, {"expenses": [expense], "errors": {}}

    def _create(self, body):
        if not isinstance(body, dict):
            raise _Invalid("Request body must be a JSON object", status=400)
        for key in body:
            if key not in _COMMON_FIELDS and not _SHARE_FIELD.fullmatch(key):
                raise _Invalid("Unrecognized parameter `%s`" % key, status=400)

        for field in ("cost", "description", "group_id"):
            if body.get(field) in (None, ""):
                raise _Invalid("%s can't be blank" % field, field)
        cost = _money(body["cost"], "cost")
        if cost <= 0:
            raise _Invalid("cost must be greater than 0", "cost")
        description = body["description"]
        if not isinstance(description, str) or not description.strip():
            raise _Invalid("description must be non-blank text", "description")
        currency = body.get("currency_code", self.user.get("default_currency", "USD"))
        if not isinstance(currency, str) or not re.fullmatch("[A-Z]{3}", currency):
            raise _Invalid("currency_code is invalid", "currency_code")

        group_id = body["group_id"]
        if not _is_int(group_id):
            raise _Invalid("group_id must be an integer", "group_id")
        group = next((g for g in self.groups if g["id"] == group_id), None)
        if group is None and group_id != 0:
            raise _Invalid("group_id is not one of your groups", "group_id")

        people = {self.user["id"]: self.user}
        members = group["members"] if group_id != 0 else self.friends
        people.update((m["id"], m) for m in members)

        has_shares = any(k.startswith("users__") for k in body)
        if "split_equally" in body:
            if body["split_equally"] is not True:
                raise _Invalid("split_equally must be true when present", "split_equally")
            if has_shares:
                raise _Invalid("Provide either split_equally or shares, not both")
            if group_id == 0:
                raise _Invalid("split_equally requires a non-zero group_id")
            shares = self._equal_shares(cost, list(people))
        elif has_shares:
            shares = self._given_shares(body, cost, people)
        else:
            raise _Invalid("Provide split_equally or a list of shares")
        return self._expense(body, cost, currency, group_id, people, shares)

    def _equal_shares(self, cost, ids):
        cents, extra = divmod(int(cost * 100), len(ids))
        return [(uid, cost if uid == self.user["id"] else Decimal(0),
                 Decimal(cents + (i < extra)) / 100) for i, uid in enumerate(ids)]

    @staticmethod
    def _given_shares(body, cost, people):
        rows = {}
        for key, value in body.items():
            match = _SHARE_FIELD.fullmatch(key)
            if match:
                rows.setdefault(int(match.group(1)), {})[match.group(2)] = value
        shares, seen = [], set()
        for index, row in sorted(rows.items()):
            prefix = "users__%d__" % index
            for name in ("user_id", "paid_share", "owed_share"):
                if name not in row:
                    raise _Invalid("%s%s is required" % (prefix, name))
            uid = row["user_id"]
            # The spec types user 0's ID as integer and later ones as string.
            if isinstance(uid, str) and re.fullmatch("[0-9]+", uid):
                uid = int(uid)
            if not _is_int(uid) or uid not in people:
                raise _Invalid("%suser_id is not you, a friend or a group member" % prefix)
            if uid in seen:
                raise _Invalid("%suser_id is listed twice" % prefix)
            seen.add(uid)
            shares.append((uid, _money(row["paid_share"], prefix + "paid_share"),
                           _money(row["owed_share"], prefix + "owed_share")))
        for label, total in (("paid", sum(s[1] for s in shares)),
                             ("owed", sum(s[2] for s in shares))):
            if total != cost:
                raise _Invalid("The total of everyone's %s shares (%s) is different than "
                               "the total cost (%s)" % (label, total, cost))
        return shares

    def _expense(self, body, cost, currency, group_id, people, shares):
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        me = {k: self.user.get(k) for k in ("id", "first_name", "last_name")}
        users = []
        for uid, paid, owed in shares:
            person = {k: people[uid].get(k) for k in ("id", "first_name", "last_name")}
            users.append({"user": person, "user_id": uid, "paid_share": _money_out(paid),
                          "owed_share": _money_out(owed), "net_balance": _money_out(paid - owed)})
        return {
            "id": 51023 + len(self.expenses),
            "group_id": group_id or None,
            "friendship_id": None,
            "expense_bundle_id": None,
            "description": body["description"],
            "repeats": False,
            "repeat_interval": body.get("repeat_interval", "never"),
            "details": body.get("details"),
            "comments_count": 0,
            "payment": False,
            "cost": _money_out(cost),
            "currency_code": currency,
            "date": body.get("date", now),
            "created_at": now,
            "created_by": me,
            "updated_at": now,
            "updated_by": None,
            "deleted_at": None,
            "deleted_by": None,
            "category": {"id": body.get("category_id", 18), "name": "General"},
            "receipt": {"large": None, "original": None},
            "users": users,
        }


def _handler_for(mock):
    class Handler(BaseHTTPRequestHandler):
        def _handle(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            status, body = mock._respond(self.command, urlsplit(self.path).path,
                                         self.headers, raw)
            is_raw = isinstance(body, str)
            data = (body if is_raw else json.dumps(body, ensure_ascii=False)).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type",
                             "text/html; charset=utf-8" if is_raw
                             else "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = _handle

        def log_message(self, *args):
            pass

    return Handler


def main():
    parser = argparse.ArgumentParser(description="Run the mock Splitwise API on 127.0.0.1.")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--key", default=DEFAULT_KEY, help="API key to accept (default: %(default)s)")
    args = parser.parse_args()
    mock = MockSplitwise(valid_key=args.key, port=args.port)
    print("Mock Splitwise at %s  (key: %s)  Ctrl-C to stop" % (mock.url, mock.valid_key), flush=True)
    try:
        mock._server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        mock._server.server_close()


if __name__ == "__main__":
    main()
