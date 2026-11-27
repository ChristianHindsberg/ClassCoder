/**
 * Checks a signed replay bundle in the browser, the same checks as api/app/export.py
 * verify_bundle. Needs only the bundle and the server's Ed25519 public key.
 *
 * The signature covers the canonical JSON of every bundle field except "signature".
 *
 * The owner check compares the user_id and lab_id recorded in the first workspace_created event
 * with the bundle's student and lab. Older logs did not record them: that check is then
 * "not recorded", which is neither a pass nor a failure and does not make the bundle invalid.
 *
 * The rules history check rebuilds rules_history from the events (the section_rules of the
 * workspace_created payload, then every section_rules event), exactly like rules_history in
 * api/app/section_rules.py, and compares it with the bundle's rules_history the way Python's ==
 * compares the parsed JSON. Bundles made before rules_history existed have no such field: that
 * check is then "not recorded".
 */
import { canonicalBytes } from "./canonical";
import { GENESIS_HASH, eventHash, type ChainEvent } from "./chain";
import { replay, sameFiles, type Files } from "./replay";

export interface Bundle {
  format?: string;
  version?: number;
  exported_at?: string;
  workspace_id?: number;
  events: ChainEvent[];
  event_count: number;
  chain_head: string;
  final_files: Files;
  signature: string;
  key_id?: string;
  student?: { id?: number; name?: string; email?: string };
  lab?: { id?: number; title?: string };
  course?: { id?: number; name?: string; term?: string };
  [key: string]: unknown;
}

export interface Check {
  id:
    | "signature"
    | "event_hashes"
    | "chain_links"
    | "chain_head"
    | "event_count"
    | "final_files"
    | "owner"
    | "rules_history";
  label: string;
  ok: boolean;
  /** The data for this check is not in the bundle (an older log): neither pass nor fail. */
  notRecorded?: boolean;
  detail: string;
}

export interface VerifyResult {
  valid: boolean;
  checks: Check[];
}

export function base64ToBytes(text: string): Uint8Array {
  const binary = atob(text.replace(/\s+/g, ""));
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index++) bytes[index] = binary.charCodeAt(index);
  return bytes;
}

/**
 * Accepts the raw 32-byte key in base64 (what GET /api/export/public-key returns), the JSON
 * response itself, or a PEM "PUBLIC KEY" block. Returns the raw 32 bytes.
 */
export function parsePublicKey(input: string): Uint8Array {
  let text = input.trim();
  if (text.startsWith("{")) {
    const parsed = JSON.parse(text) as { public_key?: string };
    if (!parsed.public_key) throw new Error("The JSON has no public_key field.");
    text = parsed.public_key;
  }
  const isPem = text.includes("-----BEGIN");
  if (isPem) {
    text = text.replace(/-----BEGIN [^-]+-----/, "").replace(/-----END [^-]+-----/, "");
  }
  const bytes = base64ToBytes(text);
  if (bytes.length === 32) return bytes;
  // An SPKI-encoded Ed25519 key is 44 bytes: a fixed 12-byte header and then the raw key.
  if (bytes.length === 44) return bytes.slice(12);
  throw new Error(`An Ed25519 public key has 32 bytes; this one has ${bytes.length}.`);
}

export async function checkSignature(bundle: Record<string, unknown>, rawPublicKey: Uint8Array): Promise<boolean> {
  const unsigned: Record<string, unknown> = Object.create(null);
  for (const [key, value] of Object.entries(bundle)) {
    if (key !== "signature") unsigned[key] = value;
  }
  const key = await crypto.subtle.importKey("raw", rawPublicKey as BufferSource, { name: "Ed25519" }, false, [
    "verify",
  ]);
  const signature = base64ToBytes(String(bundle.signature ?? ""));
  return crypto.subtle.verify({ name: "Ed25519" }, key, signature as BufferSource, canonicalBytes(unsigned) as BufferSource);
}

