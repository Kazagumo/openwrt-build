import io
import os
import shutil
import tarfile
import tempfile
import unittest
import zipfile

from lib.build import BUILD_FATAL, BUILD_SUCCESS
from lib.tools.archive import archive_kind, extract_archive


def make_zip(path: str, files: dict[str, str]) -> None:
    with zipfile.ZipFile(path, "w") as bundle:
        for name, content in files.items():
            bundle.writestr(name, content)


def make_tar(path: str, mode: str, files: dict[str, str]) -> None:
    with tarfile.open(path, mode) as bundle:
        for name, content in files.items():
            data = content.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            bundle.addfile(info, io.BytesIO(data))


class ArchiveKindTests(unittest.TestCase):
    def test_supported_suffixes(self):
        cases = {
            "a.zip": "zip",
            "a.tar": "tar",
            "a.tar.gz": "tar.gz",
            "a.tar.xz": "tar.xz",
            "a.tgz": "tar.gz",
            "a.txz": "tar.xz",
            "A.TAR.GZ": "tar.gz",
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(archive_kind(name), expected)

    def test_unknown_suffix(self):
        with self.assertRaises(ValueError):
            archive_kind("a.rar")


class ExtractArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.dest = os.path.join(self.tmp, "dest")

    def _extract(self, name: str, writer):
        archive = os.path.join(self.tmp, name)
        writer(archive)
        return archive, extract_archive(archive, self.dest)

    def test_zip(self):
        _, result = self._extract(
            "a.zip",
            lambda path: make_zip(
                path, {"hello.txt": "hello", "sub/nested.txt": "nested"}
            ),
        )
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        with open(
            os.path.join(self.dest, "hello.txt"), encoding="utf-8"
        ) as handle:
            self.assertEqual(handle.read(), "hello")
        self.assertTrue(
            os.path.isfile(os.path.join(self.dest, "sub", "nested.txt"))
        )

    def test_tar(self):
        for name, mode, kind in (
            ("a.tar", "w", "tar"),
            ("a.tar.gz", "w:gz", "tar.gz"),
            ("a.tar.xz", "w:xz", "tar.xz"),
        ):
            with self.subTest(name=name):
                shutil.rmtree(self.dest, ignore_errors=True)
                _, result = self._extract(
                    name,
                    lambda path, mode=mode: make_tar(
                        path, mode, {"hello.txt": "hello"}
                    ),
                )
                self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
                target = os.path.join(self.dest, "hello.txt")
                self.assertTrue(os.path.isfile(target))
                with open(target, encoding="utf-8") as handle:
                    self.assertEqual(handle.read(), "hello")

    def test_merges_into_existing_destination(self):
        os.makedirs(self.dest)
        with open(os.path.join(self.dest, "keep.txt"), "w", encoding="utf-8") as handle:
            handle.write("keep")
        _, result = self._extract(
            "a.zip", lambda path: make_zip(path, {"new.txt": "new"})
        )
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertTrue(os.path.isfile(os.path.join(self.dest, "keep.txt")))
        self.assertTrue(os.path.isfile(os.path.join(self.dest, "new.txt")))

    def test_zip_path_traversal_is_fatal(self):
        archive, result = self._extract(
            "evil.zip", lambda path: make_zip(path, {"../evil.txt": "evil"})
        )
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("unsafe", result.fail_msg)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "evil.txt")))

    def test_tar_path_traversal_is_fatal(self):
        _, result = self._extract(
            "evil.tar", lambda path: make_tar(path, "w", {"../evil.txt": "evil"})
        )
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("unsafe", result.fail_msg)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "evil.txt")))

    def test_absolute_symlink_is_fatal(self):
        def writer(path: str) -> None:
            with tarfile.open(path, "w") as bundle:
                info = tarfile.TarInfo("link")
                info.type = tarfile.SYMTYPE
                info.linkname = "/etc/passwd"
                bundle.addfile(info)

        _, result = self._extract("link.tar", writer)
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("unsafe", result.fail_msg)
        self.assertFalse(os.path.lexists(os.path.join(self.dest, "link")))

    def test_safe_relative_symlink_is_preserved(self):
        def writer(path: str) -> None:
            with tarfile.open(path, "w") as bundle:
                data = b"target"
                info = tarfile.TarInfo("target.txt")
                info.size = len(data)
                bundle.addfile(info, io.BytesIO(data))
                link = tarfile.TarInfo("link")
                link.type = tarfile.SYMTYPE
                link.linkname = "target.txt"
                bundle.addfile(link)

        _, result = self._extract("link.tar", writer)
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        link = os.path.join(self.dest, "link")
        self.assertTrue(os.path.islink(link))
        self.assertEqual(os.readlink(link), "target.txt")

    def test_corrupt_archive_is_fatal(self):
        path = os.path.join(self.tmp, "bad.zip")
        with open(path, "wb") as handle:
            handle.write(b"not a zip")
        result = extract_archive(path, self.dest)
        self.assertEqual(result.result, BUILD_FATAL)

    def test_unsupported_extension_is_fatal(self):
        path = os.path.join(self.tmp, "a.rar")
        with open(path, "wb") as handle:
            handle.write(b"x")
        result = extract_archive(path, self.dest)
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("unsupported archive", result.fail_msg)


if __name__ == "__main__":
    unittest.main()
