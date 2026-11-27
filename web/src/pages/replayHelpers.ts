/** Pure helpers for the replay viewer (kept apart from the page so they can be tested without Monaco). */
import type { ChainEvent } from "../shared/chain";
import type { Change } from "../shared/replay";
import { parseServerTs, plural } from "../shared/summary";

export type MarkerKind = "paste" | "run" | "tutor" | "resync" | "submit" | "rules" | "password_reset";

export function markerKind(event: ChainEvent): MarkerKind | null {
  if (event.type === "paste" && event.payload.external) return "paste";
  if (event.type === "run" || event.type === "test_run") return "run";
  if (event.type === "tutor_question") return "tutor";
  if (event.type === "resync") return "resync";
  if (event.type === "submit") return "submit";
  // The rules recorded when the workspace was made are the starting point, not a change.
  if (event.type === "section_rules") return "rules";
  if (event.type === "password_reset") return "password_reset";
  return null;
}

export const MARKER_LABELS: Record<MarkerKind, string> = {
  paste: "Paste from outside",
  run: "Run or test run",
  tutor: "Tutor question",
  resync: "Resync",
  submit: "Submit",
  rules: "Rules changed",
  password_reset: "Password reset",
};

const RESET_ROLES: Record<string, string> = { professor: "a professor", admin: "an admin" };

/** Who started a password reset, in plain English ("a professor", "an admin"). */
function resetBy(payload: Record<string, unknown>): string {
  return (typeof payload.by_role === "string" && RESET_ROLES[payload.by_role]) || "someone else";
}

/** One line about a password_reset event (written by the server; section_id is null). */
export function describePasswordReset(payload: Record<string, unknown>): string {
  if (payload.stage === "link_created") return `Password reset link created by ${resetBy(payload)}`;
  if (payload.stage === "link_used") return "Password reset link used: the student set a new password";
  if (payload.stage === "admin_reset") return `Password reset by ${resetBy(payload)}`;
  return "Password reset";
}

/**
 * Password resets of the account from before the workspace existed, which the server copies into
 * workspace_created.payload.password_resets ([{stage, by_role, by_user_id, course_id, at}]).
 * Missing in older logs: then an empty list. Entries that are not objects are skipped.
 */
export function earlierPasswordResets(event: ChainEvent): Record<string, unknown>[] {
  if (event.type !== "workspace_created") return [];
  const list = event.payload.password_resets;
  if (!Array.isArray(list)) return [];
  return list.filter(
    (item): item is Record<string, unknown> => item !== null && typeof item === "object" && !Array.isArray(item),
  );
}

/**
 * Password resets in a record: resets that changed the password (a link used, or an admin reset)
 * and reset links created. Counts password_reset events and the earlier resets listed in
 * workspace_created (earlier: how many of all of them happened before the lab was opened).
 */
export function countPasswordResets(events: ChainEvent[]): { resets: number; linksCreated: number; earlier: number } {
  let resets = 0;
  let linksCreated = 0;
  let earlier = 0;
  const count = (stage: unknown) => {
    if (stage === "link_created") linksCreated += 1;
    else resets += 1;
  };
  for (const event of events) {
    if (event.type === "password_reset") count(event.payload.stage);
    for (const item of earlierPasswordResets(event)) {
      count(item.stage);
      earlier += 1;
    }
  }
  return { resets, linksCreated, earlier };
}

/** A time in ms for every event; never goes backwards. */
export function eventTimes(events: ChainEvent[]): number[] {
  const times: number[] = [];
  let previous = 0;
  for (const event of events) {
    const own = event.client_ts ?? parseServerTs(event.server_ts);
    const time = Number.isFinite(own) ? Math.max(own, previous) : previous;
    times.push(time);
    previous = time;
  }
  return times;
}

/** Where an edit's inserted text ends up after the edit, as [start, end) offsets. */
export function insertedRanges(changes: Change[]): [number, number][] {
  const ascending = [...changes].sort((a, b) => a.offset - b.offset);
  const ranges: [number, number][] = [];
  let shift = 0;
  for (const change of ascending) {
    const start = change.offset + shift;
    ranges.push([start, start + change.text.length]);
    shift += change.text.length - change.length;
  }
  return ranges;
}


const RULES_REASONS: Record<string, string> = {
  section_created: "a section was added",
  section_changed: "a section's AI level or tutor code-line limit changed",
  sections_reordered: "the sections were reordered",
  section_archived: "a section was archived",
  section_restored: "a section was restored",
  lab_archived: "the lab was archived",
  lab_restored: "the lab was restored",
};

/** Why the lab's rules were recorded again, in plain English. */
export function rulesReason(reason: unknown): string {
  return (typeof reason === "string" && RULES_REASONS[reason]) || "the rules were recorded";
}