export async function verifyBundle(bundle: Bundle, rawPublicKey: Uint8Array): Promise<VerifyResult> {
  const checks: Check[] = [];

  let signatureOk = false;
  let signatureDetail = "";
  try {
    signatureOk = await checkSignature(bundle, rawPublicKey);
    signatureDetail = signatureOk
      ? "The server's Ed25519 signature matches the bundle."
      : "The signature does not match: the bundle was changed or signed with another key.";
  } catch (error) {
    signatureDetail = `Could not check the signature: ${error instanceof Error ? error.message : String(error)}`;
  }
  checks.push({ id: "signature", label: "Signature", ok: signatureOk, detail: signatureDetail });

  const events = Array.isArray(bundle.events) ? bundle.events : [];
  let firstBadHash: number | null = null;
  let firstBadLink: number | null = null;
  let expectedPrev = GENESIS_HASH;
  for (let index = 0; index < events.length; index++) {
    const event = events[index];
    let hashOk = false;
    try {
      hashOk = (await eventHash(event)) === event.hash;
    } catch {
      hashOk = false;
    }
    if (!hashOk && firstBadHash === null) firstBadHash = event?.seq ?? index + 1;
    const linkOk = event?.seq === index + 1 && event?.prev_hash === expectedPrev;
    if (!linkOk && firstBadLink === null) firstBadLink = event?.seq ?? index + 1;
    expectedPrev = event?.hash;
  }
  checks.push({
    id: "event_hashes",
    label: "Every event hash",
    ok: Array.isArray(bundle.events) && firstBadHash === null,
    detail:
      firstBadHash === null
        ? `All ${events.length} event hashes recomputed and match.`
        : `Event ${firstBadHash} does not match its hash: its content was changed.`,
  });
  checks.push({
    id: "chain_links",
    label: "Chain links",
    ok: Array.isArray(bundle.events) && firstBadLink === null,
    detail:
      firstBadLink === null
        ? "Every event points to the hash of the one before it, numbered 1, 2, 3 without gaps."
        : `The chain breaks at event ${firstBadLink}: an event was removed, inserted or reordered.`,
  });

  const expectedHead = events.length ? events[events.length - 1].hash : GENESIS_HASH;
  checks.push({
    id: "chain_head",
    label: "Chain head",
    ok: bundle.chain_head === expectedHead,
    detail:
      bundle.chain_head === expectedHead
        ? "chain_head is the hash of the last event."
        : "chain_head is not the hash of the last event.",
  });

  checks.push({
    id: "event_count",
    label: "Event count",
    ok: bundle.event_count === events.length,
    detail: `event_count says ${String(bundle.event_count)}; the bundle holds ${events.length} events.`,
  });

  let filesOk = false;
  let filesDetail = "";
  try {
    filesOk = sameFiles(replay(events), bundle.final_files);
    filesDetail = filesOk
      ? "Replaying the events gives exactly final_files."
      : "Replaying the events does not give final_files.";
  } catch (error) {
    filesDetail = `The events could not be replayed: ${error instanceof Error ? error.message : String(error)}`;
  }
  checks.push({ id: "final_files", label: "Final files", ok: filesOk, detail: filesDetail });
  checks.push(checkOwner(bundle));
  checks.push(checkRulesHistory(bundle));

  return { valid: checks.every((check) => check.ok || check.notRecorded === true), checks };
}

/**
 * The first event must be workspace_created (every log starts with it) and says whose workspace
 * this is; it must match the bundle. Same rule as owner_check in api/app/export.py: an empty log or
 * a first event of another type fails, a start event from before the owner fields is not recorded.
 */
export function checkOwner(bundle: Bundle): Check {
  const label = "Student and lab";
  const events = Array.isArray(bundle.events) ? bundle.events : [];
  const first = events[0];
  if (!first || typeof first !== "object" || first.type !== "workspace_created") {
    return {
      id: "owner",
      label,
      ok: false,
      detail: "The log does not start with the event that creates the workspace.",
    };
  }
  const payload = (first.payload && typeof first.payload === "object" ? first.payload : {}) as Record<
    string,
    unknown
  >;
  const recordedUser = payload.user_id;
  const recordedLab = payload.lab_id;
  if (recordedUser === undefined || recordedLab === undefined) {
    return {
      id: "owner",
      label,
      ok: false,
      notRecorded: true,
      detail: "Not recorded: this log is older than the owner field, so the start event does not name the student and lab.",
    };
  }
  const studentId = bundle.student?.id;
  const labId = bundle.lab?.id;
  const ok = recordedUser === studentId && recordedLab === labId;
  return {
    id: "owner",
    label,
    ok,
    detail: ok
      ? "The first event names the same student and lab as the bundle."
      : `The first event names student ${String(recordedUser)} in lab ${String(recordedLab)}, but the bundle is for student ${String(studentId)} in lab ${String(labId)}.`,
  };
}

/** Same names as LEVEL_NAMES in api/app/section_rules.py. */
export const LEVEL_NAMES: Record<number, string> = {
  0: "Closed book",
  1: "Assigned materials",
  2: "Course tutor",
  3: "Guided assistant",
  4: "Full assistant",
};

