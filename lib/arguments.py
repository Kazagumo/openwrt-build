"""Small helper for validating function and constructor arguments."""

from __future__ import annotations

import os
import re
from typing import Any, Sequence


def _type_name(expected: type | tuple[type, ...]) -> str:
    if isinstance(expected, tuple):
        return " or ".join(_type_name(entry) for entry in expected)
    return getattr(expected, "__name__", str(expected))


class ArgumentValidator:
    """Validate one argument at a time.

    The expected type is passed as a parameter so there is no separate method
    for every type::

        v = ArgumentValidator()
        name = v.validate(name, "name", str, non_empty=True)
        path = v.validate(path, "path", str, directory=True)
        src = v.validate(src, "src", PackageSourceCode, optional=True,
                         error=TypeError)
    """

    def validate(
        self,
        value: object,
        name: str,
        expected: type | tuple[type, ...] | None = None,
        *,
        optional: bool = False,
        non_empty: bool = False,
        choices: Sequence[object] | None = None,
        pattern: str | re.Pattern[str] | None = None,
        item: type | tuple[type, ...] | None = None,
        unique: bool = False,
        directory: bool = False,
        error: type[Exception] = ValueError,
    ) -> Any:
        """Check ``value`` and return it (or its absolute path)."""
        if value is None and optional:
            return None

        if expected is not None and not isinstance(value, expected):
            expected_name = _type_name(expected)
            if optional:
                expected_name += " or None"
            raise error(
                f"{name} must be a {expected_name}, "
                f"got {type(value).__name__}"
            )

        if non_empty and (value is None or value == "" or value == []):
            raise error(f"{name} must not be empty")

        if choices is not None and value not in choices:
            options = ", ".join(repr(choice) for choice in choices)
            raise error(f"{name} must be one of {options}")

        if pattern is not None:
            if not isinstance(value, str):
                raise error(f"{name} must be a string")
            if value and not re.fullmatch(pattern, value):
                raise error(f"invalid {name} {value!r}")

        if item is not None or unique:
            if not isinstance(value, list):
                raise error(f"{name} must be a list")
            if item is not None:
                for entry in value:
                    if not isinstance(entry, item):
                        raise error(
                            f"{name} entries must be a {_type_name(item)}"
                        )
            if unique and len(value) != len(set(value)):
                raise error(f"{name} must not contain duplicates")

        if directory:
            if not isinstance(value, str):
                raise error(f"{name} must be a string")
            if not value:
                raise error(f"{name} must not be empty")
            absolute = os.path.abspath(value)
            if not os.path.isdir(absolute):
                raise error(f"{name} {absolute!r} is not a directory")
            return absolute

        return value
