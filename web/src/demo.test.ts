import { describe, expect, it } from "vitest";

import type { DemoAccount } from "./api";
import { demoButtonText, demoButtonTitle, groupDemoAccounts, isDemoMode } from "./demo";

function account(overrides: Partial<DemoAccount>): DemoAccount {
  return {
    user_id: 1,
    key: "professor",
    label: "Professor",
    name: "Professor Demo",
    email: "professor@demo.classcoder",
    role: "professor",
    status: null,
    ...overrides,
  };
}

const ACCOUNTS: DemoAccount[] = [
  account({}),
  account({ user_id: 4, key: "ada", label: "Ada Lovelace", name: "Ada Lovelace", role: "student", status: "has work" }),
  account({ user_id: 2, key: "co-professor", label: "Co-professor", name: "Co-professor Demo" }),
  account({ user_id: 3, key: "admin", label: "Admin", name: "Admin Demo", email: "admin@demo.classcoder", role: "admin" }),
  account({ user_id: 5, key: "margaret", label: "Margaret Hamilton", name: "Margaret Hamilton", email: "margaret.hamilton@demo.classcoder", role: "student", status: "fresh" }),
];

describe("demo mode", () => {
  it("is on only when the server says demo_mode is true", () => {
    expect(isDemoMode({ status: "ok", database: true, runner: true, demo_mode: true })).toBe(true);
    expect(isDemoMode({ status: "ok", database: true, runner: true, demo_mode: false })).toBe(false);
    expect(isDemoMode({ status: "ok", database: true, runner: true })).toBe(false);
    expect(isDemoMode(null)).toBe(false);
    expect(isDemoMode(undefined)).toBe(false);
  });

  it("labels staff by role and students by name and state", () => {
    expect(demoButtonText(ACCOUNTS[0])).toBe("Professor");
    expect(demoButtonText(ACCOUNTS[2])).toBe("Co-professor");
    expect(demoButtonText(ACCOUNTS[3])).toBe("Admin");
    expect(demoButtonText(ACCOUNTS[1])).toBe("Ada Lovelace (has work)");
    expect(demoButtonText(ACCOUNTS[4])).toBe("Margaret Hamilton (fresh)");
    expect(demoButtonText(account({ role: "student", name: "No Status", status: null }))).toBe("No Status");
    expect(demoButtonText(account({ label: "" }))).toBe("Professor Demo");
  });

  it("puts staff first and keeps the server's order inside each group", () => {
    const groups = groupDemoAccounts(ACCOUNTS);
    expect(groups.staff.map((a) => a.key)).toEqual(["professor", "co-professor", "admin"]);
    expect(groups.students.map((a) => a.key)).toEqual(["ada", "margaret"]);
    expect(groupDemoAccounts([])).toEqual({ staff: [], students: [] });
  });

  it("explains what each button logs in as", () => {
    expect(demoButtonTitle(ACCOUNTS[4])).toBe(
      "Log in as a student who has not started the lab yet (margaret.hamilton@demo.classcoder)",
    );
    expect(demoButtonTitle(ACCOUNTS[1])).toContain("a student with recorded work");
    expect(demoButtonTitle(ACCOUNTS[3])).toBe("Log in as the admin (admin@demo.classcoder)");
  });
});
