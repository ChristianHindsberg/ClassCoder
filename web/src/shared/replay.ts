/**
 * Rebuild a workspace's files from its events. Port of api/app/replay.py; both are tested against
 * fixtures/sessions/*.json and must stay identical.
 *
 * Event types that change files:
 *   workspace_created {files}                         start state
 *   edit {file, changes: [{offset, length, text}]}    one Monaco change event; offsets refer to the
 *                                                     text before the event, so they apply end first
 *   file_create {file, content}
 *   file_delete {file}
 *   file_rename {file, new_name}
 *   resync {files}                                    server reset to the autosaved files (flagged)
 * Every other type leaves the files alone, among them section_rules (the rules in effect, written
 * by the server; api/app/section_rules.py).
 *
 * Offsets and lengths count UTF-16 code units, the unit Monaco reports (rangeOffset, rangeLength)
 * and the unit of JavaScript strings, so an emoji is 2 long. Changes in one event are applied from
 * the highest offset down; changes with the same offset keep their order (a stable sort). An edit
 * to a file that does not exist yet starts from "". A change outside the text, or one that splits
 * an emoji in half, is an error (Python fails to decode the UTF-16 in that case).
 *
 * File maps are objects without a prototype (Object.create(null)), so a name like "__proto__" or
 * "constructor" in an old log is an ordinary key, exactly like a key in a Python dict. New names
 * like those are refused by the API and the editor; old logs must still replay the same.
 */

export type Files = Record<string, string>;

/** An empty file map with no prototype. */
export function emptyFiles(): Files {
  return Object.create(null) as Files;
}

/** A copy of a file map (own keys only) as an object with no prototype. */
export function copyFiles(files: Files | null | undefined): Files {
  const copy = emptyFiles();
  if (files && typeof files === "object") {
    for (const name of Object.keys(files)) copy[name] = files[name];
  }
  return copy;
}

export interface Change {
  offset: number;
  length: number;
  text: string;
}

export interface ReplayEvent {
  seq: number;
  type: string;
  payload: Record<string, unknown>;
}

function has(files: Files, name: string): boolean {
  return Object.prototype.hasOwnProperty.call(files, name);
}

const LONE_SURROGATE = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/;

/** False if the text has half of a surrogate pair, which UTF-16 encoding in Python rejects. */
export function isWellFormed(text: string): boolean {
  return !LONE_SURROGATE.test(text);
}

export function applyChanges(text: string, changes: Change[]): string {
  if (!isWellFormed(text)) throw new Error("the text is not valid Unicode");
  // Stable sort, highest offset first, like Python's sorted(..., reverse=True).
  const ordered = changes
    .map((change, index) => ({ change, index }))
    .sort((a, b) => b.change.offset - a.change.offset || a.index - b.index)
    .map((item) => item.change);
  for (const change of ordered) {
    const start = change.offset;
    const end = start + change.length;
    if (start < 0 || change.length < 0 || end > text.length) {
      throw new Error(`change at ${start} of length ${change.length} is outside a text of length ${text.length}`);
    }
    if (!isWellFormed(change.text)) throw new Error("the inserted text is not valid Unicode");
    text = text.slice(0, start) + change.text + text.slice(end);
  }
  if (!isWellFormed(text)) throw new Error("a change splits a character (an emoji) in half");
  return text;
}

