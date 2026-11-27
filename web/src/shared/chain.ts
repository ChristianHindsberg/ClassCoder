/**
 * Hash chain over a workspace's events, identical to api/app/chain.py (format version 1).
 *
 * Each event's hash is SHA-256 (hex) over the canonical JSON of
 *   {"v": 1, "workspace_id", "seq", "section_id", "client_ts", "server_ts", "type", "payload", "prev_hash"}
 * The first event's prev_hash is 64 zeros. server_ts is the string the server wrote.
 */
import { canonicalBytes } from "./canonical";

export const HASH_VERSION = 1;
export const GENESIS_HASH = "0".repeat(64);

export interface ChainEvent {
  workspace_id: number;
  seq: number;
  section_id: number | null;
  client_ts: number | null;
  server_ts: string;
  type: string;
  payload: Record<string, unknown>;
  prev_hash: string;
  hash: string;
}

export function toHex(bytes: ArrayBuffer | Uint8Array): string {
  const view = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  return Array.from(view, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export async function sha256Hex(data: Uint8Array): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", data as BufferSource);
  return toHex(digest);
}

export async function eventHash(event: Omit<ChainEvent, "hash">): Promise<string> {
  const body = {
    v: HASH_VERSION,
    workspace_id: event.workspace_id,
    seq: event.seq,
    section_id: event.section_id,
    client_ts: event.client_ts,
    server_ts: event.server_ts,
    type: event.type,
    payload: event.payload,
    prev_hash: event.prev_hash,
  };
  return sha256Hex(canonicalBytes(body));
}

export interface ChainCheck {
  /** Every event's stored hash equals the recomputed hash. */
  hashesOk: boolean;
  /** Every seq is 1, 2, 3... and every prev_hash is the previous event's hash. */
  linksOk: boolean;
  ok: boolean;
  firstBadHashSeq: number | null;
  firstBadLinkSeq: number | null;
  /** Same meaning as the second value of verify_chain in Python. */
  firstBadSeq: number | null;
}

/** Events sorted by seq, as the server returns them. */
export async function verifyChain(events: ChainEvent[]): Promise<ChainCheck> {
  let expectedPrev = GENESIS_HASH;
  let firstBadHashSeq: number | null = null;
  let firstBadLinkSeq: number | null = null;
  let firstBadSeq: number | null = null;
  for (let index = 0; index < events.length; index++) {
    const event = events[index];
    const linkOk = event.seq === index + 1 && event.prev_hash === expectedPrev;
    let hashOk = false;
    try {
      hashOk = (await eventHash(event)) === event.hash;
    } catch {
      hashOk = false;
    }
    if (!linkOk && firstBadLinkSeq === null) firstBadLinkSeq = event.seq;
    if (!hashOk && firstBadHashSeq === null) firstBadHashSeq = event.seq;
    if ((!linkOk || !hashOk) && firstBadSeq === null) firstBadSeq = event.seq;
    expectedPrev = event.hash;
  }
  return {
    hashesOk: firstBadHashSeq === null,
    linksOk: firstBadLinkSeq === null,
    ok: firstBadSeq === null,
    firstBadHashSeq,
    firstBadLinkSeq,
    firstBadSeq,
  };
}
