"""Exercise real loopback requests with synthetic messages and an ephemeral key."""

import http.client
import json
import secrets
import tempfile
import threading
import unittest
from pathlib import Path

from cortex import history
from cortex.records import identify, read_batch
from cortex.search_server import ASSETS, PAGE, make_server
from cortex.store import Store

EXAMPLES = Path(__file__).parents[1] / "examples"


class SearchServerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "current.db"
        self.archive = Path(tmp.name) / "archive.db"
        with (EXAMPLES / "sky.jsonl").open("rb") as stream:
            self.messages = read_batch(stream)
        base = self.messages[0]
        self.tail = [
            {**base, "key": f"m{n}", "text": f"Extra {n}", "at": "2025-04-03T11:02:03Z"}
            for n in range(PAGE)
        ]
        with Store(self.db) as store:
            store.ingest(self.messages + self.tail + [{**base, "project": "garden"}])
        history.import_file(
            self.archive,
            EXAMPLES / "history.jsonl",
            project="sky",
            source="planner",
            format_name="records",
        )
        self.key = secrets.token_urlsafe()
        self.server = make_server(self.db, "sky", ["planner"], archive=self.archive, key=self.key)
        thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, path, body=None, status=200, **headers):
        http_client = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        try:
            http_client.request(
                "GET" if body is None else "POST",
                path,
                None if body is None else json.dumps(body),
                {
                    "Authorization": "Bearer " + self.key,
                    "Content-Type": "application/json",
                    **headers,
                },
            )
            reply = http_client.getresponse()
            data = reply.read()
            self.assertEqual(reply.status, status, data[:100])
            self.assertEqual(reply.getheader("Cache-Control"), "no-store")
            self.assertIn("frame-ancestors 'none'", reply.getheader("Content-Security-Policy"))
            self.assertIsNone(reply.getheader("Access-Control-Allow-Origin"))
            return json.loads(data) if body is not None else data
        finally:
            http_client.close()

    def test_assets_auth_origin_and_fixed_scope(self):
        for path in ASSETS:
            asset = self.call(path)
            self.assertTrue(asset)
            self.assertNotIn(self.key.encode(), asset)
        for path in ("/api/status", "/api/search", "/api/thread", "/api/monitor"):
            self.call(path, {}, 401, Authorization="")
            self.call(path, {}, 401, Host="invalid.example")
            self.call(path, {}, 401, Origin="https://invalid.example")
        self.call("/../store.py", status=404)
        self.call("/api/search?query=dome", status=404)
        self.call("/api/search", {"query": "rain", "source": "builder"}, 400)
        self.call("/api/search", {"query": "rain", "history": "false"}, 400)
        self.call("/api/search", {"query": "a" * 20000}, 400)
        self.assertEqual(len(self.call("/api/status", {})["sources"]), 1)
        report = self.call("/api/monitor", {})
        self.assertNotIn("observatory", str(report))
        self.assertEqual(report["sources"][0]["source"], "planner")

    def test_archive_is_separate_and_citations_have_provenance(self):
        self.assertEqual(self.call("/api/search", {"query": "brass"})["hits"], [])
        hit = self.call("/api/search", {"query": "brass", "history": True})["hits"][0]
        request = {key: hit[key] for key in ("event_id", "revision")}
        self.call("/api/thread", request, 404)
        result = self.call("/api/thread", {**request, "history": True})
        self.assertEqual(result["messages"][0]["provenance"], hit["provenance"])
        self.assertNotIn(str(self.archive.parent), str(result))
        with history.Archive(self.archive) as archive:
            archive.withdraw(**request)
        self.call("/api/thread", {**request, "history": True}, 404)

    def test_paging_exact_anchor_and_stale_revision(self):
        def request(row):
            event, revision = identify(row)
            return {"event_id": event, "revision": revision}

        self.call("/api/thread", request(self.messages[4]), 404)
        self.call("/api/thread", request({**self.messages[0], "project": "garden"}), 404)
        anchor = request(self.tail[-1])
        self.call("/api/thread", {**anchor, "offset": -1}, 400)
        last = self.call("/api/thread", anchor)
        self.assertEqual(last["messages"][-1]["event_id"], last["anchor"])
        self.assertEqual((last["previous"], last["next"], last["total"]), (0, None, PAGE + 4))
        first = self.call("/api/thread", {**anchor, "offset": 0})
        self.assertEqual(first["next"], PAGE)
        with Store(self.db) as writer:
            writer.revise(*identify(self.tail[-1]), {**self.tail[-1], "text": "Corrected"})
        self.call("/api/thread", anchor, 404)
