/**
 * Records what happens in the editor:
 *   edit {file, changes: [{offset, length, text}]}   every Monaco change event, as it comes, so
 *                                                   undo, redo, paste and multi-cursor edits are
 *                                                   all captured exactly
 *   paste {file, length, content, external}         external is false only when the text equals
 *                                                   something copied or cut in the editor recently
 *   focus_lost / focus_gained {reason}              window blur/focus and tab visibility
 * Section switches and file create/delete/rename are recorded where they happen (see
 * editor/WorkspaceFiles.ts and the lab page), through the same queue.
 */
import type * as Monaco from "monaco-editor/editor/editor.api";

import { ClipboardTracker, normalizeClipboardText } from "./clipboard";
import type { EventQueue } from "./queue";

export interface RecordingContext {
  queue: EventQueue;
  currentSection: () => number | null;
}

const NUL = /\u0000/g;
const REPLACEMENT = "�";

/**
 * One listener per model. The file name of a model never changes (a rename makes a new model).
 *
 * The server refuses NUL characters. If a change inserts one (a paste of binary text, say), the
 * edit is recorded with U+FFFD in its place, and right after the change the model's NULs are
 * replaced with U+FFFD as well, without recording that replacement (the recorded edit already has
 * the U+FFFD, and both characters are one UTF-16 unit, so every offset stays the same). So no edit
 * with a NUL is ever sent, and the record and the editor stay identical.
 */
export function recordModelEdits(
  model: Monaco.editor.ITextModel,
  fileName: string,
  context: RecordingContext,
  afterEdit?: () => void,
): Monaco.IDisposable {
  let replacingNul = false;
  const replaceNul = () => {
    if (model.isDisposed()) return;
    const text = model.getValue();
    const edits: Monaco.editor.IIdentifiedSingleEditOperation[] = [];
    for (let offset = text.indexOf("\u0000"); offset !== -1; offset = text.indexOf("\u0000", offset + 1)) {
      const start = model.getPositionAt(offset);
      const end = model.getPositionAt(offset + 1);
      edits.push({
        range: { startLineNumber: start.lineNumber, startColumn: start.column, endLineNumber: end.lineNumber, endColumn: end.column },
        text: REPLACEMENT,
      });
    }
    if (edits.length === 0) return;
    replacingNul = true;
    try {
      model.applyEdits(edits);
    } finally {
      replacingNul = false;
    }
  };

  return model.onDidChangeContent((event) => {
    if (replacingNul) return;
    let hasNul = false;
    context.queue.record(
      "edit",
      {
        file: fileName,
        changes: event.changes.map((change) => {
          if (change.text.includes("\u0000")) hasNul = true;
          return { offset: change.rangeOffset, length: change.rangeLength, text: change.text.replace(NUL, REPLACEMENT) };
        }),
      },
      context.currentSection(),
    );
    afterEdit?.();
    // Not inside the change event itself: Monaco is still delivering it to other listeners.
    if (hasNul) queueMicrotask(replaceNul);
  });
}

/** The text a copy or cut takes from the editor right now, like Monaco's own clipboard logic. */
export function textBeingCopied(editor: Monaco.editor.ICodeEditor): string {
  const model = editor.getModel();
  const selections = editor.getSelections() ?? [];
  if (!model || selections.length === 0) return "";
  const ordered = [...selections].sort(
    (a, b) => a.startLineNumber - b.startLineNumber || a.startColumn - b.startColumn,
  );
  const withText = ordered.filter((selection) => !selection.isEmpty());
  if (withText.length > 0) {
    return withText.map((selection) => model.getValueInRange(selection)).join("\n");
  }
  // Empty selection: Monaco copies the whole line, including its line break.
  const lines = [...new Set(ordered.map((selection) => selection.positionLineNumber))];
  return lines.map((line) => model.getLineContent(line) + "\n").join("");
}

const PASTE_TEXT_FRESH_MS = 2000;

/**
 * Copy/cut tracking and paste recording for one editor. fileOf maps the editor's current model to
 * its file name. Returns a function that removes the listeners.
 */