/** One line about an event, for the replay viewer. Covers every type the API and the browser record. */
export function describe(event: ChainEvent): string {
  const payload = event.payload;
  switch (event.type) {
    case "workspace_created":
      return earlierPasswordResets(event).length > 0
        ? "Workspace created. Account had a password reset before this lab was opened"
        : "Workspace created";
    case "edit":
      return `Edit in ${String(payload.file)}`;
    case "paste":
      return `${payload.external ? "Paste from outside the editor" : "Paste of text copied in the editor"} into ${String(payload.file)} (${plural(Number(payload.length), "character")})`;
    case "focus_lost":
      return "Window lost focus";
    case "focus_gained":
      return "Window got focus back";
    case "section_switch":
      return payload.reason === "section_archived" ? "Moved to another section (the section was archived)" : "Switched section";
    case "file_create":
      return `Created file ${String(payload.file)}`;
    case "file_delete":
      return `Deleted file ${String(payload.file)}`;
    case "file_rename":
      return `Renamed ${String(payload.file)} to ${String(payload.new_name)}`;
    case "run":
      return `Ran ${String(payload.entry)}`;
    case "test_run":
      return "Ran the tests";
    case "tutor_question":
      return "Asked the tutor";
    case "tutor_answer":
      if (payload.status === "declined") return "Tutor declined to answer";
      if (payload.status === "unavailable") return "Tutor was unavailable (no answer)";
      return "Tutor answered";
    case "material_view":
      return `Opened material ${typeof payload.filename === "string" ? payload.filename : `#${String(payload.material_id)}`}`;
    case "section_rules":
      return `Lab rules recorded: ${rulesReason(payload.reason)}`;
    case "submit":
      return "Submitted";
    case "resync":
      return "Resync: the server reset the files to the autosave";
    case "password_reset":
      return describePasswordReset(payload);
    default:
      return event.type;
  }
}

/** Where each tutor message's question sits in the event list (message id -> event index). */
export function tutorQuestionPositions(events: ChainEvent[]): Map<number, number> {
  const positions = new Map<number, number>();
  events.forEach((event, position) => {
    const id = event.payload.message_id;
    if (event.type === "tutor_question" && typeof id === "number" && !positions.has(id)) positions.set(id, position);
  });
  return positions;
}

/**
 * The section the student was in at this event: the nearest event at or before it that names a
 * section (its section_id, or the target of a section switch). null when none does.
 */
export function sectionAtPosition(events: ChainEvent[], position: number): number | null {
  for (let index = Math.min(position, events.length - 1); index >= 0; index--) {
    const event = events[index];
    if (event.type === "section_switch") {
      const to = event.payload.to;
      return typeof to === "number" ? to : null;
    }
    if (typeof event.section_id === "number") return event.section_id;
  }
  return null;
}

export interface RulesInEffect {
  sectionId: number;
  title: string;
  ai_level: number | null;
  tutor_code_line_limit: number | null;
  archived: boolean;
  lab_archived: boolean;
  /**
   * "recorded": from the rules entry with the greatest seq at or before the event (sinceSeq).
   * "current": the log recorded no rules up to this event, so these are the section's rules now.
   */
  source: "recorded" | "current";
  sinceSeq: number | null;
}

type RulesSection = { id?: unknown; title?: unknown; ai_level?: unknown; tutor_code_line_limit?: unknown; archived?: unknown };

function asRules(section: RulesSection, sectionId: number, labArchived: boolean, source: RulesInEffect["source"], sinceSeq: number | null): RulesInEffect {
  return {
    sectionId,
    title: typeof section.title === "string" ? section.title : `Section ${sectionId}`,
    ai_level: typeof section.ai_level === "number" ? section.ai_level : null,
    tutor_code_line_limit: typeof section.tutor_code_line_limit === "number" ? section.tutor_code_line_limit : null,
    archived: section.archived === true,
    lab_archived: labArchived,
    source,
    sinceSeq,
  };
}

/**
 * The rules that held for a section at the event with this seq: the rules_history entry with the
 * greatest seq at or before it. With no such entry (an older log, or no history at all) the
 * section's current rules are used and marked "current". null when the section is in neither.
 */
type RulesHistoryItem = { seq: number; lab_archived?: boolean | null; sections?: unknown };

export function rulesAt(
  history: RulesHistoryItem[] | undefined,
  currentSections: RulesSection[],
  seq: number,
  sectionId: number | null,
): RulesInEffect | null {
  if (sectionId === null) return null;
  let entry: RulesHistoryItem | null = null;
  for (const item of history ?? []) {
    if (typeof item.seq === "number" && item.seq <= seq && (entry === null || item.seq > entry.seq)) entry = item;
  }
  if (entry) {
    const sections = Array.isArray(entry.sections) ? (entry.sections as RulesSection[]) : [];
    const found = sections.find((section) => section && section.id === sectionId);
    return found ? asRules(found, sectionId, entry.lab_archived === true, "recorded", entry.seq) : null;
  }
  const current = currentSections.find((section) => section.id === sectionId);
  return current ? asRules(current, sectionId, false, "current", null) : null;
}
