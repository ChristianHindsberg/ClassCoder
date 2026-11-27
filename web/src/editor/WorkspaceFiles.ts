/**
 * The student's files as Monaco models. Models are created once from the files the
 * server returned, before the edit listener is attached, and are never refilled with setValue,
 * so loading a workspace never produces edit events. A rename creates a new model with the same
 * text (recorded as file_rename, not as edits).
 */
import { createLfModel, monaco } from "./monaco";
import { recordModelEdits, type RecordingContext } from "../recorder/editorRecorder";
import { emptyFiles, type Files } from "../shared/replay";
import { MAX_FILES, fileNameProblem } from "./fileNames";

export { fileNameProblem } from "./fileNames";

/** The editor only uses "\n", and the server refuses NUL characters (they become U+FFFD). */
export function normalizeText(text: string): string {
  return text.replace(/\r\n?/g, "\n").replace(/\u0000/g, "�");
}

interface OpenFile {
  model: monaco.editor.ITextModel;
  listener: monaco.IDisposable;
}

export class WorkspaceFiles {
  private open = new Map<string, OpenFile>();
  private changeCount = 0;

  constructor(
    private readonly workspaceId: number,
    initialFiles: Files,
    private readonly context: RecordingContext,
    private readonly onChange: () => void,
  ) {
    for (const name of Object.keys(initialFiles).sort()) {
      const original = initialFiles[name];
      const normalized = normalizeText(original);
      this.addModel(name, normalized);
      if (normalized !== original) {
        // Record the conversion so the replay stays exact.
        this.context.queue.record(
          "edit",
          { file: name, changes: [{ offset: 0, length: original.length, text: normalized }] },
          this.context.currentSection(),
        );
        this.changed();
      }
    }
  }

  /** Increases on every change; autosave compares it with the value at the last save. */
  get version(): number {
    return this.changeCount;
  }

  names(): string[] {
    return [...this.open.keys()].sort();
  }

  model(name: string): monaco.editor.ITextModel | null {
    return this.open.get(name)?.model ?? null;
  }

  fileOf(model: monaco.editor.ITextModel): string | null {
    for (const [name, file] of this.open) if (file.model === model) return name;
    return null;
  }

  files(): Files {
    const result = emptyFiles();
    for (const [name, file] of this.open) result[name] = file.model.getValue();
    return result;
  }

  create(name: string, content = ""): void {
    const problem = fileNameProblem(name, this.names());
    if (problem) throw new Error(problem);
    if (this.open.size >= MAX_FILES) throw new Error(`A workspace can have at most ${MAX_FILES} files.`);
    this.context.queue.record("file_create", { file: name, content }, this.context.currentSection());
    this.addModel(name, content);
    this.changed();
  }

  delete(name: string): void {
    const file = this.open.get(name);
    if (!file) return;
    if (this.open.size <= 1) throw new Error("A workspace needs at least one file.");
    this.context.queue.record("file_delete", { file: name }, this.context.currentSection());
    this.removeModel(name);
    this.changed();
  }

  rename(oldName: string, newName: string): void {
    const file = this.open.get(oldName);
    if (!file || oldName === newName) return;
    const problem = fileNameProblem(
      newName,
      this.names().filter((name) => name !== oldName),
    );
    if (problem) throw new Error(problem);
    const text = file.model.getValue();
    this.context.queue.record("file_rename", { file: oldName, new_name: newName }, this.context.currentSection());
    this.removeModel(oldName);
    this.addModel(newName, text);
    this.changed();
  }

  dispose(): void {
    for (const name of [...this.open.keys()]) this.removeModel(name);
  }

  private uri(name: string): monaco.Uri {
    return monaco.Uri.from({ scheme: "inmemory", path: `/workspace-${this.workspaceId}/${name}` });
  }

  private addModel(name: string, text: string): void {
    const uri = this.uri(name);
    monaco.editor.getModel(uri)?.dispose();
    const model = createLfModel(text, uri);
    const listener = recordModelEdits(model, name, this.context, () => this.changed());
    this.open.set(name, { model, listener });
  }

  private removeModel(name: string): void {
    const file = this.open.get(name);
    if (!file) return;
    file.listener.dispose();
    file.model.dispose();
    this.open.delete(name);
  }

  private changed(): void {
    this.changeCount += 1;
    this.onChange();
  }
}
