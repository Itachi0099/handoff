"""Offline checks for the dashboard shell and static asset boundary."""

from html.parser import HTMLParser
from http.client import HTTPConnection
from pathlib import Path
import threading
import unittest

from handoff_app.webui import DashboardServer, Handler


class Shell(HTMLParser):
    def __init__(self):
        super().__init__()
        self.controls = []
        self.assets = set()
        self.ids = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if "id" in values:
            self.ids.append(values["id"])
        if tag in ("input", "select"):
            self.controls.append(values)
        if tag == "script" and "src" in values:
            self.assets.add(values["src"])
        if tag == "link" and values.get("rel") == "stylesheet":
            self.assets.add(values["href"])


class MissionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = DashboardServer(("127.0.0.1", 0), Handler)
        cls.addClassCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(server.shutdown)
        cls.address = server.server_address

    def get(self, path, expected=200):
        connection = HTTPConnection(*self.address, timeout=5)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            self.assertEqual(response.status, expected, path)
            return response.headers.get_content_type(), response.read()
        finally:
            connection.close()

    def setUp(self):
        self.shell = Shell()
        self.shell.feed(self.get("/")[1].decode())

    def test_shell_has_unique_ids_and_named_filters(self):
        self.assertEqual(len(set(self.shell.ids)), len(self.shell.ids))
        self.assertIn("search", self.shell.ids)
        self.assertIn("workspace-filter", self.shell.ids)
        for control in self.shell.controls:
            self.assertTrue(control.get("aria-label") or control.get("aria-labelledby"), control)

    def test_browser_modules_are_packaged_and_served(self):
        root = Path(__file__).resolve().parents[1]
        manifest = (root / "pyproject.toml").read_text()
        for name in ("mission.css", "graph.css", "graph.js", "commands.js"):
            with self.subTest(name=name):
                url = "/assets/" + name
                self.assertIn(url, self.shell.assets)
                self.assertIn('"web' + url + '"', manifest)
                mime, body = self.get(url)
                self.assertEqual(mime, "text/css" if name.endswith(".css") else "text/javascript")
                self.assertTrue(body.strip())
                self.assertEqual(body, (root / "web/assets" / name).read_bytes())

    def test_assets_cannot_expose_repository_files(self):
        for path in ("/assets/../index.html", "/assets/%2e%2e/pyproject.toml"):
            self.get(path, 404)
