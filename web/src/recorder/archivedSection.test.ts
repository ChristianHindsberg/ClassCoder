import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, errorReason, isSectionGone, workClosedReason, type ClientEvent, type EventBatchResult } from "../api";
import { closedNotice } from "../pages/labSections";
import { EventQueue, flushBriefly, flushStoredQueue, loadStoredQueue, type SendBatch, type StorageLike } from "./queue";
import { recoverFromConflict } from "./resync";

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

function refusal(status: number, reason: string, message = reason): ApiError {
  return new ApiError(status, message, { reason, message });
}

/**
 * Like receive_events after the change: events naming an archived section of the same lab are
 * stored like any other. New client_seq values are stored in order, a resend that differs from the
 * stored event is a 409 conflicting_resend, and `closed` makes every request a 403.
 */
function fakeServer() {
  const stored: ClientEvent[] = [];
  const state = { closed: null as string | null, failAfterStoring: false };
  const send = vi.fn<SendBatch>(async (_id, _session, events): Promise<EventBatchResult> => {
    if (state.closed) throw refusal(403, state.closed, "This lab is archived and takes no more work.");
    for (const event of events) {
      const earlier = stored.find((item) => item.client_seq === event.client_seq);
      if (earlier) {
        if (JSON.stringify(earlier) !== JSON.stringify(event)) {
          throw new ApiError(409, "conflicting_resend", { reason: "conflicting_resend", last_client_seq: stored.length });
        }
        continue;
      }
      const last = stored.length ? stored[stored.length - 1].client_seq : 0;
      if (event.client_seq === last + 1) stored.push(event);
    }
    if (state.failAfterStoring) {
      // Stored, but the answer is lost on the way back (the next send resends the same events).
      state.failAfterStoring = false;
      throw new ApiError(0, "Network error");
    }
    return { last_client_seq: stored.length ? stored[stored.length - 1].client_seq : 0, stored: events.length };
  });
  return { stored, send, state };
}

