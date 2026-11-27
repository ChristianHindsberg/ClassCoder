/**
 * Canonical JSON, identical to api/app/chain.py canonical_json:
 *   json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
 *
 * Keys are sorted by Unicode code point (as Python sorts str), recursively. Strings are written the
 * way JSON.stringify writes them, which for valid Unicode text matches Python with ensure_ascii=False
 * (both escape only quote, backslash and control characters below U+0020, with the same short forms).
 * Only whole numbers are allowed: events never hold floats, so a float is a bug and throws.
 */

export type JsonValue = null | boolean | number | string | JsonValue[] | { [key: string]: JsonValue };

/** Compares two strings by code point, like Python's sorted() on str. */
export function compareCodePoints(a: string, b: string): number {
  const left = Array.from(a);
  const right = Array.from(b);
  const length = Math.min(left.length, right.length);
  for (let index = 0; index < length; index++) {
    const difference = left[index].codePointAt(0)! - right[index].codePointAt(0)!;
    if (difference !== 0) return difference;
  }
  return left.length - right.length;
}

export function canonicalJson(value: unknown): string {
  if (value === null) return "null";
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") {
    if (!Number.isSafeInteger(value)) {
      throw new Error(`Only whole numbers can be hashed, got ${value}`);
    }
    return String(value);
  }
  if (typeof value === "string") return JSON.stringify(value);
  if (Array.isArray(value)) return "[" + value.map(canonicalJson).join(",") + "]";
  if (typeof value === "object") {
    const record = value as Record<string, unknown>;
    const keys = Object.keys(record)
      .filter((key) => record[key] !== undefined)
      .sort(compareCodePoints);
    return "{" + keys.map((key) => JSON.stringify(key) + ":" + canonicalJson(record[key])).join(",") + "}";
  }
  throw new Error(`Cannot write ${typeof value} as canonical JSON`);
}

export function canonicalBytes(value: unknown): Uint8Array {
  return new TextEncoder().encode(canonicalJson(value));
}

/** True if the value only holds strings, whole numbers, booleans, null, lists and objects. */
export function isJsonSafe(value: unknown): boolean {
  if (value === null || typeof value === "boolean" || typeof value === "string") return true;
  if (typeof value === "number") return Number.isSafeInteger(value);
  if (Array.isArray(value)) return value.every(isJsonSafe);
  if (typeof value === "object") return Object.values(value as object).every(isJsonSafe);
  return false;
}
