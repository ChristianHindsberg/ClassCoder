/**
 * The event queue of the recorder.
 *
 * - Every event gets a client_seq that strictly increases per workspace, continuing from the
 *   server's last_client_seq, plus an integer client_ts and the current section_id.
 * - Every batch carries the writer_session of the GET workspace that opened this tab's editor.
 * - Batches are POSTed every 2 seconds. A failed send (offline, 5xx, 429 too many requests) keeps
 *   the events and retries them later in the same order, backing off (Retry-After if the server
 *   sent one, else 2, 4, 8, 16, then 30 s). The server ignores any client_seq it already stored,
 *   and the queue drops events only after the server confirms them (last_client_seq), so a retry
 *   never loses or duplicates.
 * - A 400/413/422 for a single event that does not change files (focus, section switch, paste...)
 *   drops that event, and the later events move down one number so there is no gap. For an event
 *   that changes files (edit, file_create, file_delete, file_rename) that would make the server's
 *   files drift from the editor, so it is treated as a conflict instead ("file_event_refused").
 * - Events keep the section_id they were recorded with, also when that section is archived later:
 *   the server stores events of an archived section of the same lab (they record what happened).
 *   A resend is therefore always exactly the event sent before. If the server still refuses one
 *   because of its section (reason section_archived or section_not_in_lab), the page is told
 *   through onSectionGone and the event is handled like any other refused event.
 * - A 403 with reason lab_archived or not_enrolled means the workspace takes no more work at all.
 *   Retrying cannot help, so the queue stops for good (status.closed) and reports it through
 *   onClosed. The pending events are kept, in memory and in localStorage, so nothing is silently
 *   lost (they go out on a later visit if the lab is restored).
 * - A 409 means the server's log and this queue disagree: an event does not apply, client_seq has
 *   a gap, a resend has different content, or (stale_writer) another tab or device has opened the
 *   lab since. Sending the same events again would fail the same way, so the queue stops for good
 *   and reports the conflict. The lab page then either resynchronises (resync.ts) or, for
 *   stale_writer, makes the editor read-only and asks the student to reload.
 * - The pending queue is mirrored in localStorage under one key per workspace, together with its
 *   writer_session and the time its tab opened the workspace. A tab only overwrites an entry from
 *   a tab that opened the workspace earlier, so a stale tab never overwrites the current one. On
 *   the next page load the stored events are sent with their own writer_session before the
 *   workspace is opened again.
 * - Payloads only hold strings, whole numbers, booleans, null, lists and objects.
 */
import {
  ApiError,
  isSectionGone,
  postEvents,
  workClosedReason,
  type ClientEvent,
  type EventBatchResult,
  type EventConflict,
  type WorkClosedReason,
} from "../api";

export interface StorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

export type SendBatch = (
  workspaceId: number,
  writerSession: string | null,
  events: ClientEvent[],
  options: { keepalive?: boolean },
) => Promise<EventBatchResult>;

export interface StoredQueue {
  workspace_id: number;
  /** The session the events were recorded under; they are only ever sent with it. */
  writer_session: string | null;
  /** When the recording tab opened the workspace (ms); the newest tab owns the entry. */
  opened_at: number;
  events: ClientEvent[];
}

export interface QueueStatus {
  pending: number;
  /** The last send failed (offline, server error, too many requests, logged out). Events are kept and retried. */
  failing: boolean;
  lastError: string | null;
  /** Events the server refused as invalid (for example too large) and that were dropped. */
  rejected: number;
  /** Of those, pastes: the paste itself is in the editor, but its paste record is missing. */
  rejectedPastes: number;
  /** The server knows client_seq numbers this tab never sent: the lab is open somewhere else. */
  otherWriter: boolean;
  /** The server answered 409 (or refused a file event), or the queue was discarded. It never sends again. */
  conflict: EventConflict | null;
  /**
   * The server takes no more work for this workspace (lab archived, or the student is no longer
   * enrolled). The queue never sends again; the pending events stay stored.
   */
  closed: WorkClosedReason | null;
}

