"""No network or provider invocation in the test suite."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cortex.store import Store
from examples import t3_lab


class T3TurnTests(unittest.TestCase):
    def test_only_the_expected_completion_is_eligible(self):
        # The real CLI is opt-in. These fixtures must never invoke it.
        for status, reply in (("failed", "unknown"), ("completed", "unexpected")):
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                response = SimpleNamespace(stdout=json.dumps(dict(status=status, reply=reply)))
                with (
                    patch.object(t3_lab, "record") as write,
                    patch.object(t3_lab.subprocess, "run", return_value=response) as send,
                ):
                    with self.assertRaises(ValueError):
                        t3_lab.exercise(root / "lab.db", root, "provider", "model")
                    self.assertEqual(send.call_args.kwargs["input"], t3_lab.PROMPT.encode())
                    self.assertNotIn(t3_lab.PROMPT, send.call_args.args[0])
                    write.assert_called_once_with(root / "lab.db", "user", t3_lab.PROMPT)
                with Store(root / "lab.db", readonly=True) as store:
                    self.assertFalse(store.search("sky", ["runner"], reply)["hits"])
