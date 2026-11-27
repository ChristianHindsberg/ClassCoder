import { useEffect, useImperativeHandle, useRef, type Ref } from "react";
import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import "@xterm/xterm/css/xterm.css";

import { LineEditor } from "./lineEditor";

export interface RunTerminalHandle {
  write: (text: string) => void;
  writeNote: (text: string) => void;
  clear: () => void;
  focus: () => void;
}

interface Props {
  /** Whether a program is running and may receive input. */
  acceptsInput: boolean;
  onLine: (line: string) => void;
  onInterrupt: () => void;
  ref?: Ref<RunTerminalHandle>;
}

export function RunTerminal({ acceptsInput, onLine, onInterrupt, ref }: Props) {
  const container = useRef<HTMLDivElement>(null);
  const terminal = useRef<Terminal | null>(null);
  const editor = useRef(new LineEditor());
  const handlers = useRef({ acceptsInput, onLine, onInterrupt });
  handlers.current = { acceptsInput, onLine, onInterrupt };

  useEffect(() => {
    if (!acceptsInput) editor.current.reset();
  }, [acceptsInput]);

  useEffect(() => {
    const term = new Terminal({
      convertEol: true,
      cursorBlink: true,
      fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
      fontSize: 13,
      scrollback: 5000,
      theme: { background: "#1e1e1e" },
    });
    const fit = new FitAddon();
    term.loadAddon(fit);
    term.open(container.current!);
    fit.fit();
    const resize = new ResizeObserver(() => {
      try {
        fit.fit();
      } catch {
        // not visible
      }
    });
    resize.observe(container.current!);
    const input = term.onData((data) => {
      if (!handlers.current.acceptsInput) return;
      const result = editor.current.handle(data);
      if (result.echo) term.write(result.echo);
      for (const line of result.lines) handlers.current.onLine(line);
      if (result.interrupt) handlers.current.onInterrupt();
    });
    terminal.current = term;
    return () => {
      input.dispose();
      resize.disconnect();
      term.dispose();
      terminal.current = null;
    };
  }, []);

  useImperativeHandle(
    ref,
    () => ({
      write: (text: string) => terminal.current?.write(text),
      writeNote: (text: string) => terminal.current?.write(`\x1b[90m${text}\x1b[0m\r\n`),
      clear: () => {
        editor.current.reset();
        terminal.current?.reset();
      },
      focus: () => terminal.current?.focus(),
    }),
    [],
  );

  return <div className="terminal" ref={container} />;
}