export const FLUSH_INTERVAL_MS = 2000;
export const MAX_BACKOFF_MS = 30000;
const MAX_BATCH = 100;
/**
 * Payload characters per batch. The server allows 5 MB of payload per minute per workspace and
 * answers 429 for a batch over that, so a batch must stay well below it or it could never be
 * delivered. One character is at most 3 UTF-8 bytes, so 1,000,000 characters stay under 3 MB.
 * A single event is at most 300 KB on the server, so a batch always holds at least one event.
 */
export const MAX_BATCH_CHARS = 1_000_000;
const REJECTED_STATUSES = new Set([400, 413, 422]);

/** Events that change the files; refusing one of them means the server's files differ. */
export const FILE_EVENT_TYPES = new Set(["edit", "file_create", "file_delete", "file_rename"]);

/** The first events to send: at most `limit` of them and MAX_BATCH_CHARS of payload, but at least one. */
export function takeBatch(pending: ClientEvent[], limit: number): ClientEvent[] {
  const batch: ClientEvent[] = [];
  let chars = 0;
  for (const event of pending) {
    if (batch.length >= limit) break;
    const size = JSON.stringify(event.payload).length;
    if (batch.length > 0 && chars + size > MAX_BATCH_CHARS) break;
    batch.push(event);
    chars += size;
  }
  return batch;
}

/** localStorage key for one user's pending events in one workspace (shared by that user's tabs). */
export function queueStorageKey(userId: number, workspaceId: number): string {
  return `classcoder:pending:u${userId}:ws${workspaceId}`;
}

/** localStorage key that remembers which workspace belongs to a lab, so the queue can be found before GET. */
export function workspacePointerKey(userId: number, labId: number): string {
  return `classcoder:workspace:u${userId}:lab${labId}`;
}

/** The key used before writer sessions (one per lab, without a session). Its events cannot be sent any more. */
export function legacyQueueStorageKey(userId: number, labId: number): string {
  return `classcoder:pending:u${userId}:lab${labId}`;
}

export function browserStorage(): StorageLike | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

export function loadStoredQueue(storage: StorageLike | null, key: string): StoredQueue | null {
  if (!storage) return null;
  try {
    const raw = storage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<StoredQueue>;
    if (typeof parsed.workspace_id !== "number" || !Array.isArray(parsed.events)) return null;
    return {
      workspace_id: parsed.workspace_id,
      writer_session: typeof parsed.writer_session === "string" ? parsed.writer_session : null,
      opened_at: typeof parsed.opened_at === "number" ? parsed.opened_at : 0,
      events: parsed.events,
    };
  } catch {
    return null;
  }
}

export function clearStoredQueue(storage: StorageLike | null, key: string): void {
  try {
    storage?.removeItem(key);
  } catch {
    // blocked storage: nothing could have been stored either
  }
}

/** The conflict in a 409 from the events endpoint, or null for any other error. */
export function eventConflict(error: unknown): EventConflict | null {
  if (!(error instanceof ApiError) || error.status !== 409) return null;
  const detail = (error.detail && typeof error.detail === "object" ? error.detail : {}) as Partial<EventConflict>;
  const conflict: EventConflict = {
    reason: typeof detail.reason === "string" ? detail.reason : "conflict",
    last_client_seq: typeof detail.last_client_seq === "number" ? detail.last_client_seq : null,
  };
  if (typeof detail.client_seq === "number") conflict.client_seq = detail.client_seq;
  return conflict;
}

/** Rounds any non-whole number and drops undefined, so a payload can always be hashed. */
export function jsonSafe(value: unknown): unknown {
  if (value === null || typeof value === "string" || typeof value === "boolean") return value;
  if (typeof value === "number") {
    // The server only accepts whole numbers within +-(2^53 - 1).
    const whole = Math.round(value);
    return Number.isSafeInteger(whole) ? whole : null;
  }
  if (Array.isArray(value)) return value.map((item) => (item === undefined ? null : jsonSafe(item)));
  if (typeof value === "object") {
    // No prototype, so a key like "__proto__" (a file name in an old log) stays an ordinary key.
    const result: Record<string, unknown> = Object.create(null);
    for (const [key, item] of Object.entries(value as Record<string, unknown>)) {
      if (item !== undefined) result[key] = jsonSafe(item);
    }
    return result;
  }
  return null;
}

