import { useState, type FormEvent } from "react";
import { Link } from "react-router";

import { api, ApiError } from "../api";
import { useAuth } from "../auth";
import { ErrorText, errorMessage } from "../components/ui";
import { MIN_PASSWORD, changePasswordErrorText, newPasswordProblem } from "./passwords";

/** The logged-in user's account: who they are, and a form to change the password. */
export function AccountPage() {
  const { user, setUser } = useAuth();
  const [current, setCurrent] = useState("");
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setDone(false);
    const problem = newPasswordProblem(password, repeat);
    if (problem) return setError(problem);
    if (password === current) return setError("The new password is the same as the current one.");
    setBusy(true);
    try {
      setUser(await api.changePassword(current, password));
      setCurrent("");
      setPassword("");
      setRepeat("");
      setDone(true);
    } catch (problem) {
      const status = problem instanceof ApiError ? problem.status : null;
      setError(changePasswordErrorText(status, errorMessage(problem)));
    } finally {
      setBusy(false);
    }
  }

  if (!user) return null;
  return (
    <div className="page narrow">
      <p>
        <Link to="/">My courses</Link>
      </p>
      <h1>Account</h1>
      <p>
        {user.name}, <span className="muted">{user.email}</span> ({user.role})
      </p>
      <section className="panel">
        <h2>Change password</h2>
        <p className="muted small-text">
          Changing your password logs you out everywhere else (other browsers and devices). This browser stays logged
          in.
        </p>
        <form onSubmit={submit} className="stack">
          <label>
            Current password
            <input
              type="password"
              autoComplete="current-password"
              value={current}
              onChange={(e) => setCurrent(e.target.value)}
              required
            />
          </label>
          <label>
            New password (at least {MIN_PASSWORD} characters)
            <input
              type="password"
              autoComplete="new-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
              minLength={MIN_PASSWORD}
            />
          </label>
          <label>
            New password again
            <input
              type="password"
              autoComplete="new-password"
              value={repeat}
              onChange={(e) => setRepeat(e.target.value)}
              required
            />
          </label>
          <ErrorText error={error} />
          {done && (
            <p className="ok" role="status">
              Your password was changed. Other logins of this account were ended.
            </p>
          )}
          <button type="submit" disabled={busy}>
            {busy ? "Changing..." : "Change password"}
          </button>
        </form>
      </section>
    </div>
  );
}
