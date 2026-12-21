"""Invented hook events and files only. No client or profile needed."""

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from cortex import capture, host_hook, monitor, recipes
from cortex.store import Store

SCOPE = ("sky", "lab", "antigravity")


def final(step=2, text="meadowplanet", **extras):
    return dict(
        type="PLANNER_RESPONSE",
        source="MODEL",
        status="DONE",
        content=text,
        step_index=step,
        created_at=capture.now(),
        **extras,
    )


class NativeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.root = self.base / "private brain"
        self.work = self.base / "approved workspace"
        self.db = self.base / "memory.db"
        self.root.mkdir(mode=0o700)
        self.work.mkdir()
        self.store = Store(self.db)
        self.addCleanup(self.store.db.close)
        capture.enroll(self.store, *SCOPE)
        self.new_thread()

    def new_thread(self):
        self.thread = str(uuid4())
        self.file = self.root / self.thread / ".system_generated" / "logs" / "transcript.jsonl"
        self.file.parent.mkdir(parents=True)
        self.file.touch(mode=0o600)
        self.append(final(0, "olderreply"))
        self.common = dict(
            conversationId=self.thread,
            rootConversationId=self.thread,
            workspacePaths=[str(self.work)],
            transcriptPath=str(self.file),
        )
        self.pre = dict(
            hookEventName="PreInvocation",
            invocationNum=0,
            initialNumSteps=2,
            lastUserInput="orchardcanary",
        )
        self.stop = dict(
            hookEventName="Stop",
            terminationReason="NO_TOOL_CALL",
            fullyIdle=True,
            continuationActive=False,
        )

    def append(self, *rows):
        with self.file.open("ab") as f:
            for row in rows:
                f.write(json.dumps(row).encode() + b"\n")

    def send(self, event, **changes):
        data = json.dumps({**self.common, **event, **changes}).encode()
        return host_hook.run(self.db, *SCOPE, io.BytesIO(data), scope=(self.root, self.work))

    def messages(self):
        return [
            tuple(row)
            for row in self.store.db.execute("SELECT role,text FROM revisions ORDER BY id")
        ]

    def rearm(self):
        self.assertTrue(host_hook.run(self.db, *SCOPE, None, rearm=True))

    def test_recipe_requires_both_options(self):
        self.assertNotIn("Stop", recipes.recipe(self.db, *SCOPE)["cortex-workshop"])
        for paths in ((self.root, None), (None, self.work), (self.root, self.root)):
            with self.assertRaises(ValueError):
                recipes.recipe(self.db, *SCOPE, *paths)
        with self.assertRaises(ValueError):
            recipes.recipe(self.db, "sky", "lab", "codex", self.root, self.work)
        self.root.chmod(0o755)
        with self.assertRaises(ValueError):
            recipes.recipe(self.db, *SCOPE, self.root, self.work)

    def test_multiple_invocations_replays_and_repeated_visible_turns(self):
        for i in (2, 6):
            self.assertTrue(self.send(self.pre, initialNumSteps=i))
            self.append(
                final(i, "intermediate", tool_calls=[{"name": "fictional"}]),
                {"type": "TOOL", "step_index": i + 1, "content": "toolnoise"},
            )
            self.assertTrue(self.send(self.pre, initialNumSteps=i + 2, invocationNum=1))
            self.assertTrue(self.send(self.pre, initialNumSteps=i))
            self.assertTrue(self.send(self.stop, continuationActive=True))
            self.append(
                final(i + 2, model="example", input_tokens=4, output_tokens=2, cache_read_tokens=0)
            )
            self.assertTrue(self.send(self.stop))
            self.assertTrue(self.send(self.stop))
        self.assertEqual(
            self.messages(), [("user", "orchardcanary"), ("assistant", "meadowplanet")] * 2
        )
        data = "\n".join(self.store.db.iterdump())
        for word in (
            self.thread,
            str(self.work),
            str(self.root),
            "toolnoise",
            "intermediate",
            "olderreply",
        ):
            self.assertNotIn(word, data)

    def test_cross_scope_subagents_and_orphan_stops_never_open_a_file(self):
        with patch("cortex.antigravity.transcript", side_effect=AssertionError) as read:
            for change in (
                dict(rootConversationId=str(uuid4())),
                dict(rootConversationId=None),
                dict(workspacePaths=[str(self.base)]),
                dict(isSubagent=True),
                dict(hidden=True),
                dict(invocationNum=2),
            ):
                self.assertTrue(self.send(self.pre, **change))
            self.assertTrue(self.send(self.stop))
            read.assert_not_called()
        self.assertEqual(self.messages(), [])

    def test_extra_workspace_pauses_and_preserves_failed_hold(self):
        self.assertFalse(
            self.send(
                self.pre,
                workspacePaths=[str(self.work), str(self.base)],
                lastUserInput="/cortex temporary",
            )
        )
        self.rearm()
        self.assertTrue(self.send(self.pre))
        self.append(final())
        self.assertTrue(self.send(self.stop))
        self.assertEqual(self.messages(), [])
        self.assertEqual(capture.health(self.store, "sky", ["lab"])["feeds"][0]["held_threads"], 1)

    def test_new_file_and_delayed_user_step_must_match_first_prompt(self):
        for missing in (True, False):
            self.new_thread()
            if missing:
                self.file.rename(self.file.with_suffix(".previous"))
            self.assertTrue(self.send(self.pre, initialNumSteps=1))
            user = dict(
                type="USER_INPUT",
                source="USER",
                step_index=0,
                content="<USER_REQUEST>orchardcanary</USER_REQUEST>",
            )
            self.append(
                user,
                dict(final(1, media=[], error=""), created_at=capture.now().replace("Z", "+00:00")),
            )
            self.assertTrue(self.send(self.stop))
        self.assertEqual(
            self.messages(), [("user", "orchardcanary"), ("assistant", "meadowplanet")] * 2
        )

    def test_later_prompt_can_flush_before_or_after_the_step_count(self):
        for initial, index in ((2, 1), (4, 4)):
            self.assertTrue(self.send(self.pre, initialNumSteps=initial))
            self.append(
                dict(type="USER_INPUT", step_index=index, content="orchardcanary"), final(index + 1)
            )
            self.assertTrue(self.send(self.stop))
        self.assertEqual(len(self.messages()), 4)

    def test_new_file_without_matching_user_or_with_old_answer_pauses(self):
        for case in ("no prompt", "wrong prompt", "old reply"):
            self.new_thread()
            self.file.rename(self.file.with_suffix(".previous"))
            self.assertTrue(self.send(self.pre, initialNumSteps=1))
            if case != "no prompt":
                self.append(
                    dict(
                        type="USER_INPUT",
                        step_index=0,
                        content="other" if case == "wrong prompt" else "orchardcanary",
                    )
                )
            self.append(
                dict(
                    final(1),
                    created_at="2001-01-01T00:00:00Z" if case == "old reply" else capture.now(),
                )
            )
            self.assertFalse(self.send(self.stop))
            self.rearm()
        self.assertEqual({r for r, _ in self.messages()}, {"user"})

    def test_special_terminations_never_fabricate_replies(self):
        for i, reason in enumerate(
            ("TERMINAL_STEP_TYPE", "TERMINAL_CUSTOM_HOOK", "INJECTED_RESPONSE")
        ):
            self.assertTrue(self.send(self.pre, initialNumSteps=i + 2))
            self.append(final(i + 2))
            self.assertTrue(self.send(self.stop, terminationReason=reason))
        self.assertEqual({r for r, _ in self.messages()}, {"user"})

    def test_private_turns_need_no_file_or_placeholder_body(self):
        for i, text in enumerate(
            (
                "/cortex once hiddenword",
                "/cortex temporary",
                "hiddenword",
                "/cortex resume",
                "password=hiddenword",
            )
        ):
            with patch("cortex.antigravity.transcript", side_effect=AssertionError) as read:
                self.assertTrue(self.send(self.pre, lastUserInput=text, initialNumSteps=i + 2))
                self.assertTrue(self.send(self.stop))
                read.assert_not_called()
        self.assertEqual(self.messages(), [])
        self.assertNotIn("hiddenword", "\n".join(self.store.db.iterdump()))
        self.assertTrue(self.send(self.pre, initialNumSteps=8))
        self.append(final(8))
        self.assertTrue(self.send(self.stop))
        self.assertEqual(len(self.messages()), 2)

    def test_cancel_does_not_clear_once_or_import_partial_reply(self):
        self.assertTrue(self.send(self.pre, lastUserInput="/cortex once"))
        self.assertTrue(self.send(self.stop, terminationReason="USER_CANCELED"))
        self.assertTrue(self.send(self.pre, initialNumSteps=4))
        self.append(final(4))
        self.assertTrue(self.send(self.stop))
        self.assertEqual(self.messages(), [])

    def test_stop_can_wait_for_a_delayed_append_without_a_watcher(self):
        self.assertTrue(self.send(self.pre))

        def flush(_):
            self.append(final(thinking="invisible", truncated_fields=["thinking"], tool_calls=[]))

        with patch("cortex.antigravity.time.sleep", side_effect=flush) as sleeper:
            self.assertTrue(self.send(self.stop))
            sleeper.assert_called_once()
        self.assertEqual(self.messages()[-1], ("assistant", "meadowplanet"))
        self.assertNotIn("invisible", "\n".join(self.store.db.iterdump()))

    def test_uppercase_prompt_wrapper_preserves_privacy(self):
        self.assertTrue(
            self.send(self.pre, lastUserInput="<USER_REQUEST>/cortex once fictional</USER_REQUEST>")
        )
        self.append(final())
        self.assertTrue(self.send(self.stop))
        self.assertEqual(self.messages(), [])

    def test_unknown_or_truncated_reply_counts_a_gap_and_next_turn_works(self):
        for i, reply in enumerate(
            [
                final(2, analysis="hidden"),
                final(3, truncated_fields=["content"]),
                dict(final(4), source="OTHER"),
            ]
        ):
            self.assertTrue(self.send(self.pre, initialNumSteps=i + 2))
            self.append(reply)
            self.assertTrue(self.send(self.stop))
            self.assertTrue(self.send(self.stop))
        self.assertTrue(self.send(self.pre, initialNumSteps=5))
        self.append(final(5))
        self.assertTrue(self.send(self.stop))
        self.assertEqual([r for r, _ in self.messages()], ["user"] * 4 + ["assistant"])
        state = capture.health(self.store, "sky", ["lab"])["feeds"][0]
        self.assertEqual((state["missed_replies"], state["pending_replies"]), (3, 0))
        self.assertEqual(
            monitor.report(self.store, "sky", ["lab"])["sources"][0]["details"]["missed_replies"], 3
        )

    def test_explicit_rearm_after_malformed_stop_releases_pin_and_keeps_hold(self):
        self.assertTrue(self.send(self.pre, lastUserInput="/cortex temporary"))
        self.assertFalse(self.send(self.stop, lastUserInput="different"))
        self.rearm()
        self.assertTrue(self.send(self.pre, initialNumSteps=3))
        self.append(final(3))
        self.assertTrue(self.send(self.stop))
        self.assertEqual(self.messages(), [])
        self.assertTrue(self.send(self.pre, initialNumSteps=4, lastUserInput="/cortex resume"))
        self.assertTrue(self.send(self.stop))
        self.assertTrue(self.send(self.pre, initialNumSteps=5))
        self.append(final(5))
        self.assertTrue(self.send(self.stop))
        self.assertEqual(len(self.messages()), 2)

    def test_ambiguous_final_pauses_only_this_source(self):
        for rows in (
            [final(1)],
            [final(2), final(2)],
            [final(2), {"type": "TOOL", "step_index": 3}],
            [final(2, tool_calls=[{"name": "sample"}])],
            [dict(final(), status="RUNNING")],
            [{"type": "USER_INPUT", "step_index": 2}, final(3)],
            [None],
            [],
        ):
            with self.subTest(rows=rows):
                self.new_thread()
                self.assertTrue(self.send(self.pre))
                self.append(*rows)
                self.assertFalse(self.send(self.stop))
                self.assertTrue(host_hook.paused(self.db, *SCOPE[:2]))
                self.rearm()
        self.assertEqual({role for role, _ in self.messages()}, {"user"})

    def test_untrusted_path_or_overlapping_turn_pauses(self):
        for change in (
            dict(transcriptPath=str(self.base / "elsewhere.jsonl")),
            dict(conversationId="../escape"),
            dict(initialNumSteps=-1),
        ):
            self.assertFalse(self.send(self.pre, **change))
            self.rearm()
        self.assertTrue(self.send(self.pre))
        self.assertFalse(self.send(self.pre, initialNumSteps=3, lastUserInput="overlap"))
        self.assertEqual(self.messages(), [("user", "orchardcanary")])

    def test_replaced_rewritten_linked_or_incomplete_file_cannot_supply_reply(self):
        for case in ("swapped", "edited", "hardlink", "symlink", "partial", "directory"):
            with self.subTest(case=case):
                self.new_thread()
                self.assertTrue(self.send(self.pre))
                self.append(final())
                if case == "swapped":
                    old = self.file.rename(self.file.with_suffix(".old"))
                    self.file.write_bytes(old.read_bytes())
                if case == "edited":
                    self.file.write_bytes(
                        self.file.read_bytes().replace(b"olderreply", b"otherreply")
                    )
                if case == "hardlink":
                    os.link(self.file, self.file.with_suffix(".link"))
                if case == "symlink":
                    self.file.symlink_to(self.file.rename(self.file.with_suffix(".old")))
                if case == "directory":
                    parent = self.file.parent
                    parent.symlink_to(parent.rename(parent.with_name("moved")))
                if case == "partial":
                    with self.file.open("ab") as f:
                        f.write(b"{")
                self.assertFalse(self.send(self.stop))
                self.rearm()
        self.assertEqual({role for role, _ in self.messages()}, {"user"})
