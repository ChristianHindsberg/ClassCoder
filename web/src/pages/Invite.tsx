import { useState, type FormEvent } from "react";
import { useNavigate, useParams } from "react-router";

import { api } from "../api";
import { useAuth } from "../auth";
import { ErrorText, errorMessage, useLoad } from "../components/ui";

export function InvitePage() {
  const { token = "" } = useParams();
  const { setUser } = useAuth();
  const navigate = useNavigate();
  const invite = useLoad(() => api.inviteInfo(token), [token]);
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (invite.error) {
    return (
      <div className="page narrow">
        <h1>Invite</h1>
        <ErrorText error={invite.error} />
      </div>
    );
  }
  if (!invite.data) return <p className="page">Loading...</p>;
  const info = invite.data;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    if (!info.has_account) {
      if (password.length < 8) return setError("Choose a password with at least 8 characters.");
      if (password !== repeat) return setError("The two passwords are not the same.");
    }
    setBusy(true);
    try {
      // The API needs a name either way; for an existing account it is not used.
      const user = await api.acceptInvite(token, info.has_account ? "existing account" : name.trim(), password);
      setUser(user);
      navigate("/", { replace: true });
    } catch (problem) {
      setError(errorMessage(problem));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="page narrow">
      <h1>Join {info.course.name}</h1>
      <p>
        {info.course.term}. This invite is for <strong>{info.email}</strong>
        {info.role === "professor" ? ", as a professor of the course" : ""}.
      </p>
      <form onSubmit={submit} className="stack">
        {info.has_account ? (
          <>
            <p>You already have a ClassCoder account. Enter its password to join this course.</p>
            <label>
              Password
              <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} required autoFocus />
            </label>
          </>
        ) : (
          <>
            <label>
              Your name
              <input value={name} onChange={(e) => setName(e.target.value)} required maxLength={200} autoFocus />
            </label>
            <label>
              Password (at least 8 characters)
              <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} required minLength={8} />
            </label>
            <label>
              Password again
              <input type="password" value={repeat} onChange={(e) => setRepeat(e.target.value)} required />
            </label>
          </>
        )}
        <ErrorText error={error} />
        <button type="submit" disabled={busy}>
          {busy ? "Joining..." : info.has_account ? "Join course" : "Create account and join"}
        </button>
      </form>
    </div>
  );
}