export function applyEvent(files: Files, eventType: string, payload: Record<string, unknown>): Files {
  if (eventType === "workspace_created" || eventType === "resync") {
    return copyFiles(payload.files as Files);
  }
  if (eventType === "edit") {
    const file = payload.file as string;
    const current = has(files, file) ? files[file] : "";
    const updated = copyFiles(files);
    updated[file] = applyChanges(current, payload.changes as Change[]);
    return updated;
  }
  if (eventType === "file_create") {
    const content = payload.content === undefined ? "" : (payload.content as string);
    const updated = copyFiles(files);
    updated[payload.file as string] = content;
    return updated;
  }
  if (eventType === "file_delete") {
    const updated = emptyFiles();
    for (const [name, text] of Object.entries(files)) {
      if (name !== payload.file) updated[name] = text;
    }
    return updated;
  }
  if (eventType === "file_rename") {
    const oldName = payload.file as string;
    const updated = emptyFiles();
    for (const [name, text] of Object.entries(files)) {
      if (name !== oldName) updated[name] = text;
    }
    updated[payload.new_name as string] = has(files, oldName) ? files[oldName] : "";
    return updated;
  }
  return files;
}

export function replay(events: ReplayEvent[], upToSeq: number | null = null): Files {
  let files = emptyFiles();
  for (const event of events) {
    if (upToSeq !== null && event.seq > upToSeq) break;
    files = applyEvent(files, event.type, event.payload);
  }
  return files;
}

/** Order-insensitive equality of two file maps, like Python dict ==. */
export function sameFiles(a: Files | null | undefined, b: Files | null | undefined): boolean {
  if (!a || !b || typeof a !== "object" || typeof b !== "object") return false;
  const aNames = Object.keys(a);
  const bNames = Object.keys(b);
  if (aNames.length !== bNames.length) return false;
  return aNames.every((name) => has(b, name) && a[name] === b[name]);
}

/** A stretch of events whose files cannot be rebuilt: from `start` up to (not including) `end`. */
export interface BrokenStretch {
  start: number;
  end: number;
  reason: string;
}

/**
 * Files after each event, for scrubbing. Keeps a snapshot every `every` events so that
 * jumping to any event only replays a short stretch. If an event cannot be applied (a broken
 * log), the files from that event on are marked as not rebuildable instead of throwing, until the
 * next workspace_created or resync event, which sets all files again (like replay_from_last_reset
 * in api/app/replay.py).
 */
export class ReplayIndex {
  /** Files right after the event at each saved position. */
  private snapshots = new Map<number, Files>();
  readonly broken: BrokenStretch[] = [];

  constructor(
    private readonly events: ReplayEvent[],
    every = 200,
  ) {
    let files: Files | null = emptyFiles();
    for (let index = 0; index < events.length; index++) {
      const event = events[index];
      const isReset = event.type === "workspace_created" || event.type === "resync";
      if (files === null && !isReset) continue;
      if (files === null) this.broken[this.broken.length - 1].end = index;
      try {
        files = applyEvent(files ?? emptyFiles(), event.type, event.payload);
      } catch (error) {
        files = null;
        const reason = error instanceof Error ? error.message : String(error);
        this.broken.push({ start: index, end: events.length, reason });
        continue;
      }
      if (index % every === 0 || isReset) this.snapshots.set(index, files);
    }
  }

  /** The broken stretch that holds the event at position `index`, or null. */
  brokenStretchAt(index: number): BrokenStretch | null {
    return this.broken.find((stretch) => index >= stretch.start && index < stretch.end) ?? null;
  }

  /** Files right after the event at position `index` (0-based); {} before any event. */
  filesAt(index: number): Files | null {
    if (index < 0 || this.events.length === 0) return emptyFiles();
    index = Math.min(index, this.events.length - 1);
    if (this.brokenStretchAt(index)) return null;
    // Start from the latest snapshot at or before index. Every broken stretch ends at a reset
    // event, which has a snapshot, so no broken event lies between that snapshot and index.
    let snapshotPosition = -1;
    for (const position of this.snapshots.keys()) {
      if (position <= index && position > snapshotPosition) snapshotPosition = position;
    }
    let files = snapshotPosition < 0 ? emptyFiles() : this.snapshots.get(snapshotPosition)!;
    for (let position = snapshotPosition + 1; position <= index; position++) {
      files = applyEvent(files, this.events[position].type, this.events[position].payload);
    }
    return files;
  }
}