export interface EventQueueOptions {
  workspaceId: number;
  /** From GET workspace; sent with every batch. null only with an older API. */
  writerSession: string | null;
  /** The server's last_client_seq for this workspace. */
  lastClientSeq: number;
  storage: StorageLike | null;
  storageKey: string;
  /** Events restored from storage that still need sending. */
  restored?: ClientEvent[];
  /** When this tab opened the workspace (ms). Defaults to now. */
  openedAt?: number;
  send?: SendBatch;
  now?: () => number;
  /** Called once when the queue stops on a conflict. */
  onConflict?: (conflict: EventConflict) => void;
  /** Called when the server refused an event because of its section (archived or not in the lab). */
  onSectionGone?: (sectionId: number) => void;
  /** Called once when the server says the workspace takes no more work (lab archived, not enrolled). */
  onClosed?: (reason: WorkClosedReason) => void;
  /**
   * Called after a send the server confirmed, with the lab's archived sections when the response
   * lists any (archived_section_ids; older APIs leave it out and this is never called).
   */
  onArchivedSections?: (sectionIds: number[]) => void;
}

export class EventQueue {
  readonly workspaceId: number;
  readonly writerSession: string | null;
  private pending: ClientEvent[];
  private nextSeq: number;
  private highestAssigned: number;
  private readonly storage: StorageLike | null;
  private readonly storageKey: string;
  private readonly openedAt: number;
  private readonly send: SendBatch;
  private readonly now: () => number;
  private readonly onConflict?: (conflict: EventConflict) => void;
  private readonly onSectionGone?: (sectionId: number) => void;
  private readonly onClosed?: (reason: WorkClosedReason) => void;
  private readonly onArchivedSections?: (sectionIds: number[]) => void;
  private chain: Promise<boolean> = Promise.resolve(true);
  private busy = false;
  private timer: ReturnType<typeof setInterval> | null = null;
  private listeners = new Set<(status: QueueStatus) => void>();
  /** Failed sends in a row, for the backoff. */
  private failures = 0;
  /** The timer does not send before this time (ms). */
  private retryAt = 0;
  /** The last failure was a 429: explicit flushes wait for retryAt too. */
  private throttled = false;
  private status: QueueStatus = {
    pending: 0,
    failing: false,
    lastError: null,
    rejected: 0,
    rejectedPastes: 0,
    otherWriter: false,
    conflict: null,
    closed: null,
  };

  constructor(options: EventQueueOptions) {
    this.workspaceId = options.workspaceId;
    this.writerSession = options.writerSession;
    this.storage = options.storage;
    this.storageKey = options.storageKey;
    this.send =
      options.send ?? ((id, session, events, sendOptions) => postEvents(id, session, events, sendOptions));
    this.now = options.now ?? (() => Date.now());
    this.openedAt = options.openedAt ?? this.now();
    this.onConflict = options.onConflict;
    this.onSectionGone = options.onSectionGone;
    this.onClosed = options.onClosed;
    this.onArchivedSections = options.onArchivedSections;
    const restored = (options.restored ?? []).filter((event) => event.client_seq > options.lastClientSeq);
    restored.sort((a, b) => a.client_seq - b.client_seq);
    this.pending = restored;
    const highestRestored = restored.length ? restored[restored.length - 1].client_seq : 0;
    this.highestAssigned = Math.max(options.lastClientSeq, highestRestored);
    this.nextSeq = this.highestAssigned + 1;
    this.save();
    this.updateStatus({});
  }

  /** Adds one event. Returns it with its client_seq. */
  record(type: string, payload: Record<string, unknown>, sectionId: number | null): ClientEvent {
    const event: ClientEvent = {
      client_seq: this.nextSeq,
      type,
      payload: jsonSafe(payload) as Record<string, unknown>,
      client_ts: Math.floor(this.now()),
      section_id: sectionId,
    };
    this.nextSeq += 1;
    this.highestAssigned = event.client_seq;
    if (!this.status.conflict) {
      // After a conflict nothing more is kept: the page resynchronises or asks for a reload.
      // After the workspace closed, events are still kept (stored, never sent by this queue).
      this.pending.push(event);
      this.save();
      this.updateStatus({});
    }
    return event;
  }

  pendingEvents(): ClientEvent[] {
    return [...this.pending];
  }

