import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from lib.build import BUILD_FATAL, BUILD_SUCCESS
from lib.tools import download as download_module
from lib.tools.download import download_file, filename_from_url


class FilenameTests(unittest.TestCase):
    def test_last_component(self):
        self.assertEqual(
            filename_from_url("https://example.com/a/b/file.zip?x=1"), "file.zip"
        )
        self.assertEqual(filename_from_url("https://example.com/a%20b.tgz"), "a b.tgz")

    def test_invalid(self):
        with self.assertRaises(ValueError):
            filename_from_url("https://example.com/")


class FakeDownloader:
    name = "fake"
    path = "/fake"

    def __init__(self, content: bytes = b"payload") -> None:
        self.content = content

    def download(self, url: str, dest: str) -> subprocess.CompletedProcess[str]:
        with open(dest, "wb") as handle:
            handle.write(self.content)
        return subprocess.CompletedProcess([url], 0, "", "")


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.dest = os.path.join(self.tmp, "sub", "file.bin")

    def test_rejects_non_http(self):
        result = download_file("file:///etc/passwd", self.dest)
        self.assertEqual(result.result, BUILD_FATAL)

    def test_missing_downloader(self):
        with mock.patch.object(download_module, "find_downloader", return_value=None):
            result = download_file("https://example.com/x", self.dest)
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("no downloader", result.fail_msg)

    def test_success_and_atomic_name(self):
        fake = FakeDownloader()
        with mock.patch.object(download_module, "find_downloader", return_value=fake):
            result = download_file("https://example.com/x", self.dest)
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        with open(self.dest, "rb") as handle:
            self.assertEqual(handle.read(), b"payload")
        self.assertFalse(os.path.exists(self.dest + ".partial"))

    def test_sha256_mismatch_is_recoverable(self):
        fake = FakeDownloader()
        with mock.patch.object(download_module, "find_downloader", return_value=fake):
            result = download_file(
                "https://example.com/x", self.dest, sha256="0" * 64
            )
        self.assertEqual(result.result, 1)
        self.assertIn("sha256 mismatch", result.fail_msg)
        self.assertFalse(os.path.exists(self.dest))

    def test_sha256_match(self):
        content = b"payload"
        digest = hashlib.sha256(content).hexdigest()
        with mock.patch.object(
            download_module, "find_downloader", return_value=FakeDownloader(content)
        ):
            result = download_file(
                "https://example.com/x", self.dest, sha256=digest
            )
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)


if __name__ == "__main__":
    unittest.main()
