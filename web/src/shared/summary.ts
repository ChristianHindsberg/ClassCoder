/** Display helpers for the facts in a summary and on the dashboard. Never a score. */

export const LEVEL_NAMES: Record<number, string> = {
  0: "Closed book",
  1: "Assigned materials",
  2: "Course tutor",
  3: "Guided assistant",
  4: "Full assistant",
};

export const EVIDENCE_NOTE =
  "A replay is evidence of how the code was written, not proof. It shows facts; people judge.";

export interface SummaryNumbers {
  active_seconds: number;
  runs: number;
  test_runs: number;
  pastes: number;
  paste_chars: number;
  ai_questions: number;
  /** Times a material was opened in the Materials panel. Missing in older summaries. */
  material_views?: number;
}

export interface SectionSummary extends SummaryNumbers {
  section_id: number | null;
}

export interface Summary {
  total: SummaryNumbers;
  sections: SectionSummary[];
}

/** 0 -> "0 min", 75 -> "1 min", 3700 -> "1 h 2 min". */
export function formatDuration(seconds: number): string {
  const minutes = Math.floor(seconds / 60);
  if (seconds > 0 && minutes === 0) return `${seconds} s`;
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  return `${hours} h ${minutes % 60} min`;
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "";
  const date = new Date(iso.endsWith("Z") || /[+-]\d\d:\d\d$/.test(iso) ? iso : iso + "Z");
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString();
}

/** Milliseconds since 1970 for a server timestamp like 2026-11-20T10:00:00.123456Z. */
export function parseServerTs(ts: string): number {
  const trimmed = ts.replace(/(\.\d{3})\d+/, "$1");
  return Date.parse(trimmed.endsWith("Z") || /[+-]\d\d:\d\d$/.test(trimmed) ? trimmed : trimmed + "Z");
}

export function plural(count: number, word: string, pluralWord = word + "s"): string {
  return `${count} ${count === 1 ? word : pluralWord}`;
}

export function sectionTitle(
  sections: { id: number; title: string }[],
  sectionId: number | null | undefined,
): string {
  if (sectionId === null || sectionId === undefined) return "No section";
  return sections.find((section) => section.id === sectionId)?.title ?? `Section ${sectionId}`;
}

/**
 * The row label in a summary table (api/app/summary.py buckets by each event's section_id; an
 * event the server wrote without a section, such as a resync or a submit, counts in the last
 * section an earlier event named). The row without a section holds what was recorded on browser
 * events that name no section before any section was named, and anything in a lab without
 * sections.
 */
export const NO_SECTION_SUMMARY_LABEL = "No section recorded (opening the lab)";

export function summarySectionLabel(
  sections: { id: number; title: string }[],
  sectionId: number | null | undefined,
): string {
  if (sectionId === null || sectionId === undefined) return NO_SECTION_SUMMARY_LABEL;
  return sectionTitle(sections, sectionId);
}

/** Same words as LOCATION_WORDS in api/app/tutor/materials.py. */
const LOCATION_WORDS: Record<string, string> = { pdf: "Page", slides: "Slide", markdown: "Section", text: "Section" };

/** "Page 3" for a PDF, "Slide 2" for PowerPoint, "Section 1" for Markdown or text. */
export function materialLocation(kind: string | null | undefined, number: number): string {
  return `${LOCATION_WORDS[kind ?? ""] ?? "Page"} ${number}`;
}
