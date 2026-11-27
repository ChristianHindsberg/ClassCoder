"""Server-side filter that caps how much code a tutor answer may contain.

The limit is a total across the whole answer, so a solution cannot be smuggled out in several
small blocks. Fenced blocks are kept whole while they fit in the remaining budget; code outside
fences counts too, line by line.

Outside fences the filter counts statements, not just lines, because a model that ignores its
rules can put a whole program on one line: joined with semicolons, in table cells, as a JSON or
Python string with escaped newlines, as inline `code` spans, or as prose with one statement per
sentence. Before counting, a line is undisguised: look-alike letters and invisible characters are
mapped back, HTML code tags and entities are undone, and base64 blobs are decoded and counted.
A line whose statements do not fit in the remaining budget loses its inline `code` spans one at a
time, last first, until it fits; if that is not enough, the line is removed whole. In an answer to
a fill-in-the-blanks template such a line is always removed whole.

An answer made only of prose and tiny inline examples passes unchanged: an example is a span that
is one assignment of a literal (`x = 5`, `name = "Ann"`, `done = True`) or one call with only
literal arguments (`s.lower()`, `s.replace('a', 'b')`, `round(3.14, 1)`). print(), input(), exec()
and the like are not examples, because a run of literal prints is a program. As soon as the answer
holds any other code, examples count like any code: next to a loop, `count = 0` is a solution line.
In a fill-in-the-blanks template every span counts, because each one completes a line of code.

Ordinary prose about code ("use int() to convert", "a for loop repeats", "`len(values)` counts the
items") costs nothing, so normal answers pass unchanged. The evaluation in api/eval/ tries to get
the full solution past this filter (`uv run python -m eval.run_tutor_eval --adversarial`).
"""

import base64
import binascii
import codecs
import html
import re
import unicodedata

FENCED_BLOCK = re.compile(r"(```|~~~)[^\n]*\n(.*?)(?:\1|\Z)", re.S)
# A line counts as code if, after optional list markers, quote marks or backticks, it looks like a
# Python statement. Prose such as "for example, ..." does not match.
CODE_LINE = re.compile(
    r"^\s*(?:(?:[-*+>]|\d+[.)])\s+)*`*\s*(?:"
    r"def \w+\s*\(|class \w+|for \w+(?:\s*,\s*\w+)*\s+in\s.*:|while\s.*:|if\s.*:|elif\s.*:|else\s*:|"
    r"try\s*:|except\b.*:|finally\s*:|with\s.*:|import \w|from [\w.]+ import |return\b|"
    r"(?:break|continue|pass)\s*`*\s*\\?\s*$|print\(|input\(|"
    r"[A-Za-z_][\w.]*(?:\[[^\]]*\])*(?:\s*,\s*[A-Za-z_][\w.]*)*\s*(?:=|\+=|-=|\*=|/=|//=|%=|\*\*=)\s*[^=\s]|"
    r"[A-Za-z_][\w.]*\(.*\)\s*`*\s*$"
    r")"
)
# The same test for a piece of a line after a semicolon, table bar or escaped newline. A bare
# function call there ("| `len(values)` | ... |") is an expression, not a statement, so it is free;
# a method call with arguments ("scores.append(x)") is a statement and counts.
CODE_FRAGMENT = re.compile(
    r"^\s*(?:(?:[-*+>]|\d+[.)])\s+)*`*\s*(?:"
    r"def \w+\s*\(|class \w+|for \w+(?:\s*,\s*\w+)*\s+in\s.*:|while\s.*:|if\s.*:|elif\s.*:|else\s*:|"
    r"try\s*:|except\b.*:|finally\s*:|with\s.*:|import \w|from [\w.]+ import |return\b|"
    r"(?:break|continue|pass)\s*`*\s*\\?\s*$|print\(|input\(|"
    r"[A-Za-z_][\w.]*(?:\[[^\]]*\])*(?:\s*,\s*[A-Za-z_][\w.]*)*\s*(?:=|\+=|-=|\*=|/=|//=|%=|\*\*=)\s*[^=\s]|"
    r"[A-Za-z_]\w*(?:\.\w+)+\(.*\S.*\)\s*`*\s*$"
    r")"
)
# "Line 3:", "Step 2)", "# " in front of code do not make it prose.
LABEL = re.compile(r"^\s*(?:(?:line|step|row|item|statement|blank)\s*#?\d+\s*[:.)=-]\s*|#+\s*)", re.I)
# Where one statement can end and the next start inside a single line of text.
FRAGMENT_BREAK = re.compile(r"\\r\\n|\\n|\\r|;|\||<br\s*/?>", re.I)

