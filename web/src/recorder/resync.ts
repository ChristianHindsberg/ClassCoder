/**
 * Recovery after the server refused recorded events (409 event_does_not_apply, client_seq_gap,
 * conflicting_resend, or a 400/422 for an event that changes files). The same events must never
 * be sent again, so:
 *   1. the queue has already stopped sending (EventQueue does that);
 *   2. PUT the editor's current files (autosave), so the student's latest text is kept;
 *   3. drop the pending queue, in memory and in localStorage;
 *   4. GET the workspace again: its files are the authoritative start state, its last_client_seq
 *      is where numbering continues and its writer_session is new. If the autosave is newer than
 *      the log, the server records a resync event, so the replay shows the jump openly.
 * The page then rebuilds the editor from the returned files (without edit events).
 *
 * stale_writer (another tab or device opened the lab) is NOT recovered here: reopening would take
 * the lab back from the other tab, and the two would take turns forever. If the PUT gets
 * stale_writer, recovery stops and returns { kind: "stale_writer" }. If it gets lab_archived or
 * not_enrolled, the queue is closed (its events stay stored) and recovery returns { kind: "closed" }.
 *
 * On page load the same steps run without step 2 (flushStoredQueue in queue.ts; no editor yet).
 *
 * Steps that fail for a network reason, a 5xx or a 429 are retried (all steps are idempotent).
 * A PUT the server refuses (400/422, for example files over the size limit) is reported back so
 * the page can tell the student why; the server keeps the last files it accepted.
 */
import { ApiError, api, isStaleWriter, workClosedReason, type WorkClosedReason, type Workspace } from "../api";
import { copyFiles, type Files } from "../shared/replay";
import type { EventQueue } from "./queue";

export const RESYNC_NOTICE = "Your editor was re-synchronised with the server; this is noted in your replay.";
export const STALE_WRITER_MESSAGE =
  "This lab was opened in another tab or on another device. Reload this page to keep working here.";
/** Same limit as MAX_TOTAL_CHARS in api/app/files.py. */
export const MAX_TOTAL_CHARS = 200_000;

export type RecoveryResult =
  | { kind: "reopened"; workspace: Workspace; savedFilesRefused: string | null }
  | { kind: "stale_writer" }
  /** The lab was archived or the student removed meanwhile: nothing is discarded, the page goes read-only. */
  | { kind: "closed"; reason: WorkClosedReason };

export interface RecoveryOptions {
  labId: number;
  workspaceId: number;
  queue: Pick<EventQueue, "stop" | "discard" | "writerSession" | "close">;
  /** The editor's files right now, or null when there is no editor yet. */
  editorFiles: Files | null;
  /** Wait between attempts; tests pass a fake. */
  sleep?: (ms: number) => Promise<void>;
  /** Called before each retry with the error, so the page can show it. */
  onRetry?: (problem: unknown) => void;
  /** Stop retrying (the page was closed). */
  cancelled?: () => boolean;
}

/** The server refuses NUL characters; they become U+FFFD (the replacement character). */
export function withoutNul(files: Files): Files {
  const clean = copyFiles(files);
  for (const name of Object.keys(clean)) clean[name] = clean[name].replace(/\u0000/g, "�");
  return clean;
}

export function totalChars(files: Files): number {
  return Object.keys(files).reduce((sum, name) => sum + files[name].length, 0);
}

/** What to tell the student when the server refused the editor files during a resync. */
export function refusedFilesMessage(files: Files, problem: unknown): string {
  if (totalChars(files) > MAX_TOTAL_CHARS) {
    return "Your files are larger than the 200,000 character limit; the server kept the last version it accepted.";
  }
  const reason = problem instanceof Error ? problem.message : String(problem);
  return `The server did not accept your files (${reason}); it kept the last version it accepted.`;
}

function retryable(problem: unknown): boolean {
  if (!(problem instanceof ApiError)) return true;
  return problem.status === 0 || problem.status === 429 || problem.status >= 500;
}

const defaultSleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

export async function recoverFromConflict(options: RecoveryOptions): Promise<RecoveryResult> {
  const sleep = options.sleep ?? defaultSleep;
  options.queue.stop();
  const files = options.editorFiles === null ? null : withoutNul(options.editorFiles);
  let saved = files === null;
  let savedFilesRefused: string | null = null;
  let delay = 2000;
  for (;;) {
    try {
      if (!saved) {
        try {
          await api.saveFiles(options.workspaceId, options.queue.writerSession, files!);
        } catch (problem) {
          if (isStaleWriter(problem)) return { kind: "stale_writer" };
          const closed = workClosedReason(problem);
          if (closed) {
            // Keep the pending events stored: they are the only copy of the latest work.
            options.queue.close(closed);
            return { kind: "closed", reason: closed };
          }
          if (retryable(problem)) throw problem;
          console.warn("ClassCoder: the server refused the editor files during a resync", problem);
          savedFilesRefused = refusedFilesMessage(files!, problem);
        }
        saved = true;
      }
      options.queue.discard();
      const workspace = await api.openWorkspace(options.labId);
      return { kind: "reopened", workspace, savedFilesRefused };
    } catch (problem) {
      if (options.cancelled?.()) throw problem;
      if (problem instanceof ApiError && !retryable(problem)) throw problem;
      options.onRetry?.(problem);
      const wait = problem instanceof ApiError && problem.retryAfterMs !== null ? problem.retryAfterMs : delay;
      await sleep(Math.min(30000, wait));
      delay = Math.min(30000, delay * 2);
    }
  }
}