/**
 * level_name() in api/app/section_rules.py: only a whole number (not true/false) has a name.
 *
 * Known limit: JSON.parse gives the same number for 1 and 1.0, and rounds whole numbers beyond
 * 2^53, so for such values this cannot tell what Python sees (Python: level_name(1.0) is
 * "Unknown", here it is "Assigned materials"). The server never writes either into a log: it
 * refuses decimal numbers and unsafe integers in events (app/chain.py), and ai_level is a small
 * integer column. A hand-made bundle with them already gets different event hashes in Python
 * (json.dumps writes "1.0") and here, so the two verifiers only disagree on bundles the server
 * could not have produced.
 */
export function levelName(level: unknown): string {
  if (typeof level !== "number" || !Number.isInteger(level)) return "Unknown";
  return Object.prototype.hasOwnProperty.call(LEVEL_NAMES, level) ? LEVEL_NAMES[level] : "Unknown";
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/** dict.get(key): the value, or null (None) when the key is missing. */
function getOrNull(object: Record<string, unknown>, key: string): unknown {
  return Object.prototype.hasOwnProperty.call(object, key) ? object[key] : null;
}

/**
 * rules_history(events) from api/app/section_rules.py, oldest first. Throws (like Python's
 * AttributeError) when an event is not an object.
 */
export function rulesHistory(events: unknown[]): Record<string, unknown>[] {
  const history: Record<string, unknown>[] = [];
  for (const event of events) {
    if (!isPlainObject(event)) throw new Error("an event is not an object");
    const eventPayload = getOrNull(event, "payload");
    let payload: Record<string, unknown> = isPlainObject(eventPayload) ? eventPayload : {};
    const type = getOrNull(event, "type");
    const created = getOrNull(payload, "section_rules");
    if (type === "workspace_created" && isPlainObject(created)) {
      payload = created;
    } else if (type !== "section_rules") {
      continue;
    }
    const sections = getOrNull(payload, "sections");
    const list = Array.isArray(sections) ? sections : [];
    history.push({
      seq: getOrNull(event, "seq"),
      server_ts: getOrNull(event, "server_ts"),
      reason: getOrNull(payload, "reason"),
      lab_archived: getOrNull(payload, "lab_archived"),
      sections: list.map((item) =>
        isPlainObject(item) ? { ...item, level_name: levelName(getOrNull(item, "ai_level")) } : item,
      ),
    });
  }
  return history;
}

/**
 * Python's == on parsed JSON: objects compare by their keys and values, lists in order, and
 * true/false equal 1/0 (bool is a kind of int in Python).
 */
export function pythonEqual(a: unknown, b: unknown): boolean {
  const asNumber = (value: unknown) => (typeof value === "boolean" ? (value ? 1 : 0) : value);
  if ((typeof a === "number" || typeof a === "boolean") && (typeof b === "number" || typeof b === "boolean")) {
    return asNumber(a) === asNumber(b);
  }
  if (a === null || b === null || typeof a !== "object" || typeof b !== "object") return a === b;
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    return a.every((item, index) => pythonEqual(item, b[index]));
  }
  const aKeys = Object.keys(a);
  const bObject = b as Record<string, unknown>;
  if (aKeys.length !== Object.keys(bObject).length) return false;
  return aKeys.every(
    (key) => Object.prototype.hasOwnProperty.call(bObject, key) && pythonEqual((a as Record<string, unknown>)[key], bObject[key]),
  );
}

/** The bundle's rules_history must be what its own events record (verify_bundle in api/app/export.py). */
export function checkRulesHistory(bundle: Bundle): Check {
  const label = "Rules history";
  if (!Object.prototype.hasOwnProperty.call(bundle, "rules_history")) {
    return {
      id: "rules_history",
      label,
      ok: false,
      notRecorded: true,
      detail: "Not recorded: this bundle is older than the rules history field.",
    };
  }
  let ok = false;
  try {
    if (!Array.isArray(bundle.events)) throw new Error("events is not a list");
    ok = pythonEqual(rulesHistory(bundle.events), bundle.rules_history);
  } catch {
    ok = false;
  }
  return {
    id: "rules_history",
    label,
    ok,
    detail: ok
      ? "rules_history is exactly the rules recorded in the events (start event and section_rules events)."
      : "rules_history differs from the rules recorded in the events.",
  };
}
