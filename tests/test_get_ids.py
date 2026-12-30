"""Tests for scripts/get-ids.sh, run under /bin/bash against a local HTTP stub."""
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
from socketserver import TCPServer
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "get-ids.sh"
KEY = "dummy-test-key-1234567890"
ME = {"id": 42, "first_name": "Test", "last_name": None}


def friend(id, first, last=None):
    return {"id": id, "first_name": first, "last_name": last}


def group(id, name):
    return {"id": id, "name": name}


class Stub(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, groups=(), friends=(), status=200, raw=None):
        self.bodies = {
            "/get_current_user": {"user": ME},
            "/get_groups": {"groups": list(groups)},
            "/get_friends": {"friends": list(friends)},
        }
        self.status, self.raw, self.auth = status, raw, []
        super().__init__(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.server_port

    def server_bind(self):
        TCPServer.server_bind(self)  # skip HTTPServer's slow reverse DNS lookup
        self.server_name, self.server_port = self.server_address

    def __enter__(self):
        threading.Thread(target=self.serve_forever, args=(0.01,), daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.shutdown()
        self.server_close()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        server = self.server
        auth = self.headers.get("Authorization")
        server.auth.append(auth)
        status = server.status if auth == "Bearer " + KEY else 401
        body = server.raw
        if body is None:
            body = json.dumps(server.bodies.get(self.path, {})).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def execute(url, script=SCRIPT, key=KEY, stdin="", **extra):
    env = {"PATH": os.environ["PATH"], "HOME": tempfile.gettempdir(),
           "no_proxy": "*", "SPLITWISE_API_BASE": url, **extra}
    if key is not None:
        env["SPLITWISE_API_KEY"] = key
    return subprocess.run(["/bin/bash", str(script)], env=env, input=stdin,
                          capture_output=True, text=True, timeout=20)


def targets_line(stdout):
    lines = stdout.splitlines()
    at = next(i for i, l in enumerate(lines) if l.startswith("== Targets dictionary"))
    return lines[at + 1]


def parse_targets(stdout):
    """Read the dictionary however it is laid out; test_output_format checks the layout."""
    after = stdout.split("== Targets dictionary", 1)[1]
    return json.JSONDecoder().raw_decode(after[after.index("{"):])[0]


class GetIdsTest(unittest.TestCase):
    def run_ok(self, groups=(), friends=(), **kw):
        with Stub(groups, friends) as stub:
            result = execute(stub.url, **kw)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(KEY, result.stdout + result.stderr)
        return result

    def check(self, groups, friends, expected):
        """expected maps key -> id; every target must survive with the right type."""
        targets = parse_targets(self.run_ok(groups, friends).stdout)
        self.assertEqual({k: v["id"] for k, v in targets.items()}, expected)
        for key, value in targets.items():
            self.assertEqual(value, {"type": "group" if key.startswith("🏠 ") else "friend",
                                     "id": expected[key]})

    def test_unique_names_use_first_name_and_group_zero_is_excluded(self):
        self.check([group(0, "Non-group expenses"), group(7, "Flat")],
                   [friend(1, "Alex", "Kim"), friend(2, "Sam")],
                   {"🏠 Flat": 7, "👤 Alex": 1, "👤 Sam": 2})

    def test_duplicate_first_names_get_last_name(self):
        self.check([], [friend(1, "Alex", "Kim"), friend(2, "Alex", "Lee"), friend(3, "Sam", "Ray")],
                   {"👤 Alex Kim": 1, "👤 Alex Lee": 2, "👤 Sam": 3})

    def test_duplicate_full_names_get_id(self):
        self.check([], [friend(123, "Alex", "Kim"), friend(124, "Alex", "Kim"), friend(3, "Alex", "Lee")],
                   {"👤 Alex Kim (#123)": 123, "👤 Alex Kim (#124)": 124, "👤 Alex Lee": 3})

    def test_missing_last_names(self):
        self.check([], [friend(1, "Alex"), friend(2, "Alex", ""), friend(3, "Alex", "  "), friend(4, "Alex", "Kim")],
                   {"👤 Alex (#1)": 1, "👤 Alex (#2)": 2, "👤 Alex (#3)": 3, "👤 Alex Kim": 4})

    def test_blank_names(self):
        self.check([group(5, "  "), group(6, None)],
                   [friend(1, " \t"), friend(2, None), friend(3, "", "Solo"), friend(4, " Bo\n", "X")],
                   {"🏠 Unnamed (#5)": 5, "🏠 Unnamed (#6)": 6, "👤 Unnamed (#1)": 1,
                    "👤 Unnamed (#2)": 2, "👤 Solo": 3, "👤 Bo": 4})

    def test_names_differing_only_in_case_or_spacing(self):
        self.check([], [friend(1, "alex", "Kim"), friend(2, " Alex ", "Lee")],
                   {"👤 alex Kim": 1, "👤 Alex Lee": 2})

    def test_generated_full_name_matches_a_real_first_name(self):
        self.check([], [friend(1, "Alex", "Kim"), friend(2, "Alex", "Lee"), friend(3, "Alex Kim")],
                   {"👤 Alex Kim (#1)": 1, "👤 Alex Lee": 2, "👤 Alex Kim (#3)": 3})

    def test_generated_id_key_matches_a_real_name(self):
        self.check([group(1, "Trip"), group(2, "Trip"), group(3, "Trip (#1)")],
                   [friend(1, "Al"), friend(2, "Al"), friend(3, "Al (#1)")],
                   {"🏠 Trip (#1) (#1)": 1, "🏠 Trip (#2)": 2, "🏠 Trip (#1) (#3)": 3,
                    "👤 Al (#1) (#1)": 1, "👤 Al (#2)": 2, "👤 Al (#1) (#3)": 3})

    def test_duplicate_groups_get_id(self):
        self.check([group(8, "Trip"), group(9, "Trip"), group(10, "Flat")], [],
                   {"🏠 Trip (#8)": 8, "🏠 Trip (#9)": 9, "🏠 Flat": 10})

    def test_group_and_friend_may_share_a_name(self):
        self.check([group(8, "Alex")], [friend(1, "Alex")], {"🏠 Alex": 8, "👤 Alex": 1})

    def test_no_groups_or_friends(self):
        self.check([], [], {})

    def test_output_format(self):
        out = self.run_ok([group(8, 'Say "hi"\n\\ now')], [friend(1, "José", "Ruiz")]).stdout
        line = targets_line(out)
        self.assertEqual(line, json.dumps(json.loads(line), ensure_ascii=False, separators=(",", ":")))
        self.assertEqual(json.loads(line)['🏠 Say "hi" \\ now'], {"type": "group", "id": 8})
        self.assertIn("YOUR_ID = 42", out.splitlines())
        self.assertIn("José Ruiz  id=1", out.splitlines())
        self.assertIn("Test  id=42", out.splitlines())

    def test_large_account(self):
        # Bigger than the macOS argument limit (1 MB).
        groups = [dict(group(i, "Trip"), pad="x" * 6000) for i in range(1, 301)]
        out = self.run_ok(groups, [friend(i, "Alex", "Kim") for i in range(1, 301)]).stdout
        self.assertEqual(len(json.loads(targets_line(out))), 600)

    def test_auth_failure(self):
        with Stub() as stub:
            result = execute(stub.url, key="dummy-wrong-key")
        self.assertEqual(result.returncode, 2)
        self.assertIn("Authentication failed", result.stderr)
        self.assertNotIn("Network", result.stderr)
        self.assertNotIn("dummy-wrong-key", result.stdout + result.stderr)
        self.assertNotIn("Targets", result.stdout)

    def test_network_failure(self):
        with socket.socket() as s:  # bound but not listening: connections are refused
            s.bind(("127.0.0.1", 0))
            result = execute("http://127.0.0.1:%d" % s.getsockname()[1])
        self.assertEqual(result.returncode, 3)
        self.assertIn("Network failure", result.stderr)
        self.assertNotIn("Authentication", result.stderr)
        self.assertNotIn(KEY, result.stdout + result.stderr)

    def test_server_error_and_non_json(self):
        for kw in ({"status": 500}, {"raw": b"<html>login</html>"}, {"raw": b""}, {"raw": b"{}"}):
            with self.subTest(kw), Stub(**kw) as stub:
                result = execute(stub.url)
                self.assertEqual(result.returncode, 4, result.stderr)
                self.assertNotIn(KEY, result.stdout + result.stderr)

    def test_key_from_prompt(self):
        self.run_ok([], [], key=None, stdin=KEY + "\n")

    def test_bad_keys_are_rejected_without_a_request(self):
        for key in ('bad"key', "bad\\key"):
            with self.subTest(key), Stub() as stub:
                result = execute(stub.url, key=key)
                self.assertEqual(result.returncode, 1)
                self.assertNotIn(key, result.stdout + result.stderr)
                self.assertEqual(stub.auth, [])
        self.assertEqual(execute("http://127.0.0.1:1", key=None).returncode, 1)

    def test_key_is_not_in_child_arguments_or_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp, "log")
            for tool in ("curl", "jq"):
                shim = Path(tmp, tool)
                shim.write_text('#!/bin/bash\n{ echo "ran %s"; printf "%%s\\n" "$@"; /usr/bin/env; } >> "%s"\n'
                                'exec "%s" "$@"\n' % (tool, log, shutil.which(tool)))
                shim.chmod(0o755)
            self.run_ok([], [friend(1, "Alex")], PATH=tmp + ":" + os.environ["PATH"])
            logged = log.read_text()
        self.assertIn("ran curl", logged)
        self.assertIn("ran jq", logged)
        self.assertFalse(KEY in logged, "the key was visible to a child process")


if __name__ == "__main__":
    unittest.main()