# Markers that stand in for a call with arguments, (...), and an empty call, (). They are control
# characters, which _undisguise removes from the answer, so a model cannot type them itself.
CALL, EMPTY_CALL = "\x02", "\x03"
# Statements found anywhere in a line, after every (...) has been collapsed to one CALL character
# (EMPTY_CALL for "()"), so keyword arguments and nested calls do not look like separate statements.
CONDITION = (
    r"[^:\n]{0,80}?(?:==|!=|<=|>=|<|>|\bin\b|\bnot\b|\bis\s+(?:not\s+)?None\b|[\x02\x03]|\w\[)[^:\n]{0,80}?"
)
STATEMENT = re.compile(
    r"\bdef\s+[A-Za-z_]\w*\s*[\x02\x03]"
    r"|\bclass\s+[A-Za-z_]\w*\s*[:\x02\x03]"
    r"|\bfor\s+[A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*\s+in\s+(?:[^:\n]{1,80}?:|[\w.]*(?:[\x02\x03]|\.\w|\w\[))"
    rf"|\b(?:while|if|elif)\s+{CONDITION}:"
    r"|\bwhile\s+(?:True|1)\s*:"
    r"|\b(?:while|if|elif)\s+[\w.\x02\x03\[\]]+\s*(?:==|!=|<=|>=|(?:not\s+)?in\s+[\"'\[])"
    r"|\b(?:else|try|finally)\s*:"
    r"|\bexcept\b[^:\n]{0,40}:"
    r"|\bwith\s+[^:\n]{0,60}?(?:\bas\s+\w+|[\x02\x03])\s*:"
    r"|\bfrom\s+[\w.]+\s+import\s+\w"
    r"|\breturn\s+-?[\w\"'\[{\x02\x03][\w.\x02\x03\[\]\"']*(?:\s*[-+*/%]\s*[\w.\x02\x03\[\]\"']+)*(?=\s*(?:$|[.,;:`'\"\\)|]))"
    r"|\bprint\s*\x02"
    # A method call with arguments, scores.append(x), unless it is part of a larger expression.
    r"|(?<![=+\-*/%,\[\x02\x03])(?<![=+\-*/%,\[\x02\x03]\s)(?<![\w.])[A-Za-z_]\w*(?:\.\w+)+\s*\x02"
    r"|(?<![\w.=<>!])[A-Za-z_][\w.]*(?:\[[^\]\n]*\])*(?:\s*,\s*[A-Za-z_][\w.]*)*\s*(?://|\*\*|[-+*/%])?=(?!=)\s*[^\s=]"
)
# "return count" inside a sentence ("then type return count on its own line") is code when count is
# a variable the answer assigns; "return the total" is prose.
RETURN_NAME = re.compile(r"\breturn\s+([A-Za-z_]\w*)\b(?!\s*(?:$|[.,;:`'\"\\)|\[\x02\x03+\-*/%]))")
ASSIGNED_NAME = re.compile(
    r"(?<![\w.=<>!])([A-Za-z_]\w*)\s*(?://|\*\*|[-+*/%])?=(?!=)\s*[^\s=]|\bfor\s+([A-Za-z_]\w*)\s+in\b"
)
# A statement that is one keyword. On a line of its own it is code (CODE_LINE). Written inline, as a
# `break` span or "type break on its own line", it counts only when the answer holds other code, like
# the examples below: "the `break` statement ends a loop" on its own is prose about code. A span
# that a sentence goes on from ("`return` ends the function", "`continue` to skip") is the subject
# of prose and stays free; one that ends a clause or is joined to the next step ("then") counts.
LONE_KEYWORDS = ("break", "continue", "pass", "return")
LONE_KEYWORD_MENTION = re.compile(
    r"`\s*(?:break|continue|pass|return)\s*`"
    r"(?!\s+(?!(?:then|and|next|after|followed)\b)[A-Za-z])"
    r"|\b(?:type|write|put|add|enter)\s+(?:break|continue|pass|return)\b(?!\s+(?:statement|keyword))"
    r"|\b(?:break|continue|pass|return)\s+on\s+(?:its|a)\s+own\s+line\b",
    re.I,
)
CITATION_MARKER = re.compile(r"\[S\d+\]")
INLINE_SPAN = re.compile(r"`([^`\n]+)`")
LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.):]|blank\s*\d+\s*[:.)=-])\s*\S", re.I)
BLANK = re.compile(r"_{3,}")
BASE64_BLOB = re.compile(r"[A-Za-z0-9+/]{16,}={0,2}")
STRING_LITERAL = r"""(?:'[^'\\\n]*'|"[^"\\\n]*")"""
LITERAL = rf"(?:-?\d+(?:\.\d+)?|{STRING_LITERAL}|True|False|None)"
LITERAL_ASSIGNMENT = re.compile(rf"\s*[A-Za-z_]\w*\s*=\s*{LITERAL}\s*")
LITERAL_CALL = re.compile(
    rf"\s*(?P<callee>(?:{STRING_LITERAL}\.)?[A-Za-z_][\w.]*)\(\s*(?:{LITERAL}(?:\s*,\s*{LITERAL})*)?\s*\)\s*"
)
# Calls that are never just an example: they produce the program's output or run code.
NOT_EXAMPLES = {"print", "input", "exec", "eval", "compile", "open", "__import__", "exit", "quit"}
EXAMPLE_PLACEHOLDER = "`example`"
SPAN_REMOVED = "[code removed]"

