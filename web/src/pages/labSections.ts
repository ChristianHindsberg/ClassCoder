/** Pure helpers for a student's lab when its sections change while it is open (a section archived). */

export interface SectionChoice {
  /** The section to be in now (null: the lab has no open sections left). */
  sectionId: number | null;
  /** True when the student must leave the section they were in. */
  moved: boolean;
}

/** Stay in the current section if it is still there, else go to the first one available. */
export function sectionAfterRefresh(sections: { id: number }[], currentId: number | null): SectionChoice {
  if (currentId !== null && sections.some((section) => section.id === currentId)) {
    return { sectionId: currentId, moved: false };
  }
  const first = sections[0]?.id ?? null;
  return { sectionId: first, moved: first !== currentId };
}

/** The short notice shown after a move. */
export function movedNotice(oldTitle: string | null, newTitle: string | null): string {
  const what = oldTitle ? `The section "${oldTitle}"` : "Your section";
  if (newTitle === null) {
    return `${what} was archived by your professor, and this lab has no other open section. Your files and record are kept.`;
  }
  return `${what} was archived by your professor, so you were moved to "${newTitle}". Your files and record are kept.`;
}

/** The read-only notice when the lab takes no more work (403 lab_archived or not_enrolled). */
export function closedNotice(reason: "lab_archived" | "not_enrolled", unsentEvents: number): string {
  const first =
    reason === "lab_archived"
      ? "This lab was archived by your professor; your work up to now is saved."
      : "You are no longer enrolled in this course; your work up to now is saved. You can still open your replay.";
  if (unsentEvents === 0) return first;
  const what = unsentEvents === 1 ? "1 recorded event" : `${unsentEvents} recorded events`;
  return `${first} ${what} could not be sent and ${unsentEvents === 1 ? "is" : "are"} kept in this browser.`;
}

/**
 * The tutor box after an answer arrived. `sent` is the box's text when the question was sent.
 * Unchanged: empty it. Text added after the sent question: keep only the new part. Edited in
 * another way: keep everything the student typed.
 */
export function questionAfterAnswer(current: string, sent: string): string {
  if (current === sent) return "";
  if (current.startsWith(sent)) return current.slice(sent.length).replace(/^\s+/, "");
  return current;
}
