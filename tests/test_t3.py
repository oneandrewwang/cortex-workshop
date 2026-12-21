"""No T3 installation, user account or network is used by these tests."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from cortex import capture, monitor, t3
from cortex.store import Store

TARGET = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
OTHER = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
SCOPE = ("sky", "studio")
TID = "mcp:fictional"
CLI = "/opt/t3"


def turn(n, prompt="question", reply="answer", *, thread=TID):
    run = f"run:thread:{quote(thread, safe='')}:ordinal:{n}"
    return [
        dict(runId=run, role="user", text=prompt),
        dict(runId=run, role="assistant", text=reply),
    ]


def summary(n=1, thread=TID, **changes):
    row = dict(
        threadId=thread,
        projectId=TARGET,
        status="completed",
        parentThreadId=None,
        relationshipToParent=None,
        createdAt="2099-01-01T00:00:00Z",
        latestRunId=turn(n, thread=thread)[0]["runId"],
        title="unwanted title",
    )
    return {**row, **changes}


def view(row, messages, **changes):
    thread = dict(row, archived=False, activeRunId=None)
    return dict(thread={**thread, **changes}, messages=messages, error=None)


class T3Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="project with spaces ")
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve() / "lab.db"
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        cli = patch.object(t3, "_cli")
        self.cli = cli.start()
        self.addCleanup(cli.stop)

    def enroll(self, *rows):
        self.cli.return_value = list(rows)
        return t3.enroll(self.store, *SCOPE, TARGET, CLI, include_existing=bool(rows))

    def sync(self, *steps):
        self.cli.side_effect = list(steps)
        return t3.sync(self.path, *SCOPE, TARGET, CLI)

    def texts(self):
        return [r[0] for r in self.store.db.execute("SELECT text FROM revisions ORDER BY id")]

    def test_enrollment_is_forward_only_immutable_and_idempotent(self):
        old = summary(createdAt="2020-01-01T00:00:00Z")
        self.enroll(old)
        self.assertTrue(self.enroll(summary(2))["existing"])
        self.assertEqual(self.cli.call_count, 1)
        self.assertEqual(self.sync([old])["accepted"], 0)
        new = summary(2, createdAt=old["createdAt"])
        result = self.sync([new], view(new, turn(1) + turn(2, "new", "done")))
        self.assertEqual(result["accepted"], 2)
        self.assertEqual(self.texts(), ["new", "done"])
        self.assertEqual(self.sync([new])["accepted"], 0)
        self.assertEqual(self.cli.call_args.args[1], "list")
        with self.assertRaises(ValueError):
            t3.sync(self.path, *SCOPE, OTHER, CLI)
        with self.assertRaises(ValueError):
            t3.enroll(self.store, *SCOPE, OTHER, CLI)
        dump = "".join(self.store.db.iterdump())
        for value in [TID, "run:thread", TARGET, "unwanted title", "question"]:
            self.assertNotIn(value, dump)

    def test_project_mismatch_fails_before_any_body_read(self):
        self.enroll()
        for value in (".", " ", TARGET.upper(), "folder", "--help"):
            with self.assertRaises(ValueError):
                t3.enroll(self.store, *SCOPE, value, CLI)
        self.cli.reset_mock()
        with self.assertRaises(ValueError):
            self.sync([summary(), summary(projectId=OTHER)])
        self.assertEqual(self.cli.call_count, 1)
        self.assertFalse(self.texts())
        state = monitor.report(self.store, "sky", ["studio"])
        self.assertIn("failed", state["sources"][0]["issues"])

    def test_no_implicit_inclusion_of_older_conversations(self):
        old = summary(createdAt="2020-01-01T00:00:00Z")
        self.cli.return_value = [old]
        self.assertEqual(t3.enroll(self.store, *SCOPE, TARGET, CLI)["pinned_threads"], 0)
        self.assertEqual(
            self.sync([{**old, "latestRunId": summary(2)["latestRunId"]}])["accepted"], 0
        )
        self.assertEqual(self.cli.call_args.args[1], "list")

    def test_skip_system_messages_and_retry_unfinished_final(self):
        self.enroll()
        row = summary()
        sysmsg = dict(role="system", text="hidden", runId=row["latestRunId"])
        self.assertEqual(self.sync([row], view(row, [sysmsg]))["errors"], 0)
        row = summary(2)
        partial = [sysmsg, dict(role="system", text="internal"), turn(2)[0]]
        self.assertEqual(self.sync([row], view(row, partial))["pending"], 1)
        self.assertFalse(self.texts())
        self.assertEqual(self.sync([row], view(row, [*partial, turn(2)[1]]))["accepted"], 2)
        self.assertEqual(self.texts(), ["question", "answer"])

    def test_oversized_turn_preserves_privacy(self):
        self.enroll()
        row = summary(3)
        with patch.object(t3, "MAX_TEXT_BYTES", 64):
            self.sync(
                [row],
                view(
                    row,
                    turn(1, "probe", "a" * 65) + turn(2, "/cortex temporary", "ignore") + turn(3),
                ),
            )
        self.assertFalse(self.texts())
        self.assertEqual(
            capture.health(self.store, "sky", ["studio"])["feeds"][0]["held_threads"], 1
        )

    def test_show_cannot_change_the_enrolled_scope(self):
        self.enroll()
        row = summary()
        for changes in (
            dict(threadId="other"),
            dict(projectId=OTHER),
            dict(parentThreadId="parent"),
            dict(archived=True),
        ):
            self.assertEqual(self.sync([row], view(row, turn(1), **changes))["errors"], 1)
        self.assertFalse(self.texts())
        self.assertEqual(self.sync([row], view(row, turn(1)))["accepted"], 2)

    def test_skip_preexisting_unlisted_and_child_threads(self):
        self.enroll()
        self.cli.reset_mock()
        self.sync(
            [
                summary(createdAt="2020-01-01T00:00:00Z"),
                summary(parentThreadId="p"),
                summary(relationshipToParent="subagent"),
                summary(delegatedFrom="other"),
            ]
        )
        self.assertEqual(self.cli.call_count, 1)

    def test_run_origin_blocks_inherited_and_system_messages(self):
        self.enroll()
        row = summary()
        messages = turn(9, "inherited", "discard", thread="parent")
        messages += [dict(role="system", runId=None, text="hidden")]
        user, final = turn(1)
        messages += [user, {**final, "text": "progress"}, final]
        self.assertEqual(self.sync([row], view(row, messages))["accepted"], 2)
        self.assertEqual(self.texts(), ["question", "answer"])

    def test_never_capture_a_stream_or_race_between_list_and_show(self):
        self.enroll()
        row = summary()
        self.assertEqual(self.sync([summary(status="running")])["pending"], 1)
        self.assertEqual(self.sync([row], view(row, turn(1), activeRunId="live"))["pending"], 1)
        self.assertEqual(self.sync([row], view(summary(2), turn(2)))["pending"], 1)
        self.assertFalse(self.texts())
        self.assertEqual(self.sync([row], view(row, turn(1)))["accepted"], 2)

    def test_grow_the_tail_until_we_find_the_anchor(self):
        self.enroll(summary())
        messages = [m for i in range(1, 11) for m in turn(i)]
        row = summary(10)
        self.assertEqual(
            self.sync([row], view(row, messages[-16:]), view(row, messages))["accepted"], 18
        )
        self.assertEqual(self.texts(), ["question", "answer"] * 9)
        self.assertEqual(self.sync([row])["accepted"], 0)

    def test_hold_and_resume_across_downtime(self):
        self.enroll()
        messages = (
            turn(1, "/cortex once\nprotected", "sensitive")
            + turn(2, "open", "unlocked")
            + turn(3, "/cortex temporary", "hidden")
            + turn(4, "private", "confidential")
            + turn(5, "/cortex resume", "resumed")
            + turn(6, "archive@example.invalid", "restricted")
            + turn(7, "green", "blue")
        )
        row = summary(7)
        result = self.sync([row], view(row, messages))
        self.assertEqual(self.texts(), ["open", "unlocked", "resumed", "green", "blue"])
        self.assertEqual(result["skipped"], 9)
        self.assertNotIn("sensitive", "".join(self.store.db.iterdump()))

    def test_checkpoint_and_text_roll_back_together(self):
        self.enroll()
        self.store.db.execute("""CREATE TRIGGER fail BEFORE INSERT ON t3_threads
                              BEGIN SELECT RAISE(ABORT,'fail'); END""")
        row = summary()
        self.assertEqual(self.sync([row], view(row, turn(1)))["errors"], 1)
        self.assertFalse(self.texts())
        self.store.db.execute("DROP TRIGGER fail")
        self.assertEqual(self.sync([row], view(row, turn(1)))["accepted"], 2)

    def test_missing_cursor_requires_explicit_repin_and_resume(self):
        self.enroll(summary())
        row = summary(3)
        self.assertEqual(self.sync([row], view(row, turn(3)))["errors"], 1)
        self.assertFalse(self.texts())
        self.cli.side_effect = [[row]]
        self.assertTrue(t3.repin(self.path, *SCOPE, TARGET, CLI, TID)["held"])
        self.assertEqual(
            capture.health(self.store, "sky", ["studio"])["feeds"][0]["held_threads"], 1
        )
        next_row = summary(6)
        messages = (
            turn(3)
            + turn(4, "should skip", "also skip")
            + turn(5, "/cortex resume", "ok")
            + turn(6)
        )
        self.sync([next_row], view(next_row, messages))
        self.assertEqual(self.texts(), ["ok", "question", "answer"])

    def test_recipe_uses_one_scoped_completion_hook(self):
        for host in ("antigravity", "claude", "codex", "gemini"):
            recipe = t3.recipe(self.path, *SCOPE, TARGET, CLI, host)
            if host == "antigravity":
                cmd = recipe["cortex-workshop"]["Stop"][0]["command"]
            else:
                cmd = recipe["hooks"][t3.HOSTS[host]][0]["hooks"][0]["command"]
            self.assertEqual(shlex.split(cmd)[1:], [str(self.path), *SCOPE, TARGET, CLI, host])
            self.assertTrue(os.access(shlex.split(cmd)[0], os.X_OK))

    def test_maintenance_does_not_send_or_read_beyond_its_source(self):
        self.enroll()
        bin_dir = self.path.parent / "commands"
        bin_dir.mkdir()
        script = bin_dir / "t3"
        row = summary()
        # The fake host only supports the two read operations.
        script.write_text(
            '#!/bin/sh\ncase "$2" in\n'
            + "list) echo '"
            + json.dumps([row])
            + "' ;;\n"
            + "show) echo '"
            + json.dumps(view(row, turn(1)))
            + "' ;;\n"
            + "*) exit 1 ;;\nesac\n"
        )
        script.chmod(0o700)
        base = [
            sys.executable,
            "-m",
            "cortex",
            "--db",
            str(self.path),
            "maintain",
            "--project",
            "sky",
            "--source",
            "studio",
            "--once",
            "--t3",
        ]
        env = {**os.environ, "PATH": str(bin_dir)}
        bad = subprocess.run([*base, "other", TARGET], env=env, capture_output=True)
        self.assertNotEqual(bad.returncode, 0)
        self.assertFalse(self.texts())
        good = subprocess.check_output([*base, "studio", TARGET], env=env)
        self.assertEqual(json.loads(good)["t3"]["studio"]["accepted"], 2)
        self.assertNotIn(b"question", good)
        self.assertEqual(self.texts(), ["question", "answer"])