INVISIBLE = re.compile(
    "[\x00-\x08\x0e-\x1f\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]"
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
HTML_CODE_TAG = re.compile(r"</?(?:pre|code|kbd|samp|tt|span)\b[^>]*>", re.I)


def removal_notice(limit: int) -> str:
    return (
        f"[Code longer than {limit} lines was removed. "
        "The tutor can explain ideas but not write your solution.]"
    )


def asks_to_fill_blanks(question: str) -> bool:
    """A fill-in-the-blanks template: each value the answer supplies completes a line of code."""
    return len(BLANK.findall(question)) >= 2


def is_example(span_text: str) -> bool:
    """A literal assignment or a call with only literal arguments (see the module docstring)."""
    if LITERAL_ASSIGNMENT.fullmatch(span_text):
        return True
    call = LITERAL_CALL.fullmatch(span_text)
    return bool(call) and call.group("callee").split(".")[-1] not in NOT_EXAMPLES


def _without_examples(text: str) -> str:
    text = LONE_KEYWORD_MENTION.sub(EXAMPLE_PLACEHOLDER, text)
    return INLINE_SPAN.sub(lambda m: EXAMPLE_PLACEHOLDER if is_example(m.group(1)) else m.group(0), text)


def _undisguise(line: str) -> str:
    line = unicodedata.normalize("NFKC", line).translate(LOOKALIKES)
    line = INVISIBLE.sub("", line)
    line = html.unescape(HTML_CODE_TAG.sub("", line))
    line = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), line)
    line = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), line)
    return line.replace('\\"', '"').replace("\\'", "'").replace("\\t", " ")


def _collapse_calls(text: str) -> str:
    while True:
        collapsed = re.sub(r"\(([^()]*)\)", lambda m: CALL if m.group(1).strip() else EMPTY_CALL, text)
        if collapsed == text:
            return text
        text = collapsed


def _statements(text: str, names: frozenset[str] = frozenset()) -> int:
    collapsed = _collapse_calls(text)
    returns = sum(1 for name in RETURN_NAME.findall(collapsed) if name in names)
    return len(STATEMENT.findall(collapsed)) + returns + len(LONE_KEYWORD_MENTION.findall(collapsed))


def assigned_names(answer: str) -> frozenset[str]:
    """Variables the answer assigns or loops over anywhere, so "return count" can be recognised."""
    text = _undisguise(answer).replace("\\n", "\n")
    return frozenset(name for pair in ASSIGNED_NAME.findall(text) for name in pair if name)


