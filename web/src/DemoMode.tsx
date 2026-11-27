import { useEffect, useState } from "react";

import { api, type DemoAccount } from "./api";
import { useAuth } from "./auth";
import { ErrorText } from "./components/ui";
import { DEMO_BANNER, demoButtonText, demoButtonTitle, groupDemoAccounts, isDemoMode } from "./demo";

// Asked once per page load; a failed call (server down) is retried by the next page that asks.
let demoModeAnswer: Promise<boolean> | null = null;

function loadDemoMode(): Promise<boolean> {
  if (!demoModeAnswer) {
    demoModeAnswer = api
      .health()
      .then(isDemoMode)
      .catch(() => {
        demoModeAnswer = null;
        return false;
      });
  }
  return demoModeAnswer;
}

/** True when the server runs in demo mode (GET /api/health). False until it has answered. */
export function useDemoMode(): boolean {
  const [demoMode, setDemoMode] = useState(false);
  useEffect(() => {
    let live = true;
    void loadDemoMode().then((on) => {
      if (live) setDemoMode(on);
    });
    return () => {
      live = false;
    };
  }, []);
  return demoMode;
}

/** Shown on every page in demo mode. */
export function DemoBanner() {
  const demoMode = useDemoMode();
  if (!demoMode) return null;
  return (
    <div className="demo-banner" role="status">
      {DEMO_BANNER}
    </div>
  );
}

/** The login page's one-click demo accounts. Renders nothing unless the server is in demo mode. */
export function DemoLoginPanel() {
  const demoMode = useDemoMode();
  const { setUser } = useAuth();
  const [accounts, setAccounts] = useState<DemoAccount[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!demoMode) return;
    api
      .demoAccounts()
      .then(setAccounts)
      .catch((problem) => setError(problem instanceof Error ? problem.message : String(problem)));
  }, [demoMode]);

  if (!demoMode) return null;

  async function logIn(account: DemoAccount) {
    setBusy(true);
    setError(null);
    try {
      setUser(await api.demoLogin(account.user_id));
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : String(problem));
    } finally {
      setBusy(false);
    }
  }

  const groups = groupDemoAccounts(accounts ?? []);
  const button = (account: DemoAccount) => (
    <button
      key={account.user_id}
      type="button"
      className="secondary"
      disabled={busy}
      title={demoButtonTitle(account)}
      onClick={() => void logIn(account)}
    >
      {demoButtonText(account)}
    </button>
  );
  return (
    <section className="demo-panel" aria-label="Demo accounts">
      <h2>Demo accounts</h2>
      <p className="muted">One click logs in, no password. Demo data only.</p>
      {accounts === null && !error && <p className="muted">Loading demo accounts...</p>}
      {groups.staff.length > 0 && <div className="demo-buttons">{groups.staff.map(button)}</div>}
      {groups.students.length > 0 && (
        <>
          <h3>Students</h3>
          <div className="demo-buttons">{groups.students.map(button)}</div>
        </>
      )}
      <ErrorText error={error} />
    </section>
  );
}
