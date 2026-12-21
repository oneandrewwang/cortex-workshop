"""Test the optional dependency downloader without contacting a server."""

import hashlib
import io
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from examples import fetch


class DownloadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.target = Path(temp.name) / "new folder"

    @staticmethod
    def write(command, check):
        Path(command[-1]).write_bytes(b"wrong file")

    def test_mismatch_publishes_nothing(self):
        with patch("subprocess.run", side_effect=self.write):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                fetch.fetch("e5", self.target)
        self.assertFalse(self.target.exists())

    def test_existing_folder_is_never_overwritten(self):
        self.target.mkdir()
        with patch("subprocess.run") as curl:
            with self.assertRaisesRegex(ValueError, "already exists"):
                fetch.fetch("potion", self.target)
            curl.assert_not_called()

    def test_only_the_verified_binary_is_copied(self):
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as bundle:
            for name in ("qdrant", "unused"):
                info = tarfile.TarInfo(name)
                info.size = 4
                bundle.addfile(info, io.BytesIO(b"test"))

        def download(command, check):
            Path(command[-1]).write_bytes(data.getvalue())

        with (
            patch("subprocess.run", side_effect=download),
            patch.object(fetch, "native_target", return_value="demo"),
            patch.dict(fetch.QDRANT, {"demo": hashlib.sha256(data.getvalue()).hexdigest()}),
            patch("builtins.print"),
        ):
            fetch.fetch("qdrant", self.target)
        binary = self.target / "qdrant"
        self.assertEqual(list(self.target.iterdir()), [binary])
        self.assertEqual(binary.read_bytes(), b"test")
        self.assertEqual(binary.stat().st_mode & 0o777, 0o700)

    def test_linux_targets_do_not_require_a_host_glibc_upgrade(self):
        with patch("platform.system", return_value="Linux"):
            for machine, target in [("arm64", "aarch64"), ("x86_64", "x86_64")]:
                with patch("platform.machine", return_value=machine):
                    self.assertEqual(fetch.native_target(), target + "-unknown-linux-musl")

    def test_unsupported_platform_does_not_download(self):
        with patch("platform.machine", return_value="unknown"), patch("subprocess.run") as curl:
            with self.assertRaisesRegex(ValueError, "platform"):
                fetch.fetch("qdrant", self.target)
            curl.assert_not_called()
