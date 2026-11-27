import { describe, expect, it } from "vitest";

import { canonicalBytes } from "./canonical";
import { readFixture } from "../testing/fixtures";
import { checkRulesHistory, levelName, parsePublicKey, pythonEqual, rulesHistory, verifyBundle, type Bundle } from "./verify";

/** rules_history() from api/app/section_rules.py run on the same events (fixture plus odd shapes). */
const PYTHON_HISTORY = JSON.parse(
  '[{"seq": 1, "server_ts": null, "reason": "workspace_created", "lab_archived": false, "sections": [{"id": 11, "title": "Part 1", "position": 1, "ai_level": 0, "tutor_code_line_limit": 3, "archived": false, "level_name": "Closed book"}]}, {"seq": 3, "server_ts": null, "reason": "section_changed", "lab_archived": false, "sections": [{"id": 11, "title": "Part 1", "position": 1, "ai_level": 2, "tutor_code_line_limit": 5, "archived": false, "level_name": "Course tutor"}]}, {"seq": 5, "server_ts": null, "reason": "lab_archived", "lab_archived": true, "sections": [{"id": 11, "title": "Part 1", "position": 1, "ai_level": 2, "tutor_code_line_limit": 5, "archived": false, "level_name": "Course tutor"}]}, {"seq": 9, "server_ts": null, "reason": null, "lab_archived": null, "sections": [{"id": 1, "ai_level": true, "level_name": "Unknown"}, "odd", {"id": 2, "ai_level": 7, "level_name": "Unknown"}]}, {"seq": 11, "server_ts": null, "reason": null, "lab_archived": null, "sections": []}]',
);

const publicKey = () => parsePublicKey(readFixture("bundles", "public_key.txt"));
const bundleFixture = (name: string) => JSON.parse(readFixture("bundles", name)) as Bundle;

/** Signs a bundle with a fresh key, so a test can change a signed field and keep a valid signature. */
async function resign(bundle: Bundle): Promise<{ bundle: Bundle; key: Uint8Array }> {
  const pair = (await crypto.subtle.generateKey({ name: "Ed25519" }, true, ["sign", "verify"])) as CryptoKeyPair;
  const unsigned: Record<string, unknown> = Object.create(null);
  for (const [name, value] of Object.entries(bundle)) if (name !== "signature") unsigned[name] = value;
  const signature = new Uint8Array(
    await crypto.subtle.sign({ name: "Ed25519" }, pair.privateKey, canonicalBytes(unsigned) as BufferSource),
  );
  const key = new Uint8Array(await crypto.subtle.exportKey("raw", pair.publicKey));
  return { bundle: { ...bundle, signature: btoa(String.fromCharCode(...signature)) }, key };
}

describe("rules history rebuilt from the events (like api/app/section_rules.py)", () => {
  it("gives the same entries as Python, odd payload shapes included", () => {
    const session = JSON.parse(readFixture("sessions", "section_rules.json")) as { events: unknown[] };
    const events = [
      ...session.events,
      { seq: 9, type: "section_rules", payload: { sections: [{ id: 1, ai_level: true }, "odd", { id: 2, ai_level: 7 }] } },
      { seq: 10, type: "workspace_created", payload: { files: {} } },
      { seq: 11, type: "section_rules", payload: "nope" },
    ];
    const rebuilt = rulesHistory(events);
    expect(pythonEqual(rebuilt, PYTHON_HISTORY)).toBe(true);
    expect(rebuilt).toEqual(PYTHON_HISTORY);
  });

  it("matches the signed rules_history of the valid bundle", () => {
    const bundle = bundleFixture("valid.json");
    expect(rulesHistory(bundle.events)).toEqual(bundle.rules_history);
    expect(checkRulesHistory(bundle)).toMatchObject({ id: "rules_history", ok: true });
  });

  it("compares like Python ==", () => {
    expect(pythonEqual({ a: 1, b: [true, null] }, { b: [1, null], a: 1 })).toBe(true);
    expect(pythonEqual({ a: 1 }, { a: 1, b: null })).toBe(false);
    expect(pythonEqual([1, 2], [2, 1])).toBe(false);
    expect(pythonEqual("1", 1)).toBe(false);
    expect(pythonEqual(null, {})).toBe(false);
  });
});

describe("the rules_history check of a bundle", () => {
  it("passes the valid bundle and fails the tampered one", async () => {
    const valid = await verifyBundle(bundleFixture("valid.json"), publicKey());
    expect(valid.valid).toBe(true);
    expect(valid.checks.find((check) => check.id === "rules_history")).toMatchObject({ ok: true });
    expect((await verifyBundle(bundleFixture("tampered.json"), publicKey())).valid).toBe(false);
  });

  it("is not recorded for a bundle made before rules_history, which still verifies", async () => {
    const result = await verifyBundle(bundleFixture("before_section_rules.json"), publicKey());
    expect(result.valid).toBe(true);
    expect(result.checks.find((check) => check.id === "rules_history")).toMatchObject({ ok: false, notRecorded: true });
  });

  it("fails a correctly signed bundle whose rules_history differs from its events", async () => {
    const original = bundleFixture("valid.json");
    const history = structuredClone(original.rules_history) as { sections: { ai_level: number }[] }[];
    history[0].sections[0].ai_level = 2;
    const { bundle, key } = await resign({ ...original, rules_history: history });
    const result = await verifyBundle(bundle, key);
    expect(result.checks.find((check) => check.id === "signature")?.ok).toBe(true);
    expect(result.checks.find((check) => check.id === "rules_history")).toMatchObject({ ok: false });
    expect(result.checks.find((check) => check.id === "rules_history")?.notRecorded).toBeUndefined();
    expect(result.valid).toBe(false);

    // The same bundle re-signed unchanged passes, so only the rules history made it fail.
    const control = await resign(original);
    expect((await verifyBundle(control.bundle, control.key)).valid).toBe(true);
  });

  it("fails when rules_history is not a list or an entry is missing", async () => {
    const original = bundleFixture("valid.json");
    expect(checkRulesHistory({ ...original, rules_history: null }).ok).toBe(false);
    expect(checkRulesHistory({ ...original, rules_history: [] }).ok).toBe(false);
    expect(checkRulesHistory({ ...original, events: [null] as unknown as Bundle["events"] }).ok).toBe(false);
  });
});

describe("known limit: numbers JSON.parse cannot tell apart", () => {
  it("agrees with Python on every level the server can write", () => {
    // Python level_name: 0..4 named, other ints "Unknown", bool and non-numbers "Unknown".
    expect([0, 1, 2, 3, 4, 5, -1].map(levelName)).toEqual([
      "Closed book",
      "Assigned materials",
      "Course tutor",
      "Guided assistant",
      "Full assistant",
      "Unknown",
      "Unknown",
    ]);
    expect([true, false, null, "1", 1.5].map(levelName)).toEqual(["Unknown", "Unknown", "Unknown", "Unknown", "Unknown"]);
  });

  it("differs from Python for a hand-made 1.0 (Python: Unknown); the server never writes floats", () => {
    const parsed = JSON.parse('{"ai_level": 1.0, "big": 9007199254740993}') as { ai_level: number; big: number };
    expect(levelName(parsed.ai_level)).toBe("Assigned materials");
    expect(parsed.big).toBe(9007199254740992); // rounded: Python keeps the exact integer
  });
});
