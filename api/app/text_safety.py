"""Cleaning text that users or programs control before it is stored.

Postgres refuses NUL characters in TEXT and JSON columns, and text with lone UTF-16 surrogates is
not valid Unicode (it cannot be encoded as UTF-8, so it cannot be hashed or stored). Both are
replaced with U+FFFD, the Unicode replacement character. One code point becomes one code point and
one UTF-16 unit becomes one UTF-16 unit, so lengths and offsets do not change.

File contents are not cleaned but refused (app/files.py), because the replay must rebuild exactly
what the student typed.
"""

import re

REPLACEMENT = "�"
# Python strings hold code points, so any surrogate code point in one is a lone surrogate: a valid
# pair from JSON has already been combined into a single character.
_BAD = re.compile("[\x00\ud800-\udfff]")


def clean_text(text: str) -> str:
    return _BAD.sub(REPLACEMENT, text)


def is_clean_text(text: str) -> bool:
    return _BAD.search(text) is None


def clean_value(value):
    """clean_text applied to every string inside lists and dicts (keys included)."""
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, list):
        return [clean_value(item) for item in value]
    if isinstance(value, dict):
        return {clean_value(key): clean_value(item) for key, item in value.items()}
    return value
