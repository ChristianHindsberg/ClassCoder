import { useState, type FormEvent } from "react";
import { Navigate, useLocation } from "react-router";

import { api } from "../api";
import { useAuth } from "../auth";
import { ErrorText } from "../components/ui";
import { DemoLoginPanel } from "../DemoMode";

export function LoginPage() {
  const { user, setUser } = useAuth();
  const location = useLocation();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const target = (location.state as { from?: string } | null)?.from ?? "/";
  if (user) return <Navigate to={target} replace />;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      setUser(await api.login(email, password));
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : String(problem));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="page narrow">
      <h1>Log in to ClassCoder</h1>
      <form onSubmit={submit} className="stack">
        <label>
          Email
          <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} required autoFocus />
        </label>
        <label>
          Password
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} required />
        </label>
        <ErrorText error={error} />
        <button type="submit" disabled={busy}>
          {busy ? "Logging in..." : "Log in"}
        </button>
      </form>
      <p className="muted">Students: use the invite link from your professor to create your account.</p>
      <DemoLoginPanel />
    </div>
  );
}
