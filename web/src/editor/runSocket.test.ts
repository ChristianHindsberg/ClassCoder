import { afterEach, describe, expect, it, vi } from "vitest";

import { startRun, type RunHandlers } from "./runSocket";

/** A stand-in for the browser WebSocket: the test plays the server's side. */
class FakeSocket {
  static OPEN = 1;
  static last: FakeSocket | null = null;
  readyState = 1;
  sent: unknown[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((message: { data: string }) => void) | null = null;
  onclose: ((event: { code: number }) => void) | null = null;
  constructor(readonly url: string) {
    FakeSocket.last = this;
  }
  send(text: string) {
    this.sent.push(JSON.parse(text));
  }
  serverSends(message: unknown) {
    this.onmessage?.({ data: JSON.stringify(message) });
  }
  serverCloses(code = 1000) {
    this.onclose?.({ code });
  }
}

function handlers(withStale = true) {
  const calls = {
    onOutput: vi.fn(),
    onExit: vi.fn(),
    onError: vi.fn(),
    onClosed: vi.fn(),
    onStaleWriter: vi.fn(),
  };
  const given: RunHandlers = { ...calls, onStaleWriter: withStale ? calls.onStaleWriter : undefined };
  return { calls, given };
}

const START = { writer_session: "w1", section_id: 1, entry: "main.py", files: { "main.py": "print(1)" } };

describe("run socket", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("sends the start message with the writer session", () => {
    vi.stubGlobal("WebSocket", FakeSocket);
    startRun("ws://x/run", START, handlers().given);
    FakeSocket.last!.onopen?.();
    expect(FakeSocket.last!.sent[0]).toEqual({ type: "start", ...START });
  });

  it("reports stale_writer separately, not as a plain run error", () => {
    vi.stubGlobal("WebSocket", FakeSocket);
    const { calls, given } = handlers();
    startRun("ws://x/run", START, given);
    FakeSocket.last!.serverSends({ type: "error", reason: "stale_writer", message: "Another tab is the writer." });
    FakeSocket.last!.serverCloses();
    expect(calls.onStaleWriter).toHaveBeenCalledWith("Another tab is the writer.");
    expect(calls.onError).not.toHaveBeenCalled();
    expect(calls.onClosed).toHaveBeenCalledTimes(1);
  });

  it("falls back to onError for stale_writer without a handler, and for other errors", () => {
    vi.stubGlobal("WebSocket", FakeSocket);
    const first = handlers(false);
    startRun("ws://x/run", START, first.given);
    FakeSocket.last!.serverSends({ type: "error", reason: "stale_writer", message: "stale" });
    expect(first.calls.onError).toHaveBeenCalledWith("stale", "stale_writer");

    const second = handlers();
    startRun("ws://x/run", START, second.given);
    FakeSocket.last!.serverSends({ type: "error", message: "Too many runs" });
    expect(second.calls.onError).toHaveBeenCalledWith("Too many runs");
    expect(second.calls.onStaleWriter).not.toHaveBeenCalled();
  });

  it("passes the reason of a refusal to onError (archived section, archived lab)", () => {
    vi.stubGlobal("WebSocket", FakeSocket);
    const first = handlers();
    startRun("ws://x/run", START, first.given);
    FakeSocket.last!.serverSends({ type: "error", reason: "section_archived", message: "That section is archived." });
    expect(first.calls.onError).toHaveBeenCalledWith("That section is archived.", "section_archived");
    expect(first.calls.onStaleWriter).not.toHaveBeenCalled();

    const second = handlers();
    startRun("ws://x/run", START, second.given);
    FakeSocket.last!.serverSends({ type: "error", reason: "lab_archived", message: "This lab is archived." });
    expect(second.calls.onError).toHaveBeenCalledWith("This lab is archived.", "lab_archived");
  });
});
