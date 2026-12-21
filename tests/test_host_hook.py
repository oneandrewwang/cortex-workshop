"""Run the recipe's host-side command on synthetic callbacks."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from cortex import capture, host_hook, monitor
from cortex.store import Store


class HostTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name).resolve() / "sky.db"
        self.store = Store(self.db)
        self.addCleanup(self.store.db.close)
        for adapter in ("claude", "gemini", "cursor", "codex", "antigravity"):
            capture.enroll(self.store, "sky", adapter, adapter, "2025-01-01T00:00:00Z")

    def send(self, adapter, *, rearm=False, text="lantern"):
        command = [sys.executable, "-m", "cortex.host_hook"]
        if rearm:
            command.append("--rearm")
        result = subprocess.run(
            [*command, self.db, "sky", adapter, adapter],
            check=True,
            input=json.dumps(
                dict(session_id="dome", hook_event_name="UserPromptSubmit", prompt=text)
            ),
            capture_output=True,
            text=True,
        )
        self.assertFalse(result.stderr)
        return result.stdout

    def test_failed_privacy_command_pauses_host_without_blocking_agent(self):
        self.store.db.execute("BEGIN IMMEDIATE")
        try:
            self.assertEqual(self.send("claude", text="/cortex hold"), "")
        finally:
            self.store.db.rollback()
        self.assertEqual(self.send("claude", text="never store this"), "")
        state = monitor.report(self.store, "sky", ["claude"])
        self.assertEqual(state["status"], "critical")
        self.assertIn("hook_paused", state["sources"][0]["issues"])
        self.assertTrue(capture.health(self.store, "sky", ["claude"])["feeds"][0]["hook_paused"])
        self.assertEqual(host_hook.marker(self.db, "sky", "claude").read_bytes(), b"1")
        self.assertFalse(self.store.search("sky", ["claude"], "never")["hits"])
        self.assertEqual(self.send("claude", rearm=True), "")
        self.assertEqual(self.send("claude"), "")
        self.assertTrue(self.store.search("sky", ["claude"], "lantern")["hits"])
        self.assertFalse(host_hook.paused(self.db, "sky", "claude"))

    def test_custom_writer_observes_failure_until_operator_rearms(self):
        capture.enroll(self.store, "sky", "custom", "generic", "2025-01-01T00:00:00Z")
        cmd = [sys.executable, "-m", "cortex.host_hook"]
        scope = [self.db, "sky", "custom", "generic"]
        event = dict(
            thread="dome", key="item", role="user", text="zenith", at="2025-01-02T00:00:00Z"
        )

        def invoke(value):
            return subprocess.run(
                [*cmd, *scope], input=json.dumps(value), capture_output=True, text=True
            )

        for value in ({"unexpected": "never print this"}, event):
            result = invoke(value)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout + result.stderr, "")
        self.assertFalse(self.store.search("sky", ["custom"], "zenith")["hits"])
        subprocess.run([*cmd, "--rearm", *scope], check=True)
        self.assertEqual(invoke(event).returncode, 0)
        self.assertTrue(self.store.search("sky", ["custom"], "zenith")["hits"])

    def test_host_output_never_contains_the_message(self):
        self.assertEqual(self.send("codex"), "")
        self.assertEqual(self.send("claude"), "")
        self.assertEqual(json.loads(self.send("gemini")), {})
        self.assertEqual(json.loads(self.send("antigravity")), {})
        self.assertEqual(json.loads(self.send("cursor")), {"continue": True})