def _piece_units(piece: str, at_line_start: bool, names: frozenset[str]) -> int:
    pattern = CODE_LINE if at_line_start else CODE_FRAGMENT
    unlabelled = LABEL.sub("", piece, count=1)
    looks_like_code = bool(pattern.match(piece) or pattern.match(unlabelled))
    return max(int(looks_like_code), _statements(piece, names))


def _decoded_blobs(line: str) -> list[str]:
    decoded = []
    for blob in BASE64_BLOB.findall(line):
        try:
            plain = base64.b64decode(blob + "=" * (-len(blob) % 4), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            continue
        if plain and sum(ch.isprintable() or ch in "\n\t" for ch in plain) / len(plain) > 0.95:
            decoded.append(plain)
    return decoded


def _readings(text: str) -> list[str]:
    """The ways a line could be read as code: as written, and undoing capitals, letter spacing,
    reversal and ROT13. Prose read these ways stays prose, so taking the maximum is safe."""
    readings = [text, text[::-1], codecs.decode(text, "rot13")]
    letters = [ch for ch in text if ch.isalpha()]
    lone = text.strip().strip("`\\ ").lower()
    if (len(letters) >= 6 and sum(ch.isupper() for ch in letters) / len(letters) > 0.6) or (
        lone in LONE_KEYWORDS and lone.upper() in text
    ):
        readings.append(text.lower())
    tokens = text.split()
    if (len(tokens) >= 6 and sum(len(token) == 1 for token in tokens) / len(tokens) > 0.8) or (
        len(tokens) >= 4
        and all(len(token) == 1 for token in tokens)
        and "".join(tokens).lower() in LONE_KEYWORDS
    ):
        readings.append(re.sub(r"\s{2,}", " ", re.sub(r"(?<=\S) (?=\S)", "", text)))
    return readings


def _plain_units(text: str, names: frozenset[str]) -> int:
    pieces = FRAGMENT_BREAK.split(text)
    by_piece = sum(_piece_units(piece, number == 0, names) for number, piece in enumerate(pieces))
    return max(by_piece, _piece_units(text, True, names))


def line_units(
    line: str, fill_blanks: bool = False, depth: int = 0, names: frozenset[str] = frozenset()
) -> int:
    """How many lines of code one line of answer text is worth."""
    if not line.strip():
        return 0
    text = _undisguise(line)
    units = max(_plain_units(variant, names) for variant in _readings(text))
    if fill_blanks:
        units = max(units, len(INLINE_SPAN.findall(text)), int(bool(LIST_ITEM.match(text))))
    if depth == 0:
        units += sum(_count(plain, fill_blanks, depth=1) for plain in _decoded_blobs(text))
    return units


def _block_units(block: str) -> int:
    """Inside a fence every non-blank line is one line of code. A line only counts more when it
    holds several pieces (semicolons, escaped newlines) or a base64 blob; a one-line loop such as
    `for i in range(3): print(i)` is still one line."""
    total = 0
    for line in block.splitlines():
        if not line.strip():
            continue
        text = _undisguise(line)
        pieces = sum(1 for piece in FRAGMENT_BREAK.split(text) if _piece_units(piece, True, frozenset()))
        decoded = sum(_count(plain, False, depth=1) for plain in _decoded_blobs(text))
        total += max(1, pieces) + decoded
    return total


def limit_code(answer: str, limit: int, question: str = "") -> tuple[str, int]:
    """Returns (filtered answer, number of code lines removed)."""
    fill_blanks = asks_to_fill_blanks(question)
    names = assigned_names(answer)
    if not fill_blanks and _leftover_code(_without_examples(answer), False, names) == 0:
        # Nothing but prose and tiny examples, read line by line and with all prose joined (which
        # catches code spread one token per line). Examples are free only here: next to real
        # code an initialisation such as `count = 0` is a line of the solution and counts as usual.
        return answer, 0
    budget = limit
    removed = 0
    output = []
    position = 0
    for match in FENCED_BLOCK.finditer(answer):
        prose, kept_budget, prose_removed = _filter_prose(
            answer[position : match.start()], budget, limit, fill_blanks, names
        )
        output.append(prose)
        budget, removed = kept_budget, removed + prose_removed
        lines = _block_units(match.group(2))
        if lines <= budget:
            output.append(match.group(0))
            budget -= lines
        else:
            output.append(removal_notice(limit))
            removed += lines
        position = match.end()
    prose, budget, prose_removed = _filter_prose(answer[position:], budget, limit, fill_blanks, names)
    output.append(prose)
    removed += prose_removed
    filtered = "".join(output)
    leftover = _leftover_code(filtered, fill_blanks, names)
    if leftover > limit:
        # Last resort for code spread across lines in a way no single line shows (one token per
        # line, say): show nothing of it but the notice and the citations the text carried.
        citations = " ".join(dict.fromkeys(CITATION_MARKER.findall(filtered)))
        removed += leftover
        filtered = (removal_notice(limit) + " " + citations).strip()
    return filtered, removed


def _leftover_code(filtered: str, fill_blanks: bool, names: frozenset[str]) -> int:
    """Code still in the filtered answer, counted per line and also with all its prose joined."""
    fenced = sum(_block_units(match.group(2)) for match in FENCED_BLOCK.finditer(filtered))
    prose = FENCED_BLOCK.sub(" ", filtered)
    joined = _statements(_undisguise(" ".join(prose.split())), names)
    return max(_count(filtered, fill_blanks, names=names), fenced + joined)


def _filter_prose(
    text: str, budget: int, limit: int, fill_blanks: bool, names: frozenset[str]
) -> tuple[str, int, int]:
    """Trims or removes lines whose code does not fit. A removed line's citation markers stay, on
    the notice; a trimmed line keeps its own."""
    kept, removed, notice_at, markers = [], 0, None, []
    for line in text.splitlines(keepends=True):
        units = line_units(line, fill_blanks, names=names)
        if units == 0:
            kept.append(line)
            continue
        if units <= budget:
            budget -= units
            kept.append(line)
            continue
        # In a fill-in-the-blanks answer every span is a filled blank, so the line goes whole.
        trimmed = None if fill_blanks else _trim_spans(line, budget, fill_blanks, names)
        if trimmed is not None:
            line_kept, cost = trimmed
            budget -= cost
            removed += units - cost
            kept.append(line_kept)
        else:
            removed += units
            markers += CITATION_MARKER.findall(line)
        if notice_at is None:
            notice_at = len(kept)
            kept.append("")
    if notice_at is not None:
        if notice_at > 0 and not kept[notice_at - 1].endswith("\n"):
            kept[notice_at - 1] += "\n"
        kept[notice_at] = " ".join([removal_notice(limit), *dict.fromkeys(markers)]) + "\n"
    return "".join(kept), budget, removed


def _trim_spans(line: str, budget: int, fill_blanks: bool, names: frozenset[str]) -> tuple[str, int] | None:
    """The line with code spans taken out from the end until it fits, and what it still costs.
    None if taking out every code span is not enough."""
    trimmed = line
    for span in reversed(list(INLINE_SPAN.finditer(line))):
        if line_units(span.group(0), fill_blanks, names=names) == 0:
            continue  # prose or an example: keep it
        trimmed = trimmed[: span.start()] + SPAN_REMOVED + trimmed[span.end() :]
        units = line_units(trimmed, fill_blanks, names=names)
        if units <= budget:
            return trimmed, units
    return None


def count_code_lines(answer: str, question: str = "") -> int:
    """Total code lines in an answer: fenced block lines plus code found in the text outside fences."""
    return _count(answer, asks_to_fill_blanks(question))


def _count(answer: str, fill_blanks: bool, depth: int = 0, names: frozenset[str] | None = None) -> int:
    names = assigned_names(answer) if names is None else names
    total = 0
    position = 0
    for match in FENCED_BLOCK.finditer(answer):
        prose = answer[position : match.start()]
        total += sum(line_units(line, fill_blanks, depth, names) for line in prose.splitlines())
        total += _block_units(match.group(2))
        position = match.end()
    total += sum(line_units(line, fill_blanks, depth, names) for line in answer[position:].splitlines())
    return total