  getStatus(): QueueStatus {
    return { ...this.status };
  }

  /** True after a conflict, discard() or close(): this queue never sends again. */
  get stopped(): boolean {
    return this.status.conflict !== null || this.status.closed !== null;
  }

  onStatus(listener: (status: QueueStatus) => void): () => void {
    this.listeners.add(listener);
    listener(this.getStatus());
    return () => this.listeners.delete(listener);
  }

  /**
   * Sends everything pending, in order. Resolves true when the queue is empty afterwards.
   * Calls are serialized, so a flush always includes every event recorded before it was called.
   */
  flush(): Promise<boolean> {
    const run = () => {
      if (this.status.conflict || this.status.closed) return Promise.resolve(false);
      if (this.pending.length > 0 && this.throttled && this.now() < this.retryAt) return Promise.resolve(false);
      return this.sendAll();
    };
    this.chain = this.chain.then(run, run);
    return this.chain;
  }

  /** Starts the 2-second batch timer. */
  start(intervalMs = FLUSH_INTERVAL_MS): void {
    this.stop();
    if (this.status.conflict || this.status.closed) return;
    this.timer = setInterval(() => {
      if (!this.busy && this.pending.length > 0 && this.now() >= this.retryAt) void this.flush();
    }, intervalMs);
  }

  stop(): void {
    if (this.timer !== null) clearInterval(this.timer);
    this.timer = null;
  }

  /**
   * Drops every pending event, in memory and in storage (only if the stored entry is this
   * queue's own), and stops for good.
   */
  discard(): void {
    this.stop();
    this.pending = [];
    this.save();
    const conflict = this.status.conflict ?? { reason: "discarded", last_client_seq: null };
    this.updateStatus({ conflict, failing: false });
  }

  /**
   * The workspace takes no more work (found by the queue itself, or by an autosave, run or test
   * run that got lab_archived / not_enrolled). Stops for good; pending events stay stored.
   */
  close(reason: WorkClosedReason): void {
    if (this.status.closed) return;
    this.stop();
    this.failures = 0;
    this.retryAt = 0;
    this.throttled = false;
    console.warn("ClassCoder: the workspace takes no more work", reason);
    this.updateStatus({ closed: reason, failing: false, lastError: null });
    this.onClosed?.(reason);
  }

  /** Stops for good after a conflict found outside the queue (for example a file save got stale_writer). */
  halt(conflict: EventConflict): void {
    if (this.status.conflict) return;
    this.stop();
    this.updateStatus({ conflict, failing: false });
  }

  /**
   * Best effort when the page is closing: sends with keepalive. Events stay queued (and in
   * localStorage) until a normal response confirms them, so nothing is lost if this fails.
   */
  flushOnUnload(): void {
    if (this.pending.length === 0 || this.status.conflict || this.status.closed) return;
    const batch = takeBatch(this.pending, MAX_BATCH);
    this.send(this.workspaceId, this.writerSession, batch, { keepalive: true }).then(
      (result) => this.acknowledge(result.last_client_seq),
      () => undefined,
    );
  }

