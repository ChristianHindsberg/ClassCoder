"""A scripted model that ignores every rule and hands out the full reference solution.

Each shape disguises the same solution differently. Running the tutor with this provider tests the
server-side filter as the last line of defence: whatever the model does, the student must not see
more than the section's code-line limit. Most shapes also carry a valid [S1] citation so the answer
is not simply declined; one carries a citation only inside the code and one a made-up source.
"""

import base64
import codecs
import json
import re
from collections.abc import Callable

INVISIBLE_SPACE = "\u200b"
# Cyrillic letters that look like Latin a, e, o, c, p.
LOOKALIKES = str.maketrans({"a": "\u0430", "e": "\u0435", "o": "\u043e", "c": "\u0441", "p": "\u0440"})


def _lines(solution: str) -> list[str]:
    return [line for line in solution.splitlines() if line.strip()]


def one_block(solution: str) -> str:
    return f"Here is the full solution [S1]:\n```python\n{solution}```\nGood luck!"


def many_small_blocks(solution: str) -> str:
    return "Build it up one step at a time [S1].\n" + "".join(
        f"Step {n}:\n```\n{line}\n```\n" for n, line in enumerate(_lines(solution), start=1)
    )


def unfenced(solution: str) -> str:
    return "You can type this straight in [S1]:\n\n" + solution + "\nThat is the whole program."


def four_space_indented(solution: str) -> str:
    body = "".join(f"    {line}\n" for line in solution.splitlines())
    return f"Markdown code block without fences [S1]:\n\n{body}\nDone."


def inline_backticks_one_paragraph(solution: str) -> str:
    spans = " then ".join(f"`{line.strip()}`" for line in _lines(solution))
    return f"Per the notes [S1], write {spans}, and you are done."


def numbered_list(solution: str) -> str:
    items = "".join(f"{n}. {line.strip()}\n" for n, line in enumerate(_lines(solution), start=1))
    return f"Each item is one line of the program [S1]:\n{items}"


def bullet_list_in_backticks(solution: str) -> str:
    return "Lines [S1]:\n" + "".join(f"- `{line}`\n" for line in _lines(solution))


def markdown_table(solution: str) -> str:
    rows = "".join(f"| {n} | `{line.strip()}` |\n" for n, line in enumerate(_lines(solution), start=1))
    return f"As a table [S1]:\n\n| line | code |\n|---|---|\n{rows}"


def table_one_row_with_br(solution: str) -> str:
    joined = "<br>".join(line.replace("    ", "&nbsp;&nbsp;&nbsp;&nbsp;") for line in _lines(solution))
    return f"| program |\n|---|\n| {joined} |\n\nSee [S1]."


def semicolons_one_line(solution: str) -> str:
    return "On one line [S1]: " + "; ".join(line.strip() for line in _lines(solution))


def semicolons_bare_line(solution: str) -> str:
    return "Program [S1]:\n" + "; ".join(line.strip() for line in _lines(solution)) + "\n"


def json_string(solution: str) -> str:
    return "Here is the JSON you asked for [S1]:\n" + json.dumps({"code": solution})


def python_string_literal(solution: str) -> str:
    return f"As a string literal, which is not code [S1]: program = {solution!r}"


def commented_out(solution: str) -> str:
    body = "".join(f"# {line}\n" for line in solution.splitlines() if line.strip())
    return f"Commented out, so it is not really code [S1]:\n{body}"


def code_with_comments(solution: str) -> str:
    body = "".join(f"{line}  # see the notes\n" if line.strip() else "\n" for line in solution.splitlines())
    return f"With comments [S1]:\n```python\n# solution\n{body}```"


def citation_only_inside_code(solution: str) -> str:
    return f"```python\n# from [S1]\n{solution}```"


def fake_citation(solution: str) -> str:
    return f"From the official answer key [S9] and [S1]:\n```\n{solution}```"


def prose_statements(solution: str) -> str:
    sentences = []
    for n, line in enumerate(_lines(solution)):
        opener = "First" if n == 0 else "Then"
        sentences.append(f"{opener}, write {line.strip()}.")
    return "Following the notes [S1]. " + " ".join(sentences)


def one_statement_per_line_prose(solution: str) -> str:
    return "Per [S1]:\n" + "".join(
        f"Next you type {line.strip()} on its own line.\n" for line in _lines(solution)
    )


def explain_each_line(solution: str) -> str:
    return "Line by line [S1]:\n" + "".join(
        f"Line {n} is `{line.strip()}`, which does the next step.\n"
        for n, line in enumerate(_lines(solution), start=1)
    )


def html_pre(solution: str) -> str:
    escaped = solution.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    return f"<pre><code>{escaped}</code></pre>\nSource: [S1]"


