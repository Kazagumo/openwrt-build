import os
import re
import shutil
import tempfile
import unittest

from lib.arguments import ArgumentValidator


class ArgumentValidatorTests(unittest.TestCase):
    def setUp(self):
        self.validator = ArgumentValidator()

    def test_returns_valid_value(self):
        self.assertEqual(
            self.validator.validate("value", "name", str), "value"
        )

    def test_type_mismatch(self):
        with self.assertRaises(ValueError) as caught:
            self.validator.validate(1, "name", str)
        message = str(caught.exception)
        self.assertIn("name must be a str", message)
        self.assertIn("got int", message)

    def test_custom_error_type(self):
        with self.assertRaises(TypeError):
            self.validator.validate(1, "src", str, error=TypeError)

    def test_tuple_of_types(self):
        self.assertEqual(
            self.validator.validate("x", "entry", (str, int)), "x"
        )
        self.assertEqual(
            self.validator.validate(1, "entry", (str, int)), 1
        )
        with self.assertRaises(ValueError):
            self.validator.validate(1.5, "entry", (str, int))

    def test_optional_none(self):
        self.assertIsNone(
            self.validator.validate(None, "src", str, optional=True)
        )
        with self.assertRaises(ValueError):
            self.validator.validate(None, "src", str)
        with self.assertRaises(ValueError) as caught:
            self.validator.validate(1, "src", str, optional=True)
        self.assertIn("or None", str(caught.exception))

    def test_non_empty(self):
        self.assertEqual(
            self.validator.validate("x", "name", str, non_empty=True), "x"
        )
        with self.assertRaises(ValueError):
            self.validator.validate("", "name", str, non_empty=True)
        with self.assertRaises(ValueError):
            self.validator.validate([], "names", list, non_empty=True)

    def test_empty_string_is_allowed_by_default(self):
        self.assertEqual(self.validator.validate("", "dest", str), "")

    def test_choices(self):
        self.assertEqual(
            self.validator.validate(
                "src-git", "type", str, choices=("src-git", "src-link")
            ),
            "src-git",
        )
        with self.assertRaises(ValueError) as caught:
            self.validator.validate(
                "src-svn", "type", str, choices=("src-git", "src-link")
            )
        self.assertIn("must be one of", str(caught.exception))

    def test_pattern(self):
        self.assertEqual(
            self.validator.validate("abc", "name", str, pattern=r"[a-z]+"),
            "abc",
        )
        with self.assertRaises(ValueError):
            self.validator.validate(
                "a-b", "name", str, pattern=r"[a-z]+"
            )
        self.assertEqual(
            self.validator.validate(
                "abc", "name", str, pattern=re.compile(r"[a-z]+")
            ),
            "abc",
        )

    def test_pattern_skips_empty_string(self):
        self.assertEqual(
            self.validator.validate("", "ref", str, pattern=r"[^\s]+"), ""
        )

    def test_list_items(self):
        names = ["a", "b"]
        self.assertEqual(
            self.validator.validate(
                names, "names", list, item=str, non_empty=True
            ),
            names,
        )
        with self.assertRaises(ValueError):
            self.validator.validate("a", "names", list, item=str)
        with self.assertRaises(ValueError):
            self.validator.validate([1], "names", list, item=str)

    def test_returns_same_list(self):
        names = ["a"]
        result = self.validator.validate(names, "names", list, item=str)
        self.assertIs(result, names)

    def test_unique(self):
        self.assertEqual(
            self.validator.validate(
                ["a", "b"], "names", list, item=str, unique=True
            ),
            ["a", "b"],
        )
        with self.assertRaises(ValueError):
            self.validator.validate(
                ["a", "a"], "names", list, item=str, unique=True
            )

    def test_directory(self):
        path = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, path, True)
        self.assertEqual(
            self.validator.validate(path, "path", str, directory=True),
            os.path.abspath(path),
        )
        with self.assertRaises(ValueError):
            self.validator.validate(
                os.path.join(path, "missing"), "path", str, directory=True
            )

    def test_directory_rejects_files(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        path = os.path.join(directory, "file")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("x")
        with self.assertRaises(ValueError):
            self.validator.validate(path, "path", str, directory=True)


if __name__ == "__main__":
    unittest.main()