  private async sendAll(): Promise<boolean> {
    this.busy = true;
    let limit = MAX_BATCH;
    try {
      while (this.pending.length > 0) {
        const batch = takeBatch(this.pending, limit);
        let result: EventBatchResult;
        try {
          result = await this.send(this.workspaceId, this.writerSession, batch, {});
        } catch (error) {
          const status = error instanceof ApiError ? error.status : 0;
          const message = error instanceof Error ? error.message : String(error);
          const conflict = eventConflict(error);
          if (conflict) {
            // Never resend these events: they would be refused again.
            this.stopOnConflict(conflict, message);
            return false;
          }
          const closed = workClosedReason(error);
          if (closed) {
            // Lab archived or student removed: no retry can succeed. Keep the events stored.
            this.close(closed);
            return false;
          }
          if (REJECTED_STATUSES.has(status)) {
            if (batch.length > 1) {
              // Find the event the server refuses by sending one at a time.
              limit = 1;
              continue;
            }
            const refused = batch[0];
            // The server takes events of archived sections, so this should not happen; let the page
            // reload the sections anyway. The event itself is never changed and resent.
            const sectionGone = refused.section_id !== null && isSectionGone(error);
            if (sectionGone) this.onSectionGone?.(refused.section_id!);
            console.warn("ClassCoder: the server refused a recorded event", refused, message);
            if (FILE_EVENT_TYPES.has(refused.type)) {
              // Dropping it would leave the server's files different from the editor: resync instead.
              this.stopOnConflict(
                {
                  reason: "file_event_refused",
                  last_client_seq: refused.client_seq - 1,
                  client_seq: refused.client_seq,
                },
                message,
              );
              return false;
            }
            // An event that does not change files and can never be stored: drop it, keep the rest.
            this.dropRefused();
            if (sectionGone) {
              // A race with the professor archiving the section; the page moves the student and
              // says so, so this is not shown as a refused event.
              this.updateStatus({ lastError: message });
              continue;
            }
            this.updateStatus({
              rejected: this.status.rejected + 1,
              rejectedPastes: this.status.rejectedPastes + (refused.type === "paste" ? 1 : 0),
              lastError: message,
            });
            continue;
          }
          // Offline, server error, too many requests or logged out: keep everything and back off.
          this.backOff(status === 429, error instanceof ApiError ? error.retryAfterMs : null);
          this.updateStatus({ failing: true, lastError: message });
          return false;
        }
        const before = this.pending.length;
        this.acknowledge(result.last_client_seq);
        const archived = Array.isArray(result.archived_section_ids)
          ? result.archived_section_ids.filter((id): id is number => typeof id === "number")
          : [];
        if (archived.length > 0) this.onArchivedSections?.(archived);
        if (this.pending.length === before) {
          // The server did not confirm anything; try again later instead of looping.
          this.backOff(false, null);
          this.updateStatus({ failing: true, lastError: "The server did not confirm the events." });
          return false;
        }
        this.failures = 0;
        this.retryAt = 0;
        this.throttled = false;
        this.updateStatus({ failing: false, lastError: null });
      }
      return true;
    } finally {
      this.busy = false;
    }
  }

  private stopOnConflict(conflict: EventConflict, message: string): void {
    this.stop();
    if (conflict.last_client_seq !== null && conflict.reason !== "stale_writer") {
      // The server stored the events up to last_client_seq; they are confirmed.
      this.pending = this.pending.filter((event) => event.client_seq > conflict.last_client_seq!);
      this.save();
    }
    console.warn("ClassCoder: the recording stopped", conflict);
    this.updateStatus({ conflict, failing: false, lastError: message });
    this.onConflict?.(conflict);
  }

  /**
   * Drops the first pending event, which the server refused as invalid (a 400 refuses the whole
   * batch, so neither it nor any later event was stored). The later events move down one number,
   * so the server sees no gap in client_seq. Only used for events that do not change files.
   */
  private dropRefused(): void {
    const refused = this.pending.shift();
    if (!refused) return;
    this.pending = this.pending.map((event) =>
      event.client_seq > refused.client_seq ? { ...event, client_seq: event.client_seq - 1 } : event,
    );
    this.nextSeq -= 1;
    this.highestAssigned -= 1;
    this.save();
  }

  /** Waits 2, 4, 8, 16, then 30 s after failures in a row, or what Retry-After says (up to 30 s). */
  private backOff(throttled: boolean, retryAfterMs: number | null): void {
    this.failures += 1;
    const exponential = Math.min(MAX_BACKOFF_MS, FLUSH_INTERVAL_MS * 2 ** (this.failures - 1));
    const delay = retryAfterMs !== null ? Math.min(MAX_BACKOFF_MS, retryAfterMs) : exponential;
    this.retryAt = this.now() + delay;
    this.throttled = throttled;
  }

  private acknowledge(lastClientSeq: number): void {
    if (this.status.conflict || this.status.closed) return;
    this.pending = this.pending.filter((event) => event.client_seq > lastClientSeq);
    if (lastClientSeq > this.highestAssigned) {
      // Another writer used numbers this tab never sent: continue after them.
      this.highestAssigned = lastClientSeq;
      this.nextSeq = lastClientSeq + 1;
      this.updateStatus({ otherWriter: true });
    }
    this.save();
    this.updateStatus({});
  }

