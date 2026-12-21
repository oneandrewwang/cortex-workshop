"""Synthetic contract tests for the OpenClaw generic hook example."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HANDLER = ROOT / "examples" / "openclaw" / "handler.js"


@unittest.skipUnless(shutil.which("node"), "Node required for the OpenClaw example")
class OpenClawHookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="cortex-openclaw-")
        root = Path(self.tmp.name)
        self.capture = root / "capture.json"
        self.host = root / "hook.sh"
        self.host.write_text(
            "#!/bin/sh\n"
            'printf \'%s\' "$1|$2|$3|$4|" > "$CORTEX_CAPTURE"\n'
            'cat >> "$CORTEX_CAPTURE"\n'
        )
        self.host.chmod(self.host.stat().st_mode | stat.S_IXUSR)
        self.env = {
            **os.environ,
            "CORTEX_ALLOW_CHANNEL": "channel-demo",
            "CORTEX_ALLOW_ACCOUNT": "account-demo",
            "CORTEX_ALLOW_CONVERSATION": "conversation-demo",
            "CORTEX_DATA_DB": str(root / "cortex-data" / "sky.db"),
            "CORTEX_PROJECT": "sky",
            "CORTEX_HOOK_PATH": str(self.host),
            "CORTEX_CAPTURE": str(self.capture),
        }

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def invoke(
        self, event: dict, *, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        runner = (
            "const {default: handler} = await import(process.argv[1]); "
            "await handler(JSON.parse(process.argv[2]));"
        )
        return subprocess.run(
            ["node", "--input-type=module", "-e", runner, str(HANDLER), json.dumps(event)],
            cwd=ROOT,
            env=env or self.env,
            text=True,
            capture_output=True,
            check=False,
        )

    def received(self, **context: object) -> dict:
        return {
            "type": "message",
            "action": "received",
            "context": {
                "channelId": "channel-demo",
                "accountId": "account-demo",
                "conversationId": "conversation-demo",
                "messageId": "message-1",
                "content": "A synthetic inbound note.",
                "timestamp": "2025-04-03T09:01:02.789Z",
                **context,
            },
        }

    def test_allowlisted_received_and_successful_sent_are_minimal_records(self) -> None:
        result = self.invoke(self.received())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("A synthetic inbound note.", result.stdout + result.stderr)
        raw = self.capture.read_text()
        args, payload = raw.split("|", 4)[0:4], raw.split("|", 4)[4]
        self.assertEqual(
            args, [str(Path(self.env["CORTEX_DATA_DB"])), "sky", "assistant", "generic"]
        )
        record = json.loads(payload)
        self.assertEqual(set(record), {"thread", "role", "text", "key", "at"})
        self.assertEqual(record["role"], "user")
        self.assertEqual(record["at"], "2025-04-03T09:01:02Z")

        self.capture.unlink()
        sent = self.received(
            success=True, content="A synthetic outbound reply.", messageId="message-2"
        )
        sent["action"] = "sent"
        result = self.invoke(sent)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.capture.read_text().split("|", 4)[4])["role"], "assistant")

    def test_real_launcher_delivers_both_roles_once(self):
        # The payload test above can't catch a broken executable or an adapter
        # the Python launcher refuses. Exercise all the way to searchable evidence.
        from cortex import capture
        from cortex.store import Store

        db = Path(self.env["CORTEX_DATA_DB"]).resolve()
        db.parent.mkdir(mode=0o700)
        checkout = db.parent.parent / "workshop with spaces"
        (checkout / "examples").mkdir(parents=True)
        (checkout / ".venv" / "bin").mkdir(parents=True)
        (checkout / ".venv" / "bin" / "python").symlink_to(sys.executable)
        (checkout / "cortex").symlink_to(ROOT / "cortex", target_is_directory=True)
        launcher = checkout / "examples" / "hook.sh"
        shutil.copy2(ROOT / "examples" / "hook.sh", launcher)
        env = dict(self.env, CORTEX_HOOK_PATH=str(launcher), CORTEX_DATA_DB=str(db))
        with Store(db) as store:
            capture.enroll(store, "sky", "assistant", "generic", "2025-01-01T00:00:00Z")
        inbound = self.received()
        outbound = self.received(
            success=True, content="A synthetic outbound reply.", messageId="message-2"
        )
        outbound["action"] = "sent"
        for event in (inbound, inbound, outbound):
            result = self.invoke(event, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout + result.stderr, "")
        with Store(db, readonly=True) as store:
            counts = capture.health(store, "sky", ["assistant"])["feeds"][0]
            self.assertEqual((counts["accepted"], counts["retries"]), (2, 1))
            hits = store.search("sky", ["assistant"], "synthetic")["hits"]
            self.assertEqual({h["role"] for h in hits}, {"user", "assistant"})
            for hit in hits:
                exact = store.evidence("sky", ["assistant"], hit["event_id"], hit["revision"])
                self.assertEqual(hit["text"], exact["text"])

    def test_wrong_scope_groups_failed_sends_and_missing_ids_are_skipped(self) -> None:
        rejected = [
            self.received(conversationId="other-conversation"),
            self.received(isGroup=True),
            self.received(groupId="group-demo"),
            self.received(channelId="other-channel"),
            self.received(accountId="other-account"),
            self.received(messageId=None),
        ]
        failed = self.received(success=False)
        failed["action"] = "sent"
        rejected.append(failed)
        for event in rejected:
            result = self.invoke(event)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.capture.exists())

    def test_missing_operator_allowlist_skips_without_running_host(self) -> None:
        env = dict(self.env)
        del env["CORTEX_ALLOW_CONVERSATION"]
        result = self.invoke(self.received(), env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.capture.exists())


if __name__ == "__main__":
    unittest.main()
