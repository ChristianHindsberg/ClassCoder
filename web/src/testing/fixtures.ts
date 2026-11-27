/** Test helper: reads the shared fixtures in the repo root (fixtures/), written for both Python and TS. */
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

export const FIXTURES_DIR = fileURLToPath(new URL("../../../fixtures/", import.meta.url));

export function fixturePath(...parts: string[]): string {
  return join(FIXTURES_DIR, ...parts);
}

export function hasFixture(...parts: string[]): boolean {
  return existsSync(fixturePath(...parts));
}

export function readFixture(...parts: string[]): string {
  return readFileSync(fixturePath(...parts), "utf-8");
}

export function listFixtures(folder: string, extension: string): string[] {
  if (!hasFixture(folder)) return [];
  return readdirSync(fixturePath(folder))
    .filter((name) => name.endsWith(extension))
    .sort();
}
