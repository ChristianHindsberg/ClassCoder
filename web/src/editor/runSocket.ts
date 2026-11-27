/**
 * The run WebSocket. Protocol from run_program in api/app/routes/workspaces.py:
 *   browser -> {"type": "start", "writer_session", "section_id", "entry", "files"}, then {"type": "stdin", "data"} or {"type": "stop"}
 *   server  -> {"type": "stdout" | "stderr", "data"} ..., then {"type": "exit", exit_code, timed_out, duration_ms}
 *              or {"type": "error", "reason", "message"}; reason is for example "stale_writer" (another tab
 *              is the writer), "section_archived", "section_not_in_lab", "lab_archived" or "not_enrolled"
 */
import { TOO_MANY_REQUESTS } from "../api";
import type { Files } from "../shared/replay";

export interface RunExit {
  exit_code: number | null;
  timed_out: boolean;
  duration_ms: number;
}

export interface RunHandlers {
  onOutput: (stream: "stdout" | "stderr", data: string) => void;
  onExit: (exit: RunExit) => void;
  /** reason is the server's machine-readable reason, when the error frame had one. */
  onError: (message: string, reason?: string) => void;
  /**
   * The server refused the run because another tab or device is now the writer. Without this
   * handler the message goes to onError.
   */
  onStaleWriter?: (message: string) => void;
  /** Always called last, once. */
  onClosed: () => void;
}

export interface RunSession {
  sendStdin: (data: string) => void;
  stop: () => void;
}

export function startRun(
  url: string,
  start: { writer_session: string | null; section_id: number | null; entry: string; files: Files },
  handlers: RunHandlers,
): RunSession {
  const socket = new WebSocket(url);
  let finished = false;
  let closed = false;

  const send = (message: unknown) => {
    if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
  };

  socket.onopen = () => send({ type: "start", ...start });
  socket.onmessage = (message) => {
    let data: { type?: string; data?: string; message?: string; reason?: string } & Partial<RunExit>;
    try {
      data = JSON.parse(String(message.data));
    } catch {
      return;
    }
    if ((data.type === "stdout" || data.type === "stderr") && typeof data.data === "string") {
      handlers.onOutput(data.type, data.data);
    } else if (data.type === "exit") {
      finished = true;
      handlers.onExit({
        exit_code: data.exit_code ?? null,
        timed_out: Boolean(data.timed_out),
        duration_ms: data.duration_ms ?? 0,
      });
    } else if (data.type === "error") {
      finished = true;
      const text = data.message ?? "The run failed.";
      if (data.reason === "stale_writer" && handlers.onStaleWriter) handlers.onStaleWriter(text);
      else if (typeof data.reason === "string") handlers.onError(text, data.reason);
      else handlers.onError(text);
    }
  };
  socket.onclose = (event) => {
    if (closed) return;
    closed = true;
    if (!finished) {
      if (event.code === 4401) handlers.onError("Your session has ended. Please log in again.");
      else if (event.code === 4404) handlers.onError("This workspace could not be found.");
      else if (event.code === 4429) handlers.onError(TOO_MANY_REQUESTS);
      else handlers.onError("The connection to the runner closed before the program finished.");
    }
    handlers.onClosed();
  };

  return {
    sendStdin: (data: string) => send({ type: "stdin", data }),
    stop: () => send({ type: "stop" }),
  };
}
