"""只在回环地址重放合成请求。无需页面文件、浏览器或外部服务。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from io import StringIO
import json
import re
import xml.etree.ElementTree as ET
from threading import Thread
import unittest
from unittest.mock import patch

import run
from cases import lab, office, reader, reports, teaching, training, weather


CASES = {
    "teaching": teaching, "office": office, "lab": lab, "reader": reader,
    "training": training, "weather": weather, "reports": reports,
}
ASSETS = {
    "index.html": "<title>样本</title>".encode(),
    "style.css": b"body{color:#234}",
    "app.js": b"'use strict'",
    "paper.svg": b"<svg/>",
    "extra.txt": b"not published",
}
SAMPLE = b'{"id":"office","events":["finance","guest"]}'


class BrowserContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.files = run.load_assets()
        self.script = self.files["app.js"].decode()
        start = self.script.index("[", self.script.index("const chapters = "))
        self.entries, _end = json.JSONDecoder().raw_decode(self.script, start)

    def test_the_seven_guides_follow_available_actions(self) -> None:
        self.assertEqual([row["id"] for row in self.entries], list(CASES))
        for row in self.entries:
            with self.subTest(name=row["id"]):
                self.assertTrue(row["path"])
                events = []
                for event in row["path"]:
                    view = run.replay({"id": row["id"], "events": events})
                    self.assertIn(event, [action["id"] for action in view["actions"]])
                    self.assertRegex(event, "^[a-z_]{1,36}$")
                    events.append(event)
                final = run.replay({"id": row["id"], "events": events})
                self.assertTrue(final["timeline"])
                self.assertEqual(final, CASES[row["id"]].scenario(events))

    def test_the_four_files_form_a_complete_page(self) -> None:
        document = self.files["index.html"].decode()
        sheet = self.files["style.css"].decode()
        references = set(re.findall(r"byId\('([^']+)'\)", self.script))
        ids = re.findall(r'\bid="([^"]+)"', document)
        self.assertTrue(references)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(references - set(ids), set())
        self.assertIn('src="/app.js"', document)
        self.assertIn('href="/style.css"', document)
        self.assertIn('/paper.svg', sheet)
        plates = ET.fromstring(self.files["paper.svg"])
        self.assertEqual(len(plates), len(CASES))
        for i, item in enumerate(self.entries):
            self.assertEqual(int(plates[i].get("y")), i * 236)
            if i:
                self.assertIn(f'[data-page="{item["id"]}"]', sheet)


class CommandTests(unittest.TestCase):
    def command(self, *args: str, expected: int = 0) -> dict | list:
        output = StringIO()
        with redirect_stdout(output), patch("run.load_assets", side_effect=AssertionError):
            self.assertEqual(run.main(list(args)), expected)
        return json.loads(output.getvalue())

    def test_catalog_and_replay_need_no_page_files(self) -> None:
        self.assertEqual(self.command("list"), [
            {"id": key, "title": case.scenario([])["title"]} for key, case in CASES.items()
        ])
        self.assertEqual(self.command("demo", "office", "finance", "guest"),
                         office.scenario(["finance", "guest"]))
        self.assertEqual(self.command("demo", "reader"), reader.scenario([]))

    def test_cli_errors_are_json(self) -> None:
        for args in (("demo",), ("demo", "unknown"), ("demo", "lab", "approve"),
                     ("demo", "office", "guest", "prepare")):
            with self.subTest(args=args):
                error = self.command(*args, expected=2)
                self.assertEqual(set(error), {"error"})
                self.assertRegex(error["error"], "[一-龥]")

    def test_open_browser_only_on_request(self) -> None:
        with (patch("run.load_assets", return_value=ASSETS),
              patch.object(run.DemoServer, "serve_forever", side_effect=KeyboardInterrupt),
              patch("webbrowser.open", return_value=True) as launch):
            for args in ([], ["--port", "0", "--open"]):
                output = StringIO()
                with redirect_stdout(output):
                    self.assertEqual(run.main(args), 0)
                url = output.getvalue().splitlines()[0]
                self.assertRegex(url, r"^http://127\.0\.0\.1:[1-9][0-9]{0,4}/$")
                if args:
                    launch.assert_called_once_with(url)
                else:
                    launch.assert_not_called()

    def test_missing_browser_keeps_the_copyable_local_address(self) -> None:
        with (patch("run.load_assets", return_value=ASSETS),
              patch.object(run.DemoServer, "serve_forever", side_effect=KeyboardInterrupt),
              patch("webbrowser.open", side_effect=OSError("private-marker")),
              redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as errors):
            self.assertEqual(run.main(["--open"]), 0)
        self.assertIn("http://127.0.0.1:", output.getvalue())
        self.assertIn("手动打开", errors.getvalue())
        self.assertNotIn("private-marker", errors.getvalue())

    def test_check_reports_suite_failure_without_restarting_itself(self) -> None:
        failing = unittest.TestSuite([unittest.FunctionTestCase(lambda: self.fail("合成失败"))])
        with (patch.object(unittest.defaultTestLoader, "discover", return_value=failing),
              redirect_stderr(StringIO()) as errors):
            self.assertEqual(run.main(["check"]), 1)
        self.assertIn("合成失败", errors.getvalue())

    def test_bad_port_or_missing_page_never_starts_browser(self) -> None:
        with (patch("webbrowser.open") as launch,
              patch("run.load_assets", side_effect=OSError("private-marker")),
              redirect_stderr(StringIO()) as errors):
            for port in ("-1", "65536", "abc"):
                with self.subTest(port=port), self.assertRaises(SystemExit) as raised:
                    run.main(["--port", port, "--open"])
                self.assertEqual(raised.exception.code, 2)
            self.assertEqual(run.main(["--open"]), 1)
            self.assertNotIn("private-marker", errors.getvalue())
            launch.assert_not_called()


class LocalHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = run.DemoServer(assets=ASSETS)
        cls.addClassCleanup(cls.server.server_close)
        worker = Thread(target=cls.server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        cls.addClassCleanup(worker.join, 3)
        cls.addClassCleanup(cls.server.shutdown)
        cls.host = f"127.0.0.1:{cls.server.server_port}"
        cls.origin = "http://" + cls.host

    def request(self, method: str = "POST", path: str = "/api/demo", body: bytes = SAMPLE,
                **headers: str | list[str] | None) -> tuple[int, dict, bytes]:
        """允许在合成请求中省略或重复指定的请求头。"""
        fields = {"Host": self.host}
        if method == "POST":
            fields.update({"Origin": self.origin, "Content-Type": "application/json",
                           "Content-Length": str(len(body))})
        fields.update(headers)
        conn = HTTPConnection(*self.server.server_address, timeout=5)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for name, value in fields.items():
                if value is not None:
                    for part in value if isinstance(value, list) else [value]:
                        conn.putheader(name, part)
            conn.endheaders(body if method == "POST" else None)
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def error(self, expected: int, *args, **kwargs) -> str:
        status, headers, body = self.request(*args, **kwargs)
        self.assertEqual(status, expected)
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
        data = json.loads(body)
        self.assertEqual(set(data), {"error"})
        self.assertRegex(data["error"], "[一-龥]")
        self.assertNotIn("private-marker", data["error"])
        return data["error"]

    def test_only_four_public_resources(self) -> None:
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        for path, name, mime in (("/", "index.html", "text/html"),
                                 ("/app.js", "app.js", "text/javascript"),
                                 ("/style.css", "style.css", "text/css"),
                                 ("/paper.svg", "paper.svg", "image/svg+xml")):
            with self.subTest(path=path):
                status, headers, body = self.request("GET", path)
                self.assertEqual((status, body), (200, ASSETS[name]))
                self.assertEqual(headers["Content-Type"].split(";")[0], mime)
                self.assertEqual(int(headers["Content-Length"]), len(body))
                status, headers, body = self.request("HEAD", path)
                self.assertEqual((status, body), (200, b""))
                self.assertEqual(int(headers["Content-Length"]), len(ASSETS[name]))
        for path in ("/index.html", "/extra.txt", "/web/app.js", "/app.js?v=1",
                     "//style.css", "/../run.py", "/%2e%2e/run.py"):
            with self.subTest(path=path):
                self.error(404, "GET", path)

    def test_opening_a_link_only_allows_the_public_document(self) -> None:
        for source in ("cross-site", "same-site"):
            nav = {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document",
                   "Sec-Fetch-Site": source}
            self.assertEqual(self.request("GET", "/", **nav)[0], 200)
            self.error(403, "GET", "/app.js", **nav)
            self.error(403, "GET", "/", Origin="null", **nav)
            self.error(403, "GET", "/", **{**nav, "Sec-Fetch-Dest": "iframe"})
            self.error(403, "GET", "/", **{**nav, "Sec-Fetch-Mode": "cors"})
            self.error(403, "GET", "/", **{**nav, "Sec-Fetch-Site": [source, source]})
            self.error(403, "POST", "/api/demo", **nav)

    def test_local_resources_and_responses_stay_local(self) -> None:
        for method, path in (("GET", "/"), ("POST", "/api/demo")):
            status, headers, _ = self.request(method, path)
            self.assertEqual(status, 200)
            self.assertNotIn("Access-Control-Allow-Origin", headers)
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(headers["Referrer-Policy"], "no-referrer")
            self.assertEqual(headers["Cross-Origin-Resource-Policy"], "same-origin")
            policy = headers["Content-Security-Policy"]
            for rule in ("default-src 'none'", "connect-src 'self'", "script-src 'self'",
                         "style-src 'self'", "frame-ancestors 'none'", "base-uri 'none'"):
                self.assertIn(rule, policy)
            self.assertNotIn("unsafe", policy)

    def test_same_origin_replay_returns_the_actual_view_and_keeps_no_history(self) -> None:
        status, headers, data = self.request(**{"Content-Type": "Application/JSON; charset=UTF-8"})
        self.assertEqual((status, json.loads(data)), (200, office.scenario(["finance", "guest"])))
        self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
        for key, case in CASES.items():
            with self.subTest(case=key):
                status, _, data = self.request(body=json.dumps({"id": key, "events": []}).encode())
                self.assertEqual((status, json.loads(data)), (200, case.scenario([])))

    def test_concurrent_replays_are_independent(self) -> None:
        def submit(events: list[str]) -> dict:
            body = json.dumps({"id": "office", "events": events}).encode()
            return json.loads(self.request(body=body)[2])
        paths = [["prepare", "confirm"], ["guest"], ["finance"], []] * 3
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(submit, paths)), [office.scenario(p) for p in paths])

    def test_rejects_incorrect_methods_and_paths(self) -> None:
        self.assertEqual(self.request("GET", "/api/demo")[1]["Allow"], "POST")
        self.assertEqual(self.request("POST", "/style.css")[1]["Allow"], "GET, HEAD")
        self.error(405, "GET", "/api/demo")
        self.error(405, "POST", "/style.css")
        self.error(405, "OPTIONS", "/api/demo")
        self.error(405, "PUT", "/api/demo")
        self.error(404, "POST", "/api/private-marker")

    def test_rejects_wrong_or_ambiguous_authority(self) -> None:
        for field, value in (("Host", None), ("Host", "localhost"),
                             ("Host", [self.host, self.host]), ("Origin", None),
                             ("Origin", "null"), ("Origin", "https://" + self.host),
                             ("Origin", self.origin + "0"), ("Origin", [self.origin] * 2),
                             ("Sec-Fetch-Site", "cross-site")):
            with self.subTest(field=field, value=value):
                self.error(403, **{field: value})
        self.error(403, "GET", "/", Host="elsewhere.invalid")
        self.error(403, "GET", "/", Origin="null")

    def test_requires_plain_utf8_json(self) -> None:
        for content in (None, "text/plain", "application/jsonp", "application/json;charset=gbk",
                        ["application/json", "application/json"]):
            with self.subTest(content=content):
                self.error(415, **{"Content-Type": content})
        self.error(415, **{"Content-Encoding": "gzip"})

    def test_requires_explicit_bounded_size(self) -> None:
        for code, length in ((411, None), (400, "-2"), (400, "NaN"), (400, ["2", "2"]),
                             (400, "0"), (413, "8193"), (413, "9" * 100)):
            with self.subTest(length=length):
                self.error(code, body=b"", **{"Content-Length": length})
        self.error(400, **{"Transfer-Encoding": "chunked"})
        self.error(400, "GET", "/", **{"Content-Length": "2"})
        accepted = SAMPLE.ljust(8192)
        self.assertEqual(self.request(body=accepted)[0], 200)

    def test_invalid_input_never_reaches_a_different_demo(self) -> None:
        for body in (b"\xff", b"{", b"null", b"[]", b"[" * 2000 + b"]" * 2000,
                     b'{"id":"lab","id":"office","events":[]}',
                     b'{"id":"office","events":[],"extra":"private-marker"}',
                     b'{"id":"private-marker","events":[]}', b'{"events":[]}', b'{"id":"office"}',
                     b'{"id":[],"events":[]}', b'{"id":"office","events":"finance"}',
                     b'{"id":"office","events":[42]}', b'{"id":"office","events":[null]}',
                     b'{"id":"office","events":["guest","prepare"]}'):
            with self.subTest(sample=body[:60]):
                self.error(400, body=body)

    def test_limits_valid_actions_to_64(self) -> None:
        body = {"id": "office", "events": ["query"] * 64}
        status, _, data = self.request(body=json.dumps(body).encode())
        self.assertEqual((status, json.loads(data)["actions"]), (200, []))
        body["events"].append("query")
        self.assertIn("64", self.error(400, body=json.dumps(body).encode()))

    def test_http_errors_leave_no_exception_details_or_request_logs(self) -> None:
        output = StringIO()
        with (redirect_stdout(output), redirect_stderr(output),
              patch("run.replay", side_effect=RuntimeError("private-marker"))):
            self.error(500)
            self.error(404, "GET", "/private-marker")
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(self.request()[0], 200)


if __name__ == "__main__":
    unittest.main()