function makeQueue(
  send: SendBatch,
  options: {
    storage?: StorageLike | null;
    onSectionGone?: (id: number) => void;
    onConflict?: () => void;
    onClosed?: (reason: string) => void;
  } = {},
) {
  return new EventQueue({
    workspaceId: 1,
    writerSession: "w1",
    lastClientSeq: 0,
    storage: options.storage ?? null,
    storageKey: "k",
    send,
    now: () => 1000,
    onSectionGone: options.onSectionGone,
    onConflict: options.onConflict,
    onClosed: options.onClosed,
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("events of an archived section", () => {
  it("are sent unchanged, with the section they were recorded in", async () => {
    const server = fakeServer();
    const onSectionGone = vi.fn();
    const queue = makeQueue(server.send, { onSectionGone });
    queue.record("edit", { file: "main.py", changes: [{ offset: 0, length: 0, text: "a" }] }, 3);
    queue.record("edit", { file: "main.py", changes: [{ offset: 1, length: 0, text: "b" }] }, 7);
    queue.record("focus_lost", {}, 7);

    expect(await queue.flush()).toBe(true);
    expect(server.stored.map((event) => event.section_id)).toEqual([3, 7, 7]);
    expect(server.stored).toEqual(
      expect.arrayContaining([expect.objectContaining({ client_seq: 2, section_id: 7, type: "edit" })]),
    );
    expect(onSectionGone).not.toHaveBeenCalled();
    expect(queue.getStatus()).toMatchObject({ rejected: 0, conflict: null, closed: null });
  });

  it("resends exactly the same events after a lost answer (no conflicting_resend)", async () => {
    const server = fakeServer();
    const onConflict = vi.fn();
    const queue = makeQueue(server.send, { onConflict });
    queue.record("edit", { file: "main.py", changes: [{ offset: 0, length: 0, text: "a" }] }, 7);
    queue.record("paste", { file: "main.py", text: "a" }, 7);
    server.state.failAfterStoring = true;
    expect(await queue.flush()).toBe(false);
    expect(queue.getStatus().failing).toBe(true);
    // The section is archived now; the page moves the student, but the pending events stay as they were.
    queue.record("section_switch", { from: null, to: 3, reason: "section_archived", archived_section_id: 7 }, 3);
    expect(queue.pendingEvents().map((event) => event.section_id)).toEqual([7, 7, 3]);
    expect(await queue.flush()).toBe(true);
    expect(onConflict).not.toHaveBeenCalled();
    expect(server.stored.map((event) => [event.client_seq, event.section_id])).toEqual([
      [1, 7],
      [2, 7],
      [3, 3],
    ]);
    // The resent batch held the first two events exactly as sent the first time.
    expect(server.send.mock.calls[1][2].slice(0, 2)).toEqual(server.send.mock.calls[0][2]);
  });

  it("reports a section refusal by reason and never rewrites the event", async () => {
    // An older server still refuses events of an archived section.
    const send = vi.fn<SendBatch>(async (_id, _session, events) => {
      if (events.some((event) => event.section_id === 7)) throw refusal(400, "section_archived", "That section is archived.");
      return { last_client_seq: events[events.length - 1].client_seq, stored: events.length };
    });
    const onSectionGone = vi.fn();
    const queue = makeQueue(send, { onSectionGone });
    queue.record("focus_lost", {}, 7);
    queue.record("focus_gained", {}, 3);
    expect(await queue.flush()).toBe(true);
    expect(onSectionGone).toHaveBeenCalledWith(7);
    // The refused focus event is dropped like any invalid event; none was sent without its section.
    expect(send.mock.calls.every(([, , events]) => events.every((event) => event.section_id !== null))).toBe(true);
    // A race with the archiving, not a bad event: no permanent "events refused" warning.
    expect(queue.getStatus().rejected).toBe(0);
  });

  it("reports the archived sections the events response lists, and tolerates the field missing", async () => {
    const responses: EventBatchResult[] = [
      { last_client_seq: 1, stored: 1, archived_section_ids: [7, 9] },
      { last_client_seq: 2, stored: 1, archived_section_ids: [] },
      { last_client_seq: 3, stored: 1 },
    ];
    const send = vi.fn<SendBatch>(async () => responses.shift()!);
    const onArchivedSections = vi.fn();
    const queue = new EventQueue({
      workspaceId: 1,
      writerSession: "w1",
      lastClientSeq: 0,
      storage: null,
      storageKey: "k",
      send,
      now: () => 1000,
      onArchivedSections,
    });
    for (let index = 0; index < 3; index++) {
      queue.record("focus_lost", {}, 7);
      expect(await queue.flush()).toBe(true);
    }
    expect(onArchivedSections).toHaveBeenCalledTimes(1);
    expect(onArchivedSections).toHaveBeenCalledWith([7, 9]);
    expect(queue.getStatus()).toMatchObject({ rejected: 0, pending: 0 });
  });

  it("does not take an old message text for a section refusal", async () => {
    const send = vi.fn<SendBatch>(async () => {
      throw new ApiError(400, "That section is archived.", "That section is archived.");
    });
    const onSectionGone = vi.fn();
    const queue = makeQueue(send, { onSectionGone });
    queue.record("focus_lost", {}, 7);
    await queue.flush();
    expect(onSectionGone).not.toHaveBeenCalled();
  });

  it("still treats other 400s for a file event as a conflict", async () => {
    const send = vi.fn<SendBatch>(async () => {
      throw new ApiError(400, "Not an allowed file name: 'a b'");
    });
    const onConflict = vi.fn();
    const onSectionGone = vi.fn();
    const queue = makeQueue(send, { onConflict, onSectionGone });
    queue.record("file_create", { file: "a b", content: "" }, 7);
    expect(await queue.flush()).toBe(false);
    expect(onSectionGone).not.toHaveBeenCalled();
    expect(onConflict.mock.calls[0][0].reason).toBe("file_event_refused");
  });

  it("recognises refusals by their reason code", () => {
    expect(isSectionGone(refusal(400, "section_archived"))).toBe(true);
    expect(isSectionGone(refusal(400, "section_not_in_lab"))).toBe(true);
    expect(isSectionGone(refusal(403, "lab_archived"))).toBe(false);
    expect(isSectionGone(new ApiError(400, "That section is archived."))).toBe(false);
    expect(isSectionGone(new Error("section_archived"))).toBe(false);
    expect(workClosedReason(refusal(403, "lab_archived"))).toBe("lab_archived");
    expect(workClosedReason(refusal(403, "not_enrolled"))).toBe("not_enrolled");
    expect(workClosedReason(refusal(400, "section_archived"))).toBeNull();
    expect(workClosedReason(new ApiError(403, "You do not have access to this."))).toBeNull();
    expect(errorReason(new ApiError(400, "x", [{ loc: ["body"], msg: "bad" }]))).toBeNull();
  });
});

describe("a lab archived (or the student removed) mid-work", () => {
  for (const reason of ["lab_archived", "not_enrolled"] as const) {
    it(`stops for good on 403 ${reason} and keeps the events stored`, async () => {
      const server = fakeServer();
      const storage = new MemoryStorage();
      const onClosed = vi.fn();
      const onConflict = vi.fn();
      const queue = makeQueue(server.send, { storage, onClosed, onConflict });
      queue.record("edit", { file: "main.py", changes: [{ offset: 0, length: 0, text: "a" }] }, 3);
      expect(await queue.flush()).toBe(true);
      server.state.closed = reason;
      queue.record("edit", { file: "main.py", changes: [{ offset: 1, length: 0, text: "b" }] }, 3);
      queue.record("paste", { file: "main.py", text: "b" }, 3);

      expect(await queue.flush()).toBe(false);
      expect(onClosed).toHaveBeenCalledTimes(1);
      expect(onClosed).toHaveBeenCalledWith(reason);
      expect(onConflict).not.toHaveBeenCalled();
      const status = queue.getStatus();
      expect(status).toMatchObject({ closed: reason, failing: false, pending: 2, conflict: null });
      expect(queue.stopped).toBe(true);
      expect(loadStoredQueue(storage, "k")!.events.map((event) => event.client_seq)).toEqual([2, 3]);

      // No more sending: neither flush, the timer nor a page close tries again.
      const sends = server.send.mock.calls.length;
      expect(await queue.flush()).toBe(false);
      queue.start(1);
      await new Promise((resolve) => setTimeout(resolve, 10));
      queue.flushOnUnload();
      queue.stop();
      expect(server.send.mock.calls.length).toBe(sends);

      // A brief flush before Run returns at once instead of retrying.
      const sleep = vi.fn(async () => {});
      expect(await flushBriefly(queue, { sleep })).toBe(false);
      expect(sleep).not.toHaveBeenCalled();
      expect(onClosed).toHaveBeenCalledTimes(1);
    });
  }

  it("keeps stored events on the next page load when the lab is still archived", async () => {
    const server = fakeServer();
    const storage = new MemoryStorage();
    const queue = makeQueue(server.send, { storage });
    queue.record("focus_lost", {}, 3);
    server.state.closed = "lab_archived";
    await queue.flush();

    const result = await flushStoredQueue(storage, "k", server.send, { sleep: async () => {} });
    expect(result.conflict).toBeNull();
    expect(result.left?.events).toHaveLength(1);
  });

  it("can be closed from outside (autosave got lab_archived), also after a conflict", () => {
    const send = vi.fn<SendBatch>(async () => ({ last_client_seq: 0, stored: 0 }));
    const onClosed = vi.fn();
    const queue = makeQueue(send, { onClosed });
    queue.halt({ reason: "client_seq_gap", last_client_seq: null });
    queue.close("not_enrolled");
    queue.close("lab_archived");
    expect(queue.getStatus().closed).toBe("not_enrolled");
    expect(onClosed).toHaveBeenCalledTimes(1);
  });

  it("a resync that hits lab_archived keeps the events and reports closed", async () => {
    const fetch = vi.fn(async () =>
      new Response(JSON.stringify({ detail: { reason: "lab_archived", message: "This lab is archived." } }), {
        status: 403,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetch);
    const storage = new MemoryStorage();
    const send = vi.fn<SendBatch>(async () => {
      throw new ApiError(409, "gap", { reason: "client_seq_gap", last_client_seq: 0 });
    });
    const queue = makeQueue(send, { storage });
    queue.record("edit", { file: "main.py", changes: [{ offset: 0, length: 0, text: "a" }] }, 3);
    await queue.flush();
    expect(queue.getStatus().conflict?.reason).toBe("client_seq_gap");

    const result = await recoverFromConflict({
      labId: 1,
      workspaceId: 1,
      queue,
      editorFiles: { "main.py": "a" },
      sleep: async () => {},
    });
    expect(result).toEqual({ kind: "closed", reason: "lab_archived" });
    expect(fetch).toHaveBeenCalledTimes(1); // only the PUT; the workspace is not reopened
    expect(queue.getStatus().closed).toBe("lab_archived");
    expect(loadStoredQueue(storage, "k")!.events).toHaveLength(1);
  });

  it("tells the student clearly what happened", () => {
    expect(closedNotice("lab_archived", 0)).toBe("This lab was archived by your professor; your work up to now is saved.");
    expect(closedNotice("not_enrolled", 0)).toContain("You are no longer enrolled");
    expect(closedNotice("lab_archived", 2)).toContain("2 recorded events could not be sent and are kept in this browser.");
    expect(closedNotice("lab_archived", 1)).toContain("1 recorded event could not be sent and is kept");
  });
});
