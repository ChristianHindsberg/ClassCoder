/**
 * Remembers text copied or cut inside the editor, so a paste of that same text is marked
 * external: false (the paste rule: copying within the student's own files is not flagged).
 * Every paste is still recorded with its content either way.
 */

const KEEP_ENTRIES = 50;
const KEEP_MS = 3 * 60 * 60 * 1000;

export function normalizeClipboardText(text: string): string {
  return text.replace(/\r\n?/g, "\n");
}

export class ClipboardTracker {
  private entries: { text: string; at: number }[] = [];

  constructor(private readonly now: () => number = () => Date.now()) {}

  remember(text: string): void {
    if (!text) return;
    const normalized = normalizeClipboardText(text);
    this.entries = this.entries.filter((entry) => entry.text !== normalized);
    this.entries.push({ text: normalized, at: this.now() });
    if (this.entries.length > KEEP_ENTRIES) this.entries.shift();
  }

  /** True if this text was copied or cut inside the editor recently. */
  isInternal(text: string): boolean {
    if (!text) return false;
    const normalized = normalizeClipboardText(text);
    const cutoff = this.now() - KEEP_MS;
    this.entries = this.entries.filter((entry) => entry.at >= cutoff);
    return this.entries.some(
      (entry) =>
        entry.text === normalized ||
        // Monaco pastes a whole-line copy with its line break; a copy may also be pasted without it.
        entry.text === normalized + "\n" ||
        entry.text + "\n" === normalized,
    );
  }
}