export function recordEditorClipboard(
  editor: Monaco.editor.ICodeEditor,
  context: RecordingContext,
  tracker: ClipboardTracker,
  fileOf: (model: Monaco.editor.ITextModel) => string | null,
): () => void {
  const node = editor.getDomNode();
  let pastedText: string | null = null;
  let pastedAt = 0;

  const beforeCopy = () => {
    if (editor.hasTextFocus()) tracker.remember(textBeingCopied(editor));
  };
  const afterCopy = (event: ClipboardEvent) => {
    // Monaco has written the clipboard by now; remember exactly what it wrote as well.
    const text = event.clipboardData?.getData("text/plain");
    if (text) tracker.remember(text);
  };
  const onDomPaste = (event: ClipboardEvent) => {
    pastedText = event.clipboardData?.getData("text/plain") ?? null;
    pastedAt = Date.now();
  };
  // Dropping text from outside would insert it without a paste event, so it is not accepted.
  // (Monaco's own drag and drop of a selection uses mouse events and keeps working.)
  const blockDrop = (event: DragEvent) => {
    event.preventDefault();
    event.stopPropagation();
    if (event.dataTransfer) event.dataTransfer.dropEffect = "none";
  };

  if (node) {
    node.addEventListener("copy", beforeCopy, true);
    node.addEventListener("cut", beforeCopy, true);
    // The context menu's Copy and Cut may use the async clipboard API, which fires no copy event,
    // so the selection is remembered when the menu opens.
    node.addEventListener("contextmenu", beforeCopy, true);
    node.addEventListener("copy", afterCopy);
    node.addEventListener("cut", afterCopy);
    node.addEventListener("paste", onDomPaste, true);
    node.addEventListener("dragover", blockDrop, true);
    node.addEventListener("drop", blockDrop, true);
  }

  const pasteListener = editor.onDidPaste((event) => {
    const model = editor.getModel();
    if (!model) return;
    const file = fileOf(model);
    if (!file) return;
    let content = event.clipboardEvent?.clipboardData?.getData("text/plain") || null;
    if (content === null && pastedText !== null && Date.now() - pastedAt < PASTE_TEXT_FRESH_MS) {
      content = pastedText;
    }
    if (content === null) content = model.getValueInRange(event.range);
    // The editor inserts pasted text with LF line endings; record it the same way.
    content = normalizeClipboardText(content);
    pastedText = null;
    context.queue.record(
      "paste",
      { file, length: content.length, content, external: !tracker.isInternal(content) },
      context.currentSection(),
    );
  });

  return () => {
    pasteListener.dispose();
    if (node) {
      node.removeEventListener("copy", beforeCopy, true);
      node.removeEventListener("cut", beforeCopy, true);
      node.removeEventListener("contextmenu", beforeCopy, true);
      node.removeEventListener("copy", afterCopy);
      node.removeEventListener("cut", afterCopy);
      node.removeEventListener("paste", onDomPaste, true);
      node.removeEventListener("dragover", blockDrop, true);
      node.removeEventListener("drop", blockDrop, true);
    }
  };
}

/**
 * Decides which focus events to record. Window blur/focus and tab visibility changes arrive in
 * different orders in different browsers (and a tab switch fires both blur and visibilitychange),
 * so the tracker keeps the last recorded state and only reports a real transition: focus_lost
 * only when going from focused to unfocused, focus_gained only for the reverse.
 */
export class FocusTracker {
  constructor(private focused: boolean) {}

  get isFocused(): boolean {
    return this.focused;
  }

  /** The event to record for the new state, or null when nothing changed. */
  update(nowFocused: boolean): "focus_lost" | "focus_gained" | null {
    if (nowFocused === this.focused) return null;
    this.focused = nowFocused;
    return nowFocused ? "focus_gained" : "focus_lost";
  }
}

// One state for the whole page: an editor rebuilt after a resync, or a second listener, continues
// from what was last recorded instead of starting over.
let pageFocus: FocusTracker | null = null;

/** focus_lost / focus_gained from window blur/focus and tab visibility, only on real transitions. */
export function recordFocus(context: RecordingContext): () => void {
  pageFocus ??= new FocusTracker(document.visibilityState === "visible" && document.hasFocus());
  const tracker = pageFocus;
  const set = (nowFocused: boolean, reason: string) => {
    const type = tracker.update(nowFocused);
    if (type) context.queue.record(type, { reason }, context.currentSection());
  };
  const onBlur = () => set(false, "window_blur");
  const onFocus = () => set(document.visibilityState === "visible", "window_focus");
  const onVisibility = () => {
    if (document.visibilityState === "hidden") set(false, "tab_hidden");
    else set(document.hasFocus(), "tab_visible");
  };
  window.addEventListener("blur", onBlur);
  window.addEventListener("focus", onFocus);
  document.addEventListener("visibilitychange", onVisibility);
  return () => {
    window.removeEventListener("blur", onBlur);
    window.removeEventListener("focus", onFocus);
    document.removeEventListener("visibilitychange", onVisibility);
  };
}
