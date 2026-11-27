/**
 * Demo mode: the login page's one-click demo accounts and the "Demo mode" banner.
 * The server decides whether demo mode is on (GET /api/health, demo_mode); these helpers only
 * shape what it sends for display.
 */
import type { DemoAccount, Health } from "./api";

export const DEMO_BANNER = "Demo mode: not for real students. Demo accounts log in without a password.";

/** True only if the server says so; a missing field (older API) or a failed call is off. */
export function isDemoMode(health: Health | null | undefined): boolean {
  return health?.demo_mode === true;
}

/** The button text: staff by their label ("Professor"), students by name and whether they have work. */
export function demoButtonText(account: DemoAccount): string {
  if (account.role !== "student") return account.label || account.name;
  return account.status ? `${account.name} (${account.status})` : account.name;
}

export interface DemoGroups {
  staff: DemoAccount[];
  students: DemoAccount[];
}

/** Staff first and students second, each in the order the server sent (DEMO_ACCOUNTS order). */
export function groupDemoAccounts(accounts: DemoAccount[]): DemoGroups {
  return {
    staff: accounts.filter((account) => account.role !== "student"),
    students: accounts.filter((account) => account.role === "student"),
  };
}

/** A hover hint that says what clicking does. */
export function demoButtonTitle(account: DemoAccount): string {
  const what =
    account.role === "student"
      ? account.status === "fresh"
        ? "a student who has not started the lab yet"
        : "a student with recorded work"
      : `the ${account.role}`;
  return `Log in as ${what} (${account.email})`;
}
