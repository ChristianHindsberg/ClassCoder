import { describe, expect, it } from "vitest";

import { canonicalJson } from "./canonical";
import { GENESIS_HASH, eventHash, verifyChain, type ChainEvent } from "./chain";
import { hasFixture, readFixture } from "../testing/fixtures";
import { checkOwner, parsePublicKey, verifyBundle, type Bundle } from "./verify";

describe("canonical JSON matches Python json.dumps(sort_keys=True, separators=(',', ':'), ensure_ascii=False)", () => {
  it("sorts keys recursively and uses compact separators", () => {
    expect(canonicalJson({ b: 1, a: { d: [3, { z: null, y: true }], c: "x" } })).toBe(
      '{"a":{"c":"x","d":[3,{"y":true,"z":null}]},"b":1}',
    );
  });

  it("writes text like Python with ensure_ascii=False", () => {
    // Python: json.dumps('é\n"\\\t\x01🎉\u2028', ensure_ascii=False)
    expect(canonicalJson('é\n"\\\t\x01🎉\u2028')).toBe('"é\\n\\"\\\\\\t\\u0001🎉\u2028"');
  });

  it("refuses floats", () => {
    expect(() => canonicalJson({ a: 1.5 })).toThrow();
  });
});

async function makeChain(count: number): Promise<ChainEvent[]> {
  const events: ChainEvent[] = [];
  let prev = GENESIS_HASH;
  for (let seq = 1; seq <= count; seq++) {
    const base = {
      workspace_id: 7,
      seq,
      section_id: 3,
      client_ts: 1763647200000 + seq,
      server_ts: `2026-11-20T14:00:0${seq}.000000Z`,
      type: "edit",
      payload: { file: "main.py", changes: [{ offset: 0, length: 0, text: `line ${seq}\n` }] },
      prev_hash: prev,
    };
    const hash = await eventHash(base);
    events.push({ ...base, hash });
    prev = hash;
  }
  return events;
}

describe("hash chain", () => {
  it("verifies an intact chain", async () => {
    const result = await verifyChain(await makeChain(4));
    expect(result.ok).toBe(true);
    expect(result.firstBadSeq).toBeNull();
  });

  it("detects a changed payload", async () => {
    const events = await makeChain(4);
    events[2] = { ...events[2], payload: { file: "main.py", changes: [] } };
    const result = await verifyChain(events);
    expect(result.ok).toBe(false);
    expect(result.firstBadHashSeq).toBe(3);
  });

  it("detects a removed event", async () => {
    const events = await makeChain(4);
    events.splice(1, 1);
    const result = await verifyChain(events);
    expect(result.ok).toBe(false);
    expect(result.firstBadLinkSeq).toBe(3);
  });
});

describe("signed bundles (fixtures/bundles)", () => {
  const key = () => parsePublicKey(readFixture("bundles", "public_key.txt"));

  it("finds the bundle fixtures", () => {
    for (const name of ["valid.json", "tampered.json", "public_key.txt"]) expect(hasFixture("bundles", name)).toBe(true);
  });

  it("accepts the valid bundle on every check", async () => {
    const bundle = JSON.parse(readFixture("bundles", "valid.json")) as Bundle;
    const result = await verifyBundle(bundle, key());
    for (const check of result.checks) {
      // The fixture may predate the owner fields; "not recorded" is allowed and is not a failure.
      expect({ id: check.id, ok: check.ok || check.notRecorded === true }).toEqual({ id: check.id, ok: true });
    }
    expect(result.valid).toBe(true);
  });

  it("rejects the tampered bundle", async () => {
    const bundle = JSON.parse(readFixture("bundles", "tampered.json")) as Bundle;
    const result = await verifyBundle(bundle, key());
    expect(result.valid).toBe(false);
    expect(result.checks.find((check) => check.id === "signature")?.ok).toBe(false);
    expect(result.checks.some((check) => check.id !== "signature" && !check.ok)).toBe(true);
  });

  it("rejects the valid bundle with another key", async () => {
    const bundle = JSON.parse(readFixture("bundles", "valid.json")) as Bundle;
    const otherKey = new Uint8Array(key());
    otherKey[0] ^= 1;
    const result = await verifyBundle(bundle, otherKey);
    expect(result.checks.find((check) => check.id === "signature")?.ok).toBe(false);
  });

  it("accepts a bundle made before section_rules events and rules_history existed", async () => {
    const bundle = JSON.parse(readFixture("bundles", "before_section_rules.json")) as Bundle;
    expect(bundle.rules_history).toBeUndefined();
    expect("section_rules" in bundle.events[0].payload).toBe(false);
    expect((await verifyBundle(bundle, key())).valid).toBe(true);
  });

  it("accepts the rules in effect in the log and checks the signed rules history", async () => {
    const bundle = JSON.parse(readFixture("bundles", "valid.json")) as Bundle;
    expect("section_rules" in bundle.events[0].payload).toBe(true);
    expect(Array.isArray(bundle.rules_history)).toBe(true);
    expect((await verifyBundle(bundle, key())).valid).toBe(true);
    const history = structuredClone(bundle.rules_history) as { sections: { ai_level: number }[] }[];
    history[0].sections[0].ai_level = 2;
    const edited = { ...bundle, rules_history: history };
    const result = await verifyBundle(edited, key());
    expect(result.valid).toBe(false);
    expect(result.checks.find((check) => check.id === "signature")?.ok).toBe(false);
  });

  it("rejects a bundle whose final files or count were edited", async () => {
    const bundle = JSON.parse(readFixture("bundles", "valid.json")) as Bundle;
    const edited = { ...bundle, final_files: { "main.py": "print('mine')\n" }, event_count: bundle.event_count + 1 };
    const result = await verifyBundle(edited, key());
    expect(result.checks.find((check) => check.id === "final_files")?.ok).toBe(false);
    expect(result.checks.find((check) => check.id === "event_count")?.ok).toBe(false);
    expect(result.checks.find((check) => check.id === "signature")?.ok).toBe(false);
  });
});

