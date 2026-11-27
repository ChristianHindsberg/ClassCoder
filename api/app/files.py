"""Rules for the files in a student workspace. The runner and the web app check the same rules."""

import re

from fastapi import HTTPException

from app.text_safety import is_clean_text

FILE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
# File maps become plain JavaScript objects in the browser, where these names are special.
FORBIDDEN_NAMES = {"__proto__", "constructor", "prototype"}
MAX_FILES = 20
MAX_TOTAL_CHARS = 200_000
STARTER_FILES = {"main.py": ""}


def is_allowed_name(name) -> bool:
    # fullmatch: "$" would also accept a name ending in a newline.
    return (
        isinstance(name, str)
        and FILE_NAME.fullmatch(name) is not None
        and name not in (".", "..")
        and name not in FORBIDDEN_NAMES
    )


def check_file_text(name: str, content) -> None:
    if not isinstance(content, str):
        raise HTTPException(400, f"File {name} must contain text.")
    if not is_clean_text(content):
        raise HTTPException(400, f"File {name} contains a NUL character or text that is not valid Unicode.")


def validate_files(files) -> dict[str, str]:
    if not isinstance(files, dict) or not files:
        raise HTTPException(400, "A workspace needs at least one file.")
    if len(files) > MAX_FILES:
        raise HTTPException(400, f"A workspace can have at most {MAX_FILES} files.")
    total = 0
    for name, content in files.items():
        if not is_allowed_name(name):
            raise HTTPException(400, f"Not an allowed file name: {name!r}")
        check_file_text(name, content)
        total += len(content)
    if total > MAX_TOTAL_CHARS:
        raise HTTPException(400, "The workspace files are too large.")
    return dict(files)


def validate_entry(files: dict, entry) -> str:
    if not isinstance(entry, str) or entry not in files or not entry.endswith(".py"):
        raise HTTPException(400, "Choose a Python file to run.")
    return entry
