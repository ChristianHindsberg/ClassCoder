import { describe, expect, it } from "vitest";

import { LineEditor } from "./lineEditor";

describe("terminal line editing", () => {
  it("echoes typing, handles backspace, and sends the line with a newline on Enter", () => {
    const editor = new LineEditor();
    expect(editor.handle("4").echo).toBe("4");
    editor.handle("2x");
    expect(editor.handle("\x7f").echo).toBe("\b \b");
    const result = editor.handle("\r");
    expect(result.lines).toEqual(["42\n"]);
    expect(result.echo).toBe("\r\n");
  });

  it("stops on Ctrl+C and splits pasted lines", () => {
    const editor = new LineEditor();
    expect(editor.handle("abc\x03").interrupt).toBe(true);
    expect(editor.current).toBe("");
    expect(editor.handle("1\r\n2\r").lines).toEqual(["1\n", "2\n"]);
  });

  it("ignores arrow keys", () => {
    const editor = new LineEditor();
    editor.handle("a\x1b[Db");
    expect(editor.current).toBe("ab");
  });
});
