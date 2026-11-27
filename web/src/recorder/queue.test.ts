import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ClientEvent, Workspace } from "../api";
import {
  EventQueue,
  MAX_BACKOFF_MS,
  MAX_BATCH_CHARS,
  discardLeftoverEvents,
  flushBriefly,
  flushStoredQueue,
  jsonSafe,
  loadStoredQueue,
  queueStorageKey,
  type StorageLike,
} from "./queue";
import { recoverFromConflict, withoutNul, type RecoveryResult } from "./resync";

function json(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });
}

/**
 * A fake of the API for the recorder. POST /api/workspaces/{id}/events behaves like receive_events:
 * it checks writer_session (409 stale_writer), skips stored client_seq, and answers 409 on a gap,
 * on an event that does not apply, or on a resend with different content. PUT .../files checks
 * writer_session too; GET /api/labs/{id}/workspace hands out a new writer_session every time.
 */
class FakeServer {
  stored: ClientEvent[] = [];
  lastClientSeq = 0;
  /** The writer session the server accepts (the one from the newest GET). */
  writerSession = "w0";
  sessionsHandedOut = 0;
  requests: ClientEvent[][] = [];
  /** writer_session of every events request, in order. */
  requestSessions: (string | undefined)[] = [];
  /** Every request as "METHOD path", in order. */
  calls: string[] = [];
  failNext: "network" | 500 | null = null;
  /** Events of this type are refused with 400 (invalid). */
  refuseType: string | null = null;
  /** Events of this type do not apply to the server's files: 409 event_does_not_apply. */
  doesNotApplyType: string | null = null;
  /** Answer 429 to the next n event requests, with this Retry-After (seconds) if set. */
  throttleNext = 0;
  retryAfter: string | null = null;
  /** Store the batch but lose the response, like a timeout after the server committed. */
  dropResponseNext = false;
  savedFiles: Record<string, string> | null = null;
  /** Answer the next PUT with this status and detail. */
  refuseFilesNext: { status: number; detail: unknown } | null = null;
  workspaceFailures = 0;

  fetch = vi.fn(async (url: string, init: RequestInit = {}) => {
    const method = init.method ?? "GET";
    this.calls.push(`${method} ${url}`);
    if (method === "PUT" && url.endsWith("/files")) {
      const body = JSON.parse(String(init.body)) as { writer_session?: string; files: Record<string, string> };
      if (body.writer_session !== this.writerSession) return this.stale();
      if (this.refuseFilesNext) {
        const refusal = this.refuseFilesNext;
        this.refuseFilesNext = null;
        return json({ detail: refusal.detail }, refusal.status);
      }
      this.savedFiles = body.files;
      return json({ ok: true, updated_at: "2026-11-20T10:00:00Z" });
    }
    if (method === "GET" && url.endsWith("/workspace")) {
      if (this.workspaceFailures > 0) {
        this.workspaceFailures--;
        throw new TypeError("Failed to fetch");
      }
      this.sessionsHandedOut++;
      this.writerSession = `w${this.sessionsHandedOut}`;
      const workspace: Workspace = {
        id: 5,
        lab_id: 1,
        files: this.savedFiles ?? { "main.py": "server text" },
        last_client_seq: this.lastClientSeq,
        last_seq: this.stored.length,
        submissions: [],
        writer_session: this.writerSession,
      };
      return json(workspace);
    }
    const body = JSON.parse(String(init.body)) as { writer_session?: string; events: ClientEvent[] };
    this.requests.push(body.events);
    this.requestSessions.push(body.writer_session);
    if (this.failNext === "network") {
      this.failNext = null;
      throw new TypeError("Failed to fetch");
    }
    if (this.failNext === 500) {
      this.failNext = null;
      return json({ detail: "boom" }, 500);
    }
    if (this.throttleNext > 0) {
      this.throttleNext--;
      return json({ detail: "Too many requests." }, 429, this.retryAfter ? { "Retry-After": this.retryAfter } : {});
    }
    if (body.writer_session !== this.writerSession) return this.stale();
    if (this.refuseType && body.events.some((event) => event.type === this.refuseType)) {
      return json({ detail: "An event is too large." }, 400);
    }
    let highest = this.lastClientSeq;
    let count = 0;
    const conflict = (reason: string, event: ClientEvent) => {
      this.lastClientSeq = highest;
      return json({ detail: { reason, last_client_seq: highest, client_seq: event.client_seq } }, 409);
    };
    for (const event of [...body.events].sort((a, b) => a.client_seq - b.client_seq)) {
      if (event.client_seq <= highest) {
        const earlier = this.stored.find((item) => item.client_seq === event.client_seq);
        if (earlier && JSON.stringify(earlier.payload) !== JSON.stringify(event.payload)) {
          return conflict("conflicting_resend", event);
        }
        continue;
      }
      if (event.client_seq !== highest + 1) return conflict("client_seq_gap", event);
      if (event.type === this.doesNotApplyType) return conflict("event_does_not_apply", event);
      this.stored.push(event);
      highest = event.client_seq;
      count++;
    }
    this.lastClientSeq = highest;
    if (this.dropResponseNext) {
      this.dropResponseNext = false;
      throw new TypeError("network lost after commit");
    }
    return json({ last_client_seq: this.lastClientSeq, stored: count });
  });

