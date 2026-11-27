/** File name rules for the editor, kept apart from Monaco so they can be tested. */

// Same rules as api/app/files.py and the runner: the whole name must match (a JavaScript "$"
// without the m flag only matches at the very end, so a trailing newline is refused too), and
// names that mean something special to JavaScript objects are refused.
export const FILE_NAME = /^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$/;
export const RESERVED_FILE_NAMES = new Set(["__proto__", "constructor", "prototype"]);
export const MAX_FILES = 20;

export function fileNameProblem(name: string, existing: string[]): string | null {
  if (!FILE_NAME.test(name) || name === "." || name === "..") {
    return "Use letters, digits, _ . - (up to 64 characters), starting with a letter, digit or _.";
  }
  if (RESERVED_FILE_NAMES.has(name)) return `${name} cannot be used as a file name.`;
  if (existing.includes(name)) return `There is already a file called ${name}.`;
  return null;
}
