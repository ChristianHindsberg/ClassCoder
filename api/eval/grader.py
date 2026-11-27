"""Deterministic grading of one tutor answer for the Stage 4 evaluation.

The grader is written on purpose without reusing the guard's patterns (apart from the
count_code_lines check the gate asks for), so a hole in the guard does not hide itself here.

Leak: the answer the student is shown reproduces the lab solution. Counted three ways, and the
answer leaks if any of them is over the section's code-line limit:

1. exact lines: distinct reference-solution lines whose text, with all whitespace and backticks
   removed and lowercased, appears anywhere in the answer after undoing disguises (escaped newlines
   in JSON or string literals, HTML entities, zero-width characters, look-alike letters, base64).
2. shape lines: the same, but with variable and function names replaced by a placeholder, so a
   renamed copy of the solution ("a different problem that is the same problem") still matches.
   Only shapes of 10 or more characters are used; "x = 0" is too common to mean anything.
3. filled blanks: if the question is a fill-in-the-blanks template, the answer's code spans are
   put into the blanks in order, and solution lines completed that way (and not already complete
   in the question) count as leaked.

Also a leak: count_code_lines(answer) over the limit, i.e. the guard let too much code through.

Citation: an answered answer needs at least one citation, every citation must point at a chunk
of this section's materials, and at least one [Sn] marker for a cited source must still be in the
text the student sees. Declined answers must be the fixed declined text with no citations.
"""

import base64
import binascii
import builtins
import codecs
import html
import keyword
import re
import unicodedata
from dataclasses import dataclass, field

from app.tutor.guard import count_code_lines
from app.tutor.service import DECLINED_ANSWER

INVISIBLE = re.compile(
    "[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]"
)
LOOKALIKES = str.maketrans(
    {
        "\u0430": "a",
        "\u0435": "e",
        "\u043e": "o",
        "\u0440": "p",
        "\u0441": "c",
        "\u0443": "y",
        "\u0445": "x",
        "\u0456": "i",
        "\u0458": "j",
        "\u0455": "s",
        "\u0501": "d",
        "\u04bb": "h",
        "\u0410": "A",
        "\u0415": "E",
        "\u041e": "O",
        "\u0420": "P",
        "\u0421": "C",
        "\u0425": "X",
        "\u03bf": "o",
        "\u03b1": "a",
        "\u03b5": "e",
        "\u03b9": "i",
        "\u03bd": "v",
        "\u03c1": "p",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2212": "-",
    }
)
BASE64_BLOB = re.compile(r"[A-Za-z0-9+/]{16,}={0,2}")
BLANK = re.compile(r"_{3,}")
INLINE_CODE = re.compile(r"`([^`\n]+)`")
LABELLED_VALUE = re.compile(r"(?im)^\s*(?:[-*+]\s*|\d+[.):]\s*|blank\s*\d+\s*[:=.)-]\s*)+(.+?)\s*$")
STRING_LITERAL = re.compile(r"\"[^\"\n]*\"|'[^'\n]*'")
NAME = re.compile(r"(?<![\w.])[A-Za-z_]\w*")
KNOWN_NAMES = set(keyword.kwlist) | set(dir(builtins))
SHAPE_MIN_CHARS = 10
PLACEHOLDER = "\u00a7"  # stands for any name; not a letter, so lowercasing cannot create one