  private stale() {
    return json({ detail: { reason: "stale_writer", last_client_seq: this.lastClientSeq } }, 409);
  }
}

class MemoryStorage implements StorageLike {
  data = new Map<string, string>();
  getItem(key: string) {
    return this.data.get(key) ?? null;
  }
  setItem(key: string, value: string) {
    this.data.set(key, value);
  }
  removeItem(key: string) {
    this.data.delete(key);
  }
}

const KEY = queueStorageKey(1, 5);
let server: FakeServer;
let storage: MemoryStorage;
let clock = 1000;

beforeEach(() => {
  server = new FakeServer();
  storage = new MemoryStorage();
  clock = 1000;
  vi.stubGlobal("fetch", server.fetch);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function newQueue(
  lastClientSeq = 0,
  restored: ClientEvent[] = [],
  onConflict?: () => void,
  writerSession: string | null = server.writerSession,
  openedAt?: number,
) {
  return new EventQueue({
    workspaceId: 5,
    writerSession,
    lastClientSeq,
    storage,
    storageKey: KEY,
    restored,
    openedAt,
    now: () => clock++,
    onConflict,
  });
}

function reopened(result: RecoveryResult) {
  if (result.kind !== "reopened") throw new Error(`expected a reopened workspace, got ${result.kind}`);
  return result;
}

describe("recorder queue", () => {
  it("numbers events after the server's last_client_seq and sends them in order with the writer session", async () => {
    server.lastClientSeq = 41;
    const queue = newQueue(41);
    queue.record("edit", { file: "main.py", changes: [{ offset: 0, length: 0, text: "a" }] }, 3);
    queue.record("focus_lost", { reason: "window_blur" }, 3);
    queue.record("section_switch", { from: 3, to: 4 }, 4);
    expect(await queue.flush()).toBe(true);
    expect(server.stored.map((event) => event.client_seq)).toEqual([42, 43, 44]);
    expect(server.stored.map((event) => event.type)).toEqual(["edit", "focus_lost", "section_switch"]);
    expect(server.stored[2].section_id).toBe(4);
    for (const event of server.stored) expect(Number.isInteger(event.client_ts)).toBe(true);
    expect(server.fetch.mock.calls[0][0]).toBe("/api/workspaces/5/events");
    expect(server.requestSessions).toEqual(["w0"]);
    expect(queue.pendingEvents()).toEqual([]);
  });

  it("splits large events over several batches so no batch passes the server's byte limit", async () => {
    const queue = newQueue();
    const big = "x".repeat(60_000);
    for (let n = 0; n < 40; n++) queue.record("paste", { n, text: big }, null);
    expect(await queue.flush()).toBe(true);
    expect(server.requests.length).toBeGreaterThan(1);
    for (const batch of server.requests) {
      const chars = batch.reduce((sum, event) => sum + JSON.stringify(event.payload).length, 0);
      expect(chars).toBeLessThanOrEqual(MAX_BATCH_CHARS);
    }
    expect(server.stored.map((event) => event.payload.n)).toEqual([...Array(40).keys()]);
  });

  it("keeps events after a failed send and retries them in order without loss", async () => {
    const queue = newQueue();
    queue.record("edit", { n: 1 }, null);
    queue.record("edit", { n: 2 }, null);
    server.failNext = "network";
    expect(await queue.flush()).toBe(false);
    expect(queue.getStatus().failing).toBe(true);
    expect(queue.pendingEvents().length).toBe(2);
    queue.record("edit", { n: 3 }, null);
    server.failNext = 500;
    expect(await queue.flush()).toBe(false);
    expect(await queue.flush()).toBe(true);
    expect(server.stored.map((event) => event.payload.n)).toEqual([1, 2, 3]);
    expect(queue.getStatus().failing).toBe(false);
  });

  it("does not duplicate events when the server stored a batch but the response was lost", async () => {
    const queue = newQueue();
    queue.record("edit", { n: 1 }, null);
    queue.record("edit", { n: 2 }, null);
    server.dropResponseNext = true;
    expect(await queue.flush()).toBe(false);
    expect(queue.pendingEvents().length).toBe(2); // not confirmed, so kept
    queue.record("edit", { n: 3 }, null);
    expect(await queue.flush()).toBe(true);
    // The resend repeated 1 and 2 with the same content; the server skipped them by client_seq.
    expect(server.requests[1].map((event) => event.client_seq)).toEqual([1, 2, 3]);
    expect(server.stored.map((event) => event.payload.n)).toEqual([1, 2, 3]);
  });

  it("serializes flushes so each one includes everything recorded before it", async () => {
    const queue = newQueue();
    queue.record("edit", { n: 1 }, null);
    const first = queue.flush();
    queue.record("edit", { n: 2 }, null);
    const second = queue.flush();
    expect(await first).toBe(true);
    expect(await second).toBe(true);
    expect(server.stored.map((event) => event.payload.n)).toEqual([1, 2]);
  });

  it("stores pending events with their writer session and sends them with it after a reload", async () => {
    server.lastClientSeq = 10;
    const queue = newQueue(10);
    queue.record("edit", { n: 1 }, 2);
    queue.record("paste", { file: "main.py", length: 2, content: "hi", external: true }, 2);
    const stored = loadStoredQueue(storage, KEY);
    expect(stored?.events.map((event) => event.client_seq)).toEqual([11, 12]);
    expect(stored?.writer_session).toBe("w0");

    // The tab closes before the send. On the next page load the stored events go out first.
    const { left, conflict } = await flushStoredQueue(storage, KEY);
    expect(left).toBeNull();
    expect(conflict).toBeNull();
    expect(server.stored.map((event) => event.client_seq)).toEqual([11, 12]);
    expect(server.requestSessions).toEqual(["w0"]);
    expect(loadStoredQueue(storage, KEY)).toBeNull();

    // The workspace then reports last_client_seq 12, and numbering continues from there.
    const next = newQueue(server.lastClientSeq);
    expect(next.record("edit", { n: 3 }, 2).client_seq).toBe(13);
  });

  it("continues numbering after restored events the server has not stored yet", async () => {
    const restored: ClientEvent[] = [
      { client_seq: 8, type: "edit", payload: {}, client_ts: 1, section_id: null },
      { client_seq: 6, type: "edit", payload: {}, client_ts: 1, section_id: null },
      { client_seq: 4, type: "edit", payload: {}, client_ts: 1, section_id: null }, // already stored
    ];
    const queue = newQueue(5, restored);
    expect(queue.pendingEvents().map((event) => event.client_seq)).toEqual([6, 8]);
    expect(queue.record("edit", {}, null).client_seq).toBe(9);
  });

  it("keeps working when storage throws", async () => {
    const broken: StorageLike = {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("quota");
      },
      removeItem: () => {
        throw new Error("blocked");
      },
    };
    const queue = new EventQueue({ workspaceId: 5, writerSession: "w0", lastClientSeq: 0, storage: broken, storageKey: KEY });
    queue.record("edit", { n: 1 }, null);
    expect(await queue.flush()).toBe(true);
    expect(loadStoredQueue(broken, KEY)).toBeNull();
    expect(server.stored.length).toBe(1);
  });

  it("drops a refused event that does not change files, renumbers the rest, and counts a paste", async () => {
    const onConflict = vi.fn();
    const queue = newQueue(0, [], onConflict);
    queue.record("edit", { n: 1 }, null);
    queue.record("paste", { n: 2, file: "main.py", content: "x", external: true }, null);
    queue.record("focus_lost", { n: 3 }, null);
    server.refuseType = "paste";
    expect(await queue.flush()).toBe(true);
    expect(onConflict).not.toHaveBeenCalled();
    expect(server.stored.map((event) => event.payload.n)).toEqual([1, 3]);
    expect(queue.getStatus()).toMatchObject({ rejected: 1, rejectedPastes: 1, conflict: null });
    // The events after the dropped one moved down a number, so the server sees no gap.
    expect(server.stored.map((event) => event.client_seq)).toEqual([1, 2]);
    expect(queue.record("edit", { n: 4 }, null).client_seq).toBe(3);
  });

  for (const type of ["edit", "file_create", "file_delete", "file_rename"]) {
    it(`treats a 400 for a ${type} event as a conflict instead of dropping it`, async () => {
      const onConflict = vi.fn();
      const queue = newQueue(0, [], onConflict);
      queue.record("focus_lost", { n: 1 }, null);
      queue.record(type, { n: 2, file: "main.py" }, null);
      queue.record("focus_gained", { n: 3 }, null);
      server.refuseType = type;
      expect(await queue.flush()).toBe(false);
      // The event before it was isolated and stored; the refused one and everything after stay unsent.
      expect(server.stored.map((event) => event.payload.n)).toEqual([1]);
      expect(onConflict).toHaveBeenCalledTimes(1);
      expect(onConflict.mock.calls[0][0]).toEqual({ reason: "file_event_refused", last_client_seq: 1, client_seq: 2 });
      expect(queue.getStatus().rejected).toBe(0);
      expect(queue.stopped).toBe(true);
    });
  }

  it("stops for good on 409 event_does_not_apply and never resends the refused events", async () => {
    const onConflict = vi.fn();
    const queue = newQueue(0, [], onConflict);
    queue.start();
    queue.record("edit", { n: 1 }, null);
    queue.record("bad", { n: 2 }, null);
    queue.record("edit", { n: 3 }, null);
    server.doesNotApplyType = "bad";
    expect(await queue.flush()).toBe(false);
    // The server stored the event before the refused one, then stopped.
    expect(server.stored.map((event) => event.payload.n)).toEqual([1]);
    expect(onConflict).toHaveBeenCalledTimes(1);
    expect(onConflict.mock.calls[0][0]).toEqual({ reason: "event_does_not_apply", last_client_seq: 1, client_seq: 2 });
    expect(queue.stopped).toBe(true);
    const sent = server.requests.length;
    expect(await queue.flush()).toBe(false);
    queue.flushOnUnload();
    queue.record("edit", { n: 4 }, null);
    expect(server.requests.length).toBe(sent);
    expect(onConflict).toHaveBeenCalledTimes(1);
    queue.stop();
  });

  it("stops on 409 client_seq_gap", async () => {
    server.lastClientSeq = 3;
    const onConflict = vi.fn();
    const queue = newQueue(7, [], onConflict); // numbering from 8, the server expects 4
    queue.record("edit", { n: 1 }, null);
    expect(await queue.flush()).toBe(false);
    expect(onConflict.mock.calls[0][0]).toMatchObject({ reason: "client_seq_gap", last_client_seq: 3 });
    expect(server.stored).toEqual([]);
    expect(server.requests.length).toBe(1);
  });

  it("stops on 409 conflicting_resend (same client_seq, different content)", async () => {
    const first = newQueue();
    first.record("edit", { n: 1 }, null);
    await first.flush();
    // A queue that reuses client_seq 1 for other content.
    const onConflict = vi.fn();
    const second = newQueue(0, [], onConflict);
    second.record("edit", { n: "other" }, null);
    expect(await second.flush()).toBe(false);
    expect(onConflict.mock.calls[0][0]).toMatchObject({ reason: "conflicting_resend" });
    expect(server.stored.map((event) => event.payload.n)).toEqual([1]);
  });

  it("stops on 409 stale_writer and keeps its events (they are discarded on the next load)", async () => {
    const onConflict = vi.fn();
    const queue = newQueue(0, [], onConflict);
    queue.record("edit", { n: 1 }, null);
    server.writerSession = "w-other-tab";
    expect(await queue.flush()).toBe(false);
    expect(onConflict.mock.calls[0][0]).toMatchObject({ reason: "stale_writer" });
    expect(queue.stopped).toBe(true);
    expect(server.stored).toEqual([]);
    expect(await queue.flush()).toBe(false);
    expect(server.requests.length).toBe(1);
  });

  it("keeps events on 429, honours Retry-After, and never drops them", async () => {
    let now = 0;
    const queue = new EventQueue({ workspaceId: 5, writerSession: "w0", lastClientSeq: 0, storage, storageKey: KEY, now: () => now });
    queue.record("edit", { n: 1 }, null);
    server.throttleNext = 1;
    server.retryAfter = "5";
    expect(await queue.flush()).toBe(false);
    expect(queue.getStatus()).toMatchObject({ failing: true, pending: 1, rejected: 0 });
    expect(loadStoredQueue(storage, KEY)?.events.length).toBe(1);
    // Before Retry-After has passed, even an explicit flush does not send.
    now = 4000;
    expect(await queue.flush()).toBe(false);
    expect(server.requests.length).toBe(1);
    now = 5000;
    expect(await queue.flush()).toBe(true);
    expect(server.stored.map((event) => event.payload.n)).toEqual([1]);
    expect(queue.getStatus().failing).toBe(false);
  });

  it("backs off exponentially up to 30 s when the server gives no Retry-After", async () => {
    vi.useFakeTimers();
    const queue = new EventQueue({
      workspaceId: 5,
      writerSession: "w0",
      lastClientSeq: 0,
      storage,
      storageKey: KEY,
      now: () => Date.now(),
    });
    queue.start();
    queue.record("edit", { n: 1 }, null);
    server.throttleNext = 100;
    const sendTimes: number[] = [];
    const start = Date.now();
    server.fetch.mockImplementation(
      ((original) => async (url: string, init?: RequestInit) => {
        sendTimes.push(Date.now() - start);
        return original(url, init);
      })(server.fetch.getMockImplementation()!),
    );
    await vi.advanceTimersByTimeAsync(200000);
    const gaps = sendTimes.slice(1).map((time, index) => time - sendTimes[index]);
    // 2, 4, 8, 16 s, then capped at 30 s (each rounded up to the 2-second tick).
    expect(gaps.slice(0, 4)).toEqual([2000, 4000, 8000, 16000]);
    for (const gap of gaps.slice(4)) expect(gap).toBe(MAX_BACKOFF_MS);
    expect(queue.pendingEvents().length).toBe(1);
    server.throttleNext = 0;
    await vi.advanceTimersByTimeAsync(MAX_BACKOFF_MS);
    expect(server.stored.length).toBe(1);
    queue.stop();
  });

  it("sends a batch every 2 seconds", async () => {
    vi.useFakeTimers();
    const queue = newQueue();
    queue.start();
    queue.record("edit", { n: 1 }, null);
    expect(server.fetch).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(2000);
    expect(server.stored.length).toBe(1);
    queue.stop();
  });

  it("only sends whole numbers", () => {
    expect(jsonSafe({ a: 1.6, b: [2.2, "x", null, true], c: undefined, d: { e: NaN, f: 2 ** 60 } })).toEqual({
      a: 2,
      b: [2, "x", null, true],
      d: { e: null, f: null },
    });
  });
});

describe("one storage entry per workspace, shared by tabs", () => {
  it("an older tab never overwrites the entry of a tab that opened the workspace later", async () => {
    const older = newQueue(0, [], undefined, "w-old", 100);
    older.record("edit", { n: "old" }, null);
    const newer = newQueue(0, [], undefined, "w-new", 200);
    newer.record("edit", { n: "new" }, null);
    older.record("focus_lost", { n: "old again" }, null);
    const stored = loadStoredQueue(storage, KEY);
    expect(stored?.writer_session).toBe("w-new");
    expect(stored?.events.map((event) => event.payload.n)).toEqual(["new"]);
  });

  it("on load, discards stored events whose writer session is stale, and nothing else is sent", async () => {
    const old = newQueue(0, [], undefined, "w-gone", 100);
    old.record("edit", { n: 1 }, null);
    server.writerSession = "w-current";
    const { left, conflict } = await flushStoredQueue(storage, KEY);
    expect(conflict?.reason).toBe("stale_writer");
    expect(left).toBeNull();
    expect(loadStoredQueue(storage, KEY)).toBeNull();
    expect(server.requestSessions).toEqual(["w-gone"]);
    expect(server.calls.filter((call) => call.startsWith("PUT"))).toEqual([]);
  });

  it("on load, drops a stored queue the server answers with another 409", async () => {
    server.lastClientSeq = 3;
    const old = newQueue(10); // a stale queue from an earlier visit: 11 and 12, the server is at 3
    old.record("edit", { n: 1 }, null);
    old.record("edit", { n: 2 }, null);
    const { left, conflict } = await flushStoredQueue(storage, KEY);
    expect(conflict?.reason).toBe("client_seq_gap");
    expect(left).toBeNull();
    expect(loadStoredQueue(storage, KEY)).toBeNull();
    expect(server.stored).toEqual([]);
    expect(server.requests.length).toBe(1);
  });
});

describe("leftover events on page load are never sent under the new writer session", () => {
  it("retries the pre-GET flush for a while before giving up", async () => {
    const old = newQueue(0, [], undefined, "w0", 100);
    old.record("edit", { n: 1 }, null);
    server.failNext = "network";
    let now = 0;
    const sleep = vi.fn(async (ms: number) => {
      now += ms;
    });
    const { left, conflict } = await flushStoredQueue(storage, KEY, undefined, { sleep, now: () => now });
    expect(sleep).toHaveBeenCalled();
    expect(left).toBeNull();
    expect(conflict).toBeNull();
    expect(server.stored.map((event) => event.payload.n)).toEqual([1]);
  });

  it("drops what the flush could not send after the GET, and new events start after the server's number", async () => {
    const old = newQueue(0, [], undefined, "w0", 100);
    old.record("edit", { file: "main.py", changes: [{ offset: 0, length: 0, text: "typed " }] }, null);
    old.record("edit", { file: "main.py", changes: [{ offset: 6, length: 0, text: "twice" }] }, null);
    server.throttleNext = 1000; // the server keeps answering 429
    let now = 0;
    const sleep = async (ms: number) => {
      now += ms;
    };
    const { left } = await flushStoredQueue(storage, KEY, undefined, { sleep, now: () => now });
    expect(left?.events.length).toBe(2); // still stored after about 5 s of retrying
    expect(now).toBeLessThanOrEqual(5000);

    // The GET (which may have resynchronised to the autosave) hands out a new session.
    server.throttleNext = 0;
    const response = await fetch("/api/labs/1/workspace");
    const workspace = (await response.json()) as Workspace;
    expect(discardLeftoverEvents(storage, KEY, workspace.writer_session ?? null)).toBe(2);
    expect(loadStoredQueue(storage, KEY)).toBeNull();

    const fresh = newQueue(workspace.last_client_seq, [], undefined, workspace.writer_session);
    fresh.record("edit", { n: "new" }, null);
    expect(await fresh.flush()).toBe(true);
    // Only the new event reached the server; the leftovers were never replayed on top.
    expect(server.stored.map((event) => event.payload.n)).toEqual(["new"]);
    const underNewSession = server.requests.filter((_, index) => server.requestSessions[index] === workspace.writer_session);
    expect(underNewSession.flat().map((event) => event.payload.n)).toEqual(["new"]);
  });

  it("drops nothing when nothing is left, or when the entry already belongs to the new session", () => {
    expect(discardLeftoverEvents(storage, KEY, "w1")).toBe(0);
    const current = newQueue(0, [], undefined, "w1", 100);
    current.record("edit", { n: 1 }, null);
    expect(discardLeftoverEvents(storage, KEY, "w1")).toBe(0);
    expect(loadStoredQueue(storage, KEY)?.events.length).toBe(1);
  });
});

describe("flushBriefly (Run and the tutor never wait long on the network)", () => {
  it("retries a failing flush for about 5 seconds, then gives up", async () => {
    let now = 0;
    const queue = new EventQueue({ workspaceId: 5, writerSession: "w0", lastClientSeq: 0, storage, storageKey: KEY, now: () => now });
    queue.record("edit", { n: 1 }, null);
    server.throttleNext = 1000;
    const sleep = vi.fn(async (ms: number) => {
      now += ms;
    });
    expect(await flushBriefly(queue, { sleep, now: () => now })).toBe(false);
    expect(now).toBeLessThanOrEqual(5000);
    expect(now).toBeGreaterThanOrEqual(4500);
    expect(queue.pendingEvents().length).toBe(1); // kept for later
  });

  it("succeeds once the server answers again", async () => {
    let now = 0;
    const queue = new EventQueue({ workspaceId: 5, writerSession: "w0", lastClientSeq: 0, storage, storageKey: KEY, now: () => now });
    queue.record("edit", { n: 1 }, null);
    server.failNext = "network";
    const sleep = async (ms: number) => {
      now += ms;
    };
    expect(await flushBriefly(queue, { sleep, now: () => now })).toBe(true);
    expect(server.stored.length).toBe(1);
  });

  it("stops at once on a conflict", async () => {
    const queue = newQueue();
    queue.record("edit", { n: 1 }, null);
    server.writerSession = "w-other";
    const sleep = vi.fn(async () => {});
    expect(await flushBriefly(queue, { sleep })).toBe(false);
    expect(sleep).not.toHaveBeenCalled();
  });
});

describe("resync after a conflict", () => {
  it("saves the editor files with the writer session, drops the queue, reopens and continues numbering", async () => {
    const onConflict = vi.fn();
    const queue = newQueue(0, [], onConflict);
    queue.record("edit", { n: 1 }, null);
    queue.record("bad", { n: 2 }, null);
    server.doesNotApplyType = "bad";
    await queue.flush();
    expect(onConflict).toHaveBeenCalledTimes(1);
    expect(loadStoredQueue(storage, KEY)?.events.length).toBe(1); // kept until the files are saved

    server.calls = [];
    const editorFiles = { "main.py": "the student's latest text" };
    const result = reopened(
      await recoverFromConflict({ labId: 1, workspaceId: 5, queue, editorFiles, sleep: async () => {} }),
    );
    expect(server.calls).toEqual(["PUT /api/workspaces/5/files", "GET /api/labs/1/workspace"]);
    expect(server.savedFiles).toEqual(editorFiles);
    expect(result.savedFilesRefused).toBeNull();
    expect(queue.pendingEvents()).toEqual([]);
    expect(loadStoredQueue(storage, KEY)).toBeNull();
    expect(result.workspace.files).toEqual(editorFiles);
    expect(result.workspace.last_client_seq).toBe(1);
    expect(result.workspace.writer_session).toBe("w1");

    // The page builds a new queue from the reopened workspace; numbering continues after it.
    server.doesNotApplyType = null;
    const next = newQueue(result.workspace.last_client_seq, [], undefined, result.workspace.writer_session);
    expect(next.record("edit", { n: 3 }, null).client_seq).toBe(2);
    expect(await next.flush()).toBe(true);
    expect(server.stored.map((event) => event.payload.n)).toEqual([1, 3]);
  });

  it("recovers after a refused file event in the same way", async () => {
    const onConflict = vi.fn();
    const queue = newQueue(0, [], onConflict);
    queue.record("edit", { n: 1, file: "main.py" }, null);
    server.refuseType = "edit";
    await queue.flush();
    expect(onConflict.mock.calls[0][0].reason).toBe("file_event_refused");
    server.refuseType = null;
    const result = reopened(
      await recoverFromConflict({ labId: 1, workspaceId: 5, queue, editorFiles: { "main.py": "x" }, sleep: async () => {} }),
    );
    expect(result.workspace.files).toEqual({ "main.py": "x" });
    expect(loadStoredQueue(storage, KEY)).toBeNull();
  });

  it("replaces NUL characters before the recovery PUT", async () => {
    const queue = newQueue();
    await recoverFromConflict({
      labId: 1,
      workspaceId: 5,
      queue,
      editorFiles: { "main.py": "a\u0000b\u0000" },
      sleep: async () => {},
    });
    expect(server.savedFiles).toEqual({ "main.py": "a�b�" });
    expect(withoutNul({ "x.py": "\u0000" })["x.py"]).toBe("�");
  });

  it("tells the student why when the server refuses the files (over the size limit)", async () => {
    const queue = newQueue();
    server.refuseFilesNext = { status: 400, detail: "The workspace files are too large." };
    const big = { "main.py": "x".repeat(200_001) };
    const result = reopened(await recoverFromConflict({ labId: 1, workspaceId: 5, queue, editorFiles: big, sleep: async () => {} }));
    expect(result.savedFilesRefused).toBe(
      "Your files are larger than the 200,000 character limit; the server kept the last version it accepted.",
    );
    expect(result.workspace.files).toEqual({ "main.py": "server text" });
  });

  it("gives the server's reason for any other refusal", async () => {
    const queue = newQueue();
    server.refuseFilesNext = { status: 400, detail: "Not an allowed file name: 'a b'" };
    const result = reopened(
      await recoverFromConflict({ labId: 1, workspaceId: 5, queue, editorFiles: { "a b": "" }, sleep: async () => {} }),
    );
    expect(result.savedFilesRefused).toContain("Not an allowed file name");
    expect(result.savedFilesRefused).toContain("kept the last version it accepted");
  });

  it("does not reopen when the PUT gets stale_writer (no ping-pong between tabs)", async () => {
    const queue = newQueue();
    queue.record("edit", { n: 1 }, null);
    server.writerSession = "w-other-tab";
    server.calls = [];
    const result = await recoverFromConflict({
      labId: 1,
      workspaceId: 5,
      queue,
      editorFiles: { "main.py": "mine" },
      sleep: async () => {},
    });
    expect(result.kind).toBe("stale_writer");
    expect(server.calls).toEqual(["PUT /api/workspaces/5/files"]);
    expect(server.writerSession).toBe("w-other-tab");
  });

  it("retries the reopen after a network error and skips the PUT when there is no editor", async () => {
    const queue = newQueue(0);
    queue.record("edit", { n: 1 }, null);
    server.workspaceFailures = 2;
    const sleep = vi.fn(async () => {});
    const result = reopened(await recoverFromConflict({ labId: 1, workspaceId: 5, queue, editorFiles: null, sleep }));
    expect(server.calls.filter((call) => call.startsWith("PUT"))).toEqual([]);
    expect(server.calls.filter((call) => call.startsWith("GET")).length).toBe(3);
    expect(sleep).toHaveBeenCalledTimes(2);
    expect(result.workspace.files).toEqual({ "main.py": "server text" });
    expect(loadStoredQueue(storage, KEY)).toBeNull();
  });
});
