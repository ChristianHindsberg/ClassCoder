import { useState } from "react";

import { api } from "../api";
import { useAuth } from "../auth";
import { ErrorText, errorMessage } from "../components/ui";
import { EVIDENCE_NOTE } from "../shared/summary";

/** The retention sentence of the notice, from the server's retention_notice ("the end of the term plus one year"). */
export function retentionText(retentionNotice: string | null | undefined): string {
  const period = typeof retentionNotice === "string" ? retentionNotice.trim().replace(/\.+$/, "") : "";
  if (!period) return "Your record is kept for as long as your school's policy for course records says; ask your professor.";
  return `Your record (events, runs, submissions and tutor questions) is kept until ${period}.`;
}

/** First-login notice: what is recorded and who can see it. Shown until accepted. */
export function Notice() {
  const { user, setUser, logout } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function accept() {
    setBusy(true);
    setError(null);
    try {
      setUser(await api.acceptNotice());
    } catch (problem) {
      setError(errorMessage(problem));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="page narrow notice">
      <h1>Before you start: what ClassCoder records</h1>
      <p>
        ClassCoder records how you write your code in a lab, so you can show your own work process if you ever need
        to. While you work in a lab, it records:
      </p>
      <ul>
        <li>
          <strong>Every keystroke and edit</strong> in your files, including undo and redo, and when you create, rename
          or delete a file.
        </li>
        <li>
          <strong>Every paste, with the pasted text.</strong> Pastes of text you copied from outside the editor are
          highlighted; copying within your own files is not.
        </li>
        <li>
          <strong>Every run</strong>: the code that ran, what you typed as input, the output and errors, and the exit
          code. Test runs and submissions too.
        </li>
        <li>
          <strong>When the ClassCoder window loses or regains focus</strong> (for example when you switch to another
          window or tab).
        </li>
        <li>
          <strong>When you switch between sections</strong> of a lab.
        </li>
        <li>
          <strong>Every question you ask the course tutor</strong>, and its answer with the cited slides.
        </li>
      </ul>
      <p>
        The server adds the time it received each event and links all events in a hash chain, so later changes to
        the record can be detected.
      </p>
      <h2>Who can see it</h2>
      <ul>
        <li>You, for all of your own work.</li>
        <li>The professors of the course the lab belongs to.</li>
      </ul>
      <p>
        <strong>You always see exactly what your professor sees</strong>: the same replay, the same numbers, the same
        tutor log. Nothing is hidden from you. Other students cannot see your work. You or your professor can export a
        signed copy of a replay, for example for an honor case.
      </p>
      <p>
        ClassCoder never calculates an "AI probability" or any score about you. {EVIDENCE_NOTE}
      </p>
      <h2>How long it is kept</h2>
      <p>{retentionText(user?.retention_notice)}</p>
      <p className="muted">
        All data stays on the course's server. Only tutor questions and the matching slide text are sent to the AI
        model, without your name or email.
      </p>
      <ErrorText error={error} />
      <div className="row">
        <button onClick={() => void accept()} disabled={busy}>
          I understand, continue
        </button>
        <button className="secondary" onClick={() => void logout()}>
          Log out
        </button>
      </div>
    </div>
  );
}
