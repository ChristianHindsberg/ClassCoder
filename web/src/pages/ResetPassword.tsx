import { useState, type FormEvent } from "react";
import { useNavigate, useParams } from "react-router";

import { api, ApiError } from "../api";
import { useAuth } from "../auth";
import { ErrorText, errorMessage, useLoad } from "../components/ui";
import { formatDateTime } from "../shared/summary";
import { MIN_PASSWORD, newPasswordProblem, resetErrorText, resetLinkIsDead } from "./passwords";

/** Public page for a one-time reset link from a professor: choose a new password, then you are logged in. */
export function ResetPasswordPage() {
  const { token = "" } = useParams();
  const { setUser } = useAuth();
  const navigate = useNavigate();
  const reset = useLoad(() => api.passwordResetInfo(token), [token]);
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [error, setError] = useState<string | null>(null);
  /** The link stopped working while the page was open (404 or 409 on submit). */
  const [dead, setDead] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (reset.error || dead) {
    return (
      <div className="page narrow">
        <h1>Reset password</h1>
        <p className="error" role="alert">
          {dead ?? resetErrorText(reset.errorStatus, reset.error ?? "", "open")}
        </p>
        {!dead && !resetLinkIsDead(reset.errorStatus) && (
          <button className="secondary" onClick={reset.reload}>
            Try again
          </button>
        )}
      </div>
    );
  }
  if (!reset.data) return <p className="page">Loading...</p>;
  const info = reset.data;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    const problem = newPasswordProblem(password, repeat);
    if (problem) return setError(problem);
    setBusy(true);
    try {
      const user = await api.resetPassword(token, password);
      setUser(user);
      navigate("/", { replace: true });
    } catch (problem) {
      const status = problem instanceof ApiError ? problem.status : null;
      const text = resetErrorText(status, errorMessage(problem), "submit");
      if (resetLinkIsDead(status)) setDead(text);
      else setError(text);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="page narrow">
      <h1>Choose a new password</h1>
      <p>
        For <strong>{info.email}</strong>. This link works once, until {formatDateTime(info.expires_at)}. Setting a new
        password logs this account out everywhere else, then logs you in here.
      </p>
      <form onSubmit={submit} className="stack">
        <label>
          New password (at least {MIN_PASSWORD} characters)
          <input
            type="password"
            autoComplete="new-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
            minLength={MIN_PASSWORD}
            autoFocus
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
        <button type="submit" disabled={busy}>
          {busy ? "Saving..." : "Set password and log in"}
        </button>
      </form>
    </div>
  );
}
