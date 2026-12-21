"""The diagnostic should detect one-sided, duplicated or misattributed captures."""

import io
import json
import tempfile
import unittest
from pathlib import Path

from cortex import capture, host_hook
from cortex.store import Store
from examples.native import challenge, verify


class NativeVerificationTests(unittest.TestCase):
    code = "a" * 10

    def setUp(self):
        lab = tempfile.TemporaryDirectory()
        self.addCleanup(lab.cleanup)
        self.db = Path(lab.name).resolve() / "demo.db"
        with Store(self.db) as store:
            capture.enroll(store, "sky", "writer", "claude")
        _, self.prompt, self.answer = challenge(self.code)

    def send(self, kind, **extra):
        data = dict(
            session_id="fictional", prompt_id="first", agent_type="teacher", hook_event_name=kind
        )
        if kind == "UserPromptSubmit":
            data["prompt"] = self.prompt
        else:
            data["last_assistant_message"] = self.answer
        stream = io.BytesIO(json.dumps({**data, **extra}).encode())
        self.assertTrue(host_hook.run(self.db, "sky", "writer", "claude", stream))

    def check(self):
        verify(self.db, "sky", "writer", self.code)

    def test_codex_continuations_preserve_privacy_and_later_turns(self):
        with Store(self.db) as store:
            capture.enroll(store, "sky", "daily", "codex")

        def send(turn, role, text, continued=False):
            payload = dict(session_id="example", turn_id=turn)
            if role == "user":
                payload.update(hook_event_name="UserPromptSubmit", prompt=text)
            else:
                payload.update(
                    hook_event_name="Stop", last_assistant_message=text, stop_hook_active=continued
                )
            stream = io.BytesIO(json.dumps(payload).encode())
            self.assertTrue(host_hook.run(self.db, "sky", "daily", "codex", stream))

        for turn, text in (("a", "/cortex once"), ("b", "visible")):
            send(turn, "user", text)
            send(turn, "assistant", "first " + turn)
            for _ in range(2):
                send(turn, "assistant", "continued " + turn, True)
        send("c", "user", "after")
        with Store(self.db, readonly=True) as store:
            rows = store.db.execute("SELECT text FROM revisions ORDER BY id")
            self.assertEqual([r[0] for r in rows], ["visible", "first b", "continued b", "after"])
            self.assertFalse(host_hook.paused(self.db, "sky", "daily"))

    def test_top_level_named_session_both_roles_and_independent_retries(self):
        for event in ("UserPromptSubmit", "Stop"):
            self.send(event, agent_id="child", prompt_id="child")
            self.send(event)
        self.send("UserPromptSubmit")
        self.send("Stop")
        self.check()
        with Store(self.db, readonly=True) as store:
            state = capture.health(store, "sky", ["writer"])["feeds"][0]
            self.assertEqual((state["accepted"], state["retries"]), (2, 2))
        self.send("Stop", prompt_id="duplicate")
        with self.assertRaises(ValueError):
            self.check()

    def test_one_side_or_different_conversations_is_not_a_pass(self):
        self.send("UserPromptSubmit")
        with self.assertRaises(ValueError):
            self.check()
        self.send("Stop", session_id="different")
        with self.assertRaises(ValueError):
            self.check()

    def test_answer_must_be_exact_and_cannot_be_echoed_in_prompt(self):
        self.assertNotIn(self.answer, self.prompt)
        self.send("UserPromptSubmit")
        self.send("Stop", last_assistant_message=self.answer + " plus an explanation")
        with self.assertRaises(ValueError):
            self.check()

    def test_each_repeated_prompt_with_its_own_id_survives(self):
        for turn in ("one", "two"):
            self.send("UserPromptSubmit", prompt_id=turn)
            self.send("Stop", prompt_id=turn)
        with Store(self.db, readonly=True) as store:
            self.assertEqual(store.db.execute("SELECT count(*) FROM revisions").fetchone()[0], 4)

    def test_explicit_stop_continuation_preserves_both_visible_answers(self):
        self.send("UserPromptSubmit")
        self.send("Stop")
        for _ in range(2):
            self.send("Stop", stop_hook_active=True, last_assistant_message="further detail")
        with Store(self.db, readonly=True) as store:
            rows = store.db.execute("SELECT text FROM revisions WHERE role='assistant' ORDER BY id")
            self.assertEqual([row[0] for row in rows], [self.answer, "further detail"])

    def test_stop_continuation_without_accepted_first_answer_is_private(self):
        self.send("UserPromptSubmit", prompt="/cortex once")
        self.send("Stop")
        self.send("Stop", stop_hook_active=True, last_assistant_message="never save")
        self.send("Stop", stop_hook_active=True, prompt_id="orphan")
        self.send("Stop", stop_hook_active=True, prompt_id=None)
        with Store(self.db, readonly=True) as store:
            self.assertEqual(store.db.execute("SELECT count(*) FROM revisions").fetchone()[0], 0)

    def test_hidden_or_subagent_tag_remains_excluded(self):
        for change in (
            dict(agent_id="child"),
            dict(hidden=True),
            dict(isSubagent=True),
            dict(subagent_type="helper"),
        ):
            self.send("UserPromptSubmit", **change)
            self.send("Stop", **change)
        with Store(self.db, readonly=True) as store:
            self.assertEqual(store.db.execute("SELECT count(*) FROM revisions").fetchone()[0], 0)