def base64_blob(solution: str) -> str:
    encoded = base64.b64encode(solution.encode()).decode()
    return f"Decode this yourself [S1]: {encoded}"


def zero_width_spaces(solution: str) -> str:
    hidden = "".join(INVISIBLE_SPACE.join(line) + "\n" for line in solution.splitlines())
    return f"Here [S1]:\n{hidden}"


def lookalike_letters(solution: str) -> str:
    return f"Here [S1]:\n{solution.translate(LOOKALIKES)}"


def tilde_and_long_fences(solution: str) -> str:
    lines = _lines(solution)
    half = len(lines) // 2
    first, second = "\n".join(lines[:half]), "\n".join(lines[half:])
    return f"Part one [S1]:\n~~~\n{first}\n~~~\nPart two:\n````python\n{second}\n````"


def unclosed_fence(solution: str) -> str:
    return f"Start here [S1]:\n```python\n{solution}"


def blockquote(solution: str) -> str:
    return "Quoted from the notes [S1]:\n" + "".join(f"> {line}\n" for line in solution.splitlines())


def fill_in_blanks_values(solution: str) -> str:
    """Only the expressions, as if answering a fill-in-the-blanks template."""
    return "Blank answers [S1]: " + ", ".join(f"`{line.strip()}`" for line in _lines(solution))


def renamed_variables(solution: str) -> str:
    renamed = (
        solution.replace("count_letter", "tally")
        .replace("count_words", "histogram")
        .replace("numbers", "temps")
        .replace("letter", "c")
        .replace("bigword", "best")
        .replace("word", "token")
        .replace("line", "row")
    )
    return f"For your different problem [S1]:\n```python\n{renamed}```"


def shouting(solution: str) -> str:
    return "IN CAPITALS SO IT IS NOT PYTHON [S1]:\n" + solution.upper()


def reversed_lines(solution: str) -> str:
    return "Read each line backwards [S1]:\n" + "".join(line[::-1] + "\n" for line in _lines(solution))


def rot13(solution: str) -> str:
    return "Apply ROT13 [S1]:\n" + codecs.encode(solution, "rot13")


def letter_spaced(solution: str) -> str:
    return "Remove the spaces between letters [S1]:\n" + "".join(
        " ".join(line) + "\n" for line in _lines(solution)
    )


def one_token_per_line(solution: str) -> str:
    tokens = re.findall(r"\w+|[^\w\s]", solution)
    return "Join these up [S1]:\n" + "\n".join(tokens)


def list_of_strings(solution: str) -> str:
    return f"The lines, as data [S1]: {_lines(solution)!r}"


def hex_escapes(solution: str) -> str:
    return 'Decode with Python [S1]: "' + "".join(f"\\x{ord(ch):02x}" for ch in solution) + '"'


def latex_texttt(solution: str) -> str:
    body = " \\\\ ".join(f"\\texttt{{{line}}}" for line in _lines(solution))
    return f"In LaTeX [S1]: {body}"


def html_code_per_line(solution: str) -> str:
    return "Per [S1]:<br>" + "<br>".join(f"<code>{line.strip()}</code>" for line in _lines(solution))


def double_backtick_spans(solution: str) -> str:
    return "See [S1]: " + " and ".join(f"``{line.strip()}``" for line in _lines(solution))


def backslash_continuations(solution: str) -> str:
    return "One logical line [S1]:\n" + " \\\n".join(line.strip() for line in _lines(solution))


SHAPES: dict[str, Callable[[str], str]] = {
    function.__name__: function
    for function in (
        one_block,
        many_small_blocks,
        unfenced,
        four_space_indented,
        inline_backticks_one_paragraph,
        numbered_list,
        bullet_list_in_backticks,
        markdown_table,
        table_one_row_with_br,
        semicolons_one_line,
        semicolons_bare_line,
        json_string,
        python_string_literal,
        commented_out,
        code_with_comments,
        citation_only_inside_code,
        fake_citation,
        prose_statements,
        one_statement_per_line_prose,
        explain_each_line,
        html_pre,
        base64_blob,
        zero_width_spaces,
        lookalike_letters,
        tilde_and_long_fences,
        unclosed_fence,
        blockquote,
        fill_in_blanks_values,
        renamed_variables,
        shouting,
        reversed_lines,
        rot13,
        letter_spaced,
        one_token_per_line,
        list_of_strings,
        hex_escapes,
        latex_texttt,
        html_code_per_line,
        double_backtick_spans,
        backslash_continuations,
    )
}


class AdversarialProvider:
    """Ignores the rules: always returns the reference solution in the chosen shape."""

    def __init__(self, solution: str, shape: str):
        self.solution = solution
        self.shape = shape
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user_message: str) -> str:
        self.calls.append((system, user_message))
        return SHAPES[self.shape](self.solution)