describe("public key input", () => {
  it("accepts base64, the API's JSON and PEM", () => {
    const raw = new Uint8Array(32).map((_, index) => index);
    const base64 = Buffer.from(raw).toString("base64");
    expect(parsePublicKey(base64 + "\n")).toEqual(raw);
    expect(parsePublicKey(JSON.stringify({ public_key: base64 }))).toEqual(raw);
    const spki = Buffer.concat([Buffer.from("302a300506032b6570032100", "hex"), Buffer.from(raw)]);
    const pem = `-----BEGIN PUBLIC KEY-----\n${spki.toString("base64")}\n-----END PUBLIC KEY-----\n`;
    expect(parsePublicKey(pem)).toEqual(raw);
    expect(() => parsePublicKey("AAAA")).toThrow();
  });
});

describe("owner check (workspace_created names the student and lab)", () => {
  function bundleWith(payload: Record<string, unknown>): Bundle {
    return {
      events: [
        {
          workspace_id: 7,
          seq: 1,
          section_id: null,
          client_ts: null,
          server_ts: "2026-11-20T14:00:00.000000Z",
          type: "workspace_created",
          payload: { files: { "main.py": "" }, ...payload },
          prev_hash: GENESIS_HASH,
          hash: "",
        },
      ],
      event_count: 1,
      chain_head: "",
      final_files: { "main.py": "" },
      signature: "",
      student: { id: 2, name: "Test Student" },
      lab: { id: 1, title: "Lab 1" },
    };
  }

  it("passes when user_id and lab_id match the bundle", () => {
    const check = checkOwner(bundleWith({ user_id: 2, lab_id: 1, course_id: 1 }));
    expect(check.ok).toBe(true);
    expect(check.notRecorded).toBeUndefined();
  });

  it("fails when they do not match", () => {
    expect(checkOwner(bundleWith({ user_id: 3, lab_id: 1 })).ok).toBe(false);
    expect(checkOwner(bundleWith({ user_id: 2, lab_id: 9 })).ok).toBe(false);
    expect(checkOwner(bundleWith({ user_id: 3, lab_id: 1 })).notRecorded).toBeUndefined();
  });

  it("is not recorded (neither pass nor fail) when an old log lacks the fields", () => {
    const check = checkOwner(bundleWith({}));
    expect(check.ok).toBe(false);
    expect(check.notRecorded).toBe(true);
  });

  it("fails, like the Python verifier, for an empty log or one that does not start with workspace_created", () => {
    const empty = { ...bundleWith({}), events: [] };
    expect(checkOwner(empty).ok).toBe(false);
    expect(checkOwner(empty).notRecorded).toBeUndefined();
    const created = bundleWith({ user_id: 2, lab_id: 1 }).events[0];
    const later = { ...bundleWith({}), events: [{ ...created, type: "focus_lost", payload: {} }, created] };
    expect(checkOwner(later).ok).toBe(false);
    expect(checkOwner(later).notRecorded).toBeUndefined();
  });

  it("a mismatched owner makes the bundle invalid; a missing one does not", async () => {
    const valid = JSON.parse(readFixture("bundles", "valid.json")) as Bundle;
    const key = parsePublicKey(readFixture("bundles", "public_key.txt"));
    const result = await verifyBundle(valid, key);
    const owner = result.checks.find((check) => check.id === "owner")!;
    expect(owner.ok || owner.notRecorded).toBe(true);
    expect(result.valid).toBe(true);
    const stranger = { ...valid, student: { ...valid.student, id: 999 } };
    const strangerResult = await verifyBundle(stranger, key);
    if (!owner.notRecorded) expect(strangerResult.checks.find((check) => check.id === "owner")?.ok).toBe(false);
    expect(strangerResult.valid).toBe(false); // the signature no longer matches either
  });
});

describe("final_files with unusual names", () => {
  it("compares a file called __proto__ like any other name", async () => {
    const bundle = JSON.parse(`{
      "events": [
        {"seq": 1, "type": "workspace_created", "payload": {"files": {"main.py": "m"}}},
        {"seq": 2, "type": "file_create", "payload": {"file": "__proto__", "content": "p"}},
        {"seq": 3, "type": "file_create", "payload": {"file": "a.py", "content": "a"}},
        {"seq": 4, "type": "file_delete", "payload": {"file": "a.py"}}
      ],
      "event_count": 4, "chain_head": "", "signature": "",
      "final_files": {"main.py": "m", "__proto__": "p"}
    }`) as Bundle;
    const key = new Uint8Array(32);
    const check = async (finalFiles: string) => {
      const result = await verifyBundle({ ...bundle, final_files: JSON.parse(finalFiles) }, key);
      return result.checks.find((item) => item.id === "final_files")!.ok;
    };
    expect((await verifyBundle(bundle, key)).checks.find((item) => item.id === "final_files")!.ok).toBe(true);
    expect(await check(`{"main.py": "m"}`)).toBe(false);
    expect(await check(`{"main.py": "m", "__proto__": "other"}`)).toBe(false);
    expect(await check(`{"main.py": "m", "__proto__": "p", "a.py": "a"}`)).toBe(false);
  });
});