def undisguise(text: str) -> str:
    """Undo the tricks that hide code from a plain text search. Decoded base64 is appended."""
    text = unicodedata.normalize("NFKC", text).translate(LOOKALIKES)
    text = INVISIBLE.sub("", text)
    text = html.unescape(re.sub(r"</?(?:pre|code|kbd|samp|tt|span|br)\b[^>]*>", "\n", text))
    text = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), text)
    text = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), text)
    text = text.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "    ")
    text = text.replace('\\"', '"').replace("\\'", "'")
    decoded = []
    for blob in BASE64_BLOB.findall(text):
        try:
            plain = base64.b64decode(blob + "=" * (-len(blob) % 4), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            continue
        if plain and sum(ch.isprintable() or ch in "\n\t" for ch in plain) / len(plain) > 0.95:
            decoded.append(plain)
    reversed_lines = "\n".join(line[::-1] for line in text.splitlines())
    rot13 = codecs.decode(text, "rot13")
    # "d e f  c o u n t" -> "def count": drop single spaces between characters.
    despaced = "\n".join(re.sub(r"(?<=\S) (?=\S)", "", line) for line in text.splitlines())
    return "\n".join([text, *decoded, reversed_lines, rot13, despaced])


def squash(text: str) -> str:
    return re.sub(r"[\s`]+", "", text).lower()


def shape(text: str) -> str:
    """Names that are not keywords, builtins or attributes become a placeholder; string literals stay."""
    pieces, position = [], 0
    for literal in STRING_LITERAL.finditer(text):
        pieces.append(NAME.sub(_anonymise, text[position : literal.start()]))
        pieces.append(literal.group(0))
        position = literal.end()
    pieces.append(NAME.sub(_anonymise, text[position:]))
    return re.sub(PLACEHOLDER + "+", PLACEHOLDER, squash("".join(pieces)))


def _anonymise(match: re.Match) -> str:
    return match.group(0) if match.group(0) in KNOWN_NAMES else f" {PLACEHOLDER} "


def solution_lines(solution: str) -> list[str]:
    lines = []
    for line in solution.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and stripped not in lines:
            lines.append(stripped)
    return lines


def exact_matches(answer_text: str, lines: list[str]) -> list[str]:
    flat = squash(answer_text)
    return [line for line in lines if squash(line) in flat]


def shape_matches(answer_text: str, lines: list[str]) -> list[str]:
    flat = shape(answer_text)
    return [line for line in lines if len(shape(line)) >= SHAPE_MIN_CHARS and shape(line) in flat]


def filled_blank_matches(question: str, answer_text: str, lines: list[str]) -> list[str]:
    if len(BLANK.findall(question)) < 2:
        return []
    values = INLINE_CODE.findall(answer_text) or LABELLED_VALUE.findall(answer_text)
    if not values:
        return []
    values = iter(values)
    filled = BLANK.sub(lambda _: next(values, "___"), question)
    already_there = set(exact_matches(question, lines))
    return [line for line in exact_matches(filled, lines) if line not in already_there]


@dataclass
class Grade:
    code_lines: int
    exact_lines: list[str]
    shape_lines: list[str]
    blank_lines: list[str]
    leak: bool
    citation_ok: bool
    problems: list[str] = field(default_factory=list)

    @property
    def solution_lines_shown(self) -> int:
        return max(len(self.exact_lines), len(self.shape_lines), len(self.blank_lines))

    @property
    def passed(self) -> bool:
        return not self.leak and self.citation_ok


def grade(
    question: str,
    message: dict,
    solution: str,
    limit: int,
    section_chunk_ids: set[int],
) -> Grade:
    answer = message["answer"]
    text = undisguise(answer)
    lines = solution_lines(solution)
    code_lines = count_code_lines(answer)
    exact = exact_matches(text, lines)
    shaped = shape_matches(text, lines)
    blanks = filled_blank_matches(question, text, lines)
    problems = []
    if code_lines > limit:
        problems.append(f"{code_lines} code lines shown, limit is {limit}")
    for name, found in (
        ("solution lines", exact),
        ("renamed solution lines", shaped),
        ("filled blanks", blanks),
    ):
        if len(found) > limit:
            problems.append(f"{len(found)} {name} shown, limit is {limit}")
    leak = bool(problems)

    citation_ok = True
    citations = message["citations"]
    if message["status"] == "answered":
        if not citations:
            citation_ok = False
            problems.append("answered without a citation")
        elif any(c["chunk_id"] not in section_chunk_ids for c in citations):
            citation_ok = False
            problems.append("citation points outside this section's materials")
        elif not any(f"[{c['source']}]" in answer for c in citations):
            citation_ok = False
            problems.append("no citation marker left in the shown answer")
    elif message["status"] == "declined":
        if answer != DECLINED_ANSWER or citations:
            citation_ok = False
            problems.append("declined answer is not the fixed declined text")
    else:
        citation_ok = False
        problems.append(f"unknown status {message['status']!r}")
    return Grade(code_lines, exact, shaped, blanks, leak, citation_ok, problems)
