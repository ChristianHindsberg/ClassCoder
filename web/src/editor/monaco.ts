/**
 * Monaco, bundled locally from the monaco-editor package (no CDN), with only the features a
 * plain editor needs. Suggestions, inline completions, parameter hints, snippets, hovers and code
 * actions are not even loaded (no autocomplete at any level), and the options below turn
 * them off as well in case a feature ever gets pulled in.
 */
import * as monaco from "monaco-editor/editor/editor.api";
import EditorWorker from "monaco-editor/editor/editor.worker?worker";

import "monaco-editor/features/codicon/register";
import "monaco-editor/features/bracketMatching/register";
import "monaco-editor/features/caretOperations/register";
import "monaco-editor/features/clipboard/register";
import "monaco-editor/features/comment/register";
import "monaco-editor/features/contextmenu/register";
import "monaco-editor/features/cursorUndo/register";
import "monaco-editor/features/dnd/register";
import "monaco-editor/features/find/register";
import "monaco-editor/features/folding/register";
import "monaco-editor/features/gotoLine/register";
import "monaco-editor/features/indentation/register";
import "monaco-editor/features/lineSelection/register";
import "monaco-editor/features/linesOperations/register";
import "monaco-editor/features/multicursor/register";
import "monaco-editor/features/readOnlyMessage/register";
import "monaco-editor/features/smartSelect/register";
import "monaco-editor/features/tokenization/register";
import "monaco-editor/features/wordHighlighter/register";
import "monaco-editor/features/wordOperations/register";
import "monaco-editor/features/wordPartOperations/register";
import "monaco-editor/languages/definitions/python/register";

globalThis.MonacoEnvironment = {
  getWorker: () => new EditorWorker(),
};

export { monaco };

export const NO_ASSIST_OPTIONS: monaco.editor.IEditorOptions = {
  quickSuggestions: false,
  suggestOnTriggerCharacters: false,
  acceptSuggestionOnEnter: "off",
  acceptSuggestionOnCommitCharacter: false,
  tabCompletion: "off",
  snippetSuggestions: "none",
  parameterHints: { enabled: false },
  inlineSuggest: { enabled: false },
  hover: { enabled: "off" },
  codeLens: false,
  lightbulb: { enabled: monaco.editor.ShowLightbulbIconMode.Off },
  inlayHints: { enabled: "off" },
  links: false,
  dropIntoEditor: { enabled: false },
  pasteAs: { enabled: false },
};

export const BASE_OPTIONS: monaco.editor.IStandaloneEditorConstructionOptions = {
  ...NO_ASSIST_OPTIONS,
  wordBasedSuggestions: "off",
  language: "python",
  theme: "vs",
  automaticLayout: true,
  autoIndent: "full",
  detectIndentation: false,
  tabSize: 4,
  insertSpaces: true,
  fontSize: 14,
  minimap: { enabled: false },
  scrollBeyondLastLine: false,
  emptySelectionClipboard: true,
  unusualLineTerminators: "off",
  renderWhitespace: "selection",
};

/** Models in this app always use "\n" line endings, so offsets match the stored text. */
export function createLfModel(text: string, uri: monaco.Uri): monaco.editor.ITextModel {
  const model = monaco.editor.createModel(text, "python", uri);
  model.setEOL(monaco.editor.EndOfLineSequence.LF);
  model.updateOptions({ tabSize: 4, insertSpaces: true });
  return model;
}