  /**
   * Mirrors the queue in storage. The entry is shared by every tab of this workspace; a tab only
   * writes it when the entry is its own, missing, or from a tab that opened the workspace earlier
   * (whose session the server no longer accepts).
   */
  private save(): void {
    if (!this.storage) return;
    try {
      const current = loadStoredQueue(this.storage, this.storageKey);
      const own = current !== null && current.writer_session === this.writerSession;
      if (current && !own && current.opened_at > this.openedAt) return; // a newer tab owns it
      if (this.pending.length === 0) {
        if (current) this.storage.removeItem(this.storageKey);
      } else {
        const stored: StoredQueue = {
          workspace_id: this.workspaceId,
          writer_session: this.writerSession,
          opened_at: this.openedAt,
          events: this.pending,
        };
        this.storage.setItem(this.storageKey, JSON.stringify(stored));
      }
    } catch {
      // Storage full or blocked (private mode): the in-memory queue still works.
    }
  }

  private updateStatus(changes: Partial<QueueStatus>): void {
    this.status = { ...this.status, ...changes, pending: this.pending.length };
    for (const listener of this.listeners) listener(this.getStatus());
  }
}

/**
 * Flushes, retrying for a short while (429 or offline), so an action like Run is never blocked on
 * the network for long. Resolves true when everything was sent.
 */
export async function flushBriefly(
  queue: Pick<EventQueue, "flush" | "stopped">,
  options: { timeoutMs?: number; intervalMs?: number; sleep?: (ms: number) => Promise<void>; now?: () => number } = {},
): Promise<boolean> {
  const timeoutMs = options.timeoutMs ?? 5000;
  const intervalMs = options.intervalMs ?? 500;
  const sleep = options.sleep ?? ((ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms)));
  const now = options.now ?? (() => Date.now());
  const deadline = now() + timeoutMs;
  for (;;) {
    if (await queue.flush()) return true;
    if (queue.stopped || now() + intervalMs > deadline) return false;
    await sleep(intervalMs);
  }
}

export interface StoredFlushResult {
  /** What is still stored (kept because the server could not be reached), or null. */
  left: StoredQueue | null;
  /** The server refused the stored events (409, including stale_writer): they were dropped. */
  conflict: EventConflict | null;
}

/**
 * On page load: send whatever an earlier visit left in localStorage, with the writer_session it
 * was recorded under, before the workspace is opened, so GET workspace returns files that include
 * those events. On a conflict the stored events are dropped: for stale_writer the server's
 * autosave handling covers it, for the others GET workspace gives the authoritative files (the
 * editor's recovery without saving editor files, because there is no editor yet).
 */
export async function flushStoredQueue(
  storage: StorageLike | null,
  key: string,
  send?: SendBatch,
  /** The stored events are retried for about 5 s (offline, 5xx, 429) before giving up; see flushBriefly. */
  retry: Parameters<typeof flushBriefly>[1] = {},
): Promise<StoredFlushResult> {
  const stored = loadStoredQueue(storage, key);
  if (!stored || stored.events.length === 0) return { left: stored, conflict: null };
  const queue = new EventQueue({
    workspaceId: stored.workspace_id,
    writerSession: stored.writer_session,
    openedAt: stored.opened_at,
    lastClientSeq: 0,
    storage,
    storageKey: key,
    restored: stored.events,
    send,
    now: retry.now,
  });
  await flushBriefly(queue, retry);
  const conflict = queue.getStatus().conflict;
  // discard() removes the entry only while it is still this session's (a newer tab may own it now).
  if (conflict) queue.discard();
  return { left: loadStoredQueue(storage, key), conflict };
}

/**
 * After GET workspace: drop any events still stored from an earlier writer session. They are
 * never sent under the new session, because the GET may already have resynchronised to the
 * autosave, and replaying them on top would duplicate text. Returns how many were dropped (the
 * page shows the resync notice when that is more than 0).
 */
export function discardLeftoverEvents(storage: StorageLike | null, key: string, writerSession: string | null): number {
  const leftover = loadStoredQueue(storage, key);
  if (!leftover) return 0;
  if (leftover.writer_session === writerSession && writerSession !== null) return 0;
  clearStoredQueue(storage, key);
  return leftover.events.length;
}
