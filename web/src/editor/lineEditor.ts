/**
 * Local line editing for the run terminal: typed characters are echoed and collected, Backspace
 * removes the last character, Enter sends the line plus "\n" as stdin, Ctrl+C stops the program.
 * Pure logic, so it can be tested without a terminal.
 */

export interface LineInput {
  /** Text to write to the terminal (echo). */
  echo: string;
  /** Complete lines to send as stdin, each already ending in "\n". */
  lines: string[];
  interrupt: boolean;
}

export class LineEditor {
  private buffer = "";

  get current(): string {
    return this.buffer;
  }

  reset(): void {
    this.buffer = "";
  }

  handle(data: string): LineInput {
    const result: LineInput = { echo: "", lines: [], interrupt: false };
    // Escape sequences (arrow keys, function keys) are ignored: the line is edited from its end.
    const cleaned = data.replace(/\x1b\[[0-9;?]*[A-Za-z~]|\x1bO[A-Za-z]|\x1b/g, "");
    for (let index = 0; index < cleaned.length; index++) {
      const char = cleaned[index];
      if (char === "\r" || char === "\n") {
        if (char === "\n" && index > 0 && cleaned[index - 1] === "\r") continue; // \r\n from a paste
        result.lines.push(this.buffer + "\n");
        result.echo += "\r\n";
        this.buffer = "";
      } else if (char === "\x7f" || char === "\b") {
        if (this.buffer.length > 0) {
          const characters = Array.from(this.buffer);
          characters.pop();
          this.buffer = characters.join("");
          result.echo += "\b \b";
        }
      } else if (char === "\x03") {
        result.interrupt = true;
        result.echo += "^C";
        this.buffer = "";
      } else if (char === "\t" || char >= " ") {
        this.buffer += char;
        result.echo += char;
      }
    }
    return result;
  }
}
