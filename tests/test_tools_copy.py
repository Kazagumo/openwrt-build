import os
import shutil
import tempfile
import unittest

from lib.tools.copy import copy_tree_overlay, remove_path


class CopyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _write(self, path: str, text: str) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)

    def test_overlay_merges_and_overwrites(self):
        source = os.path.join(self.tmp, "source")
        dest = os.path.join(self.tmp, "dest")
        self._write(os.path.join(source, "a.txt"), "new")
        self._write(os.path.join(source, "sub", "b.txt"), "b")
        self._write(os.path.join(dest, "a.txt"), "old")
        self._write(os.path.join(dest, "keep.txt"), "keep")
        os.makedirs(os.path.join(dest, "sub"), exist_ok=True)

        copy_tree_overlay(source, dest)

        with open(os.path.join(dest, "a.txt"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "new")
        with open(os.path.join(dest, "keep.txt"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "keep")
        self.assertTrue(os.path.isfile(os.path.join(dest, "sub", "b.txt")))

    def test_symlink_is_replaced(self):
        source = os.path.join(self.tmp, "source")
        dest = os.path.join(self.tmp, "dest")
        os.makedirs(source)
        os.makedirs(dest)
        with open(os.path.join(source, "target.txt"), "w", encoding="utf-8") as handle:
            handle.write("x")
        os.symlink("target.txt", os.path.join(source, "link"))
        os.symlink("/nonexistent", os.path.join(dest, "link"))

        copy_tree_overlay(source, dest)

        self.assertTrue(os.path.islink(os.path.join(dest, "link")))
        self.assertEqual(os.readlink(os.path.join(dest, "link")), "target.txt")

    def test_type_changes_are_replaced(self):
        source = os.path.join(self.tmp, "source")
        dest = os.path.join(self.tmp, "dest")
        self._write(os.path.join(source, "adir", "child.txt"), "child")
        self._write(os.path.join(source, "afile.txt"), "file")
        self._write(os.path.join(dest, "adir"), "was a file")
        os.makedirs(os.path.join(dest, "afile.txt"))

        copy_tree_overlay(source, dest)

        self.assertTrue(os.path.isdir(os.path.join(dest, "adir")))
        self.assertTrue(os.path.isfile(os.path.join(dest, "afile.txt")))

    def test_remove_path(self):
        path = os.path.join(self.tmp, "x")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("x")
        remove_path(path)
        self.assertFalse(os.path.exists(path))


if __name__ == "__main__":
    unittest.main()
