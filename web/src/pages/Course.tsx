import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router";

import { api, type CourseDetail, type CourseRole, type CreatedInvite, type CreatedPasswordReset, type Lab, type Student } from "../api";
import { ARCHIVE_NOTE, ArchivedTag, ConfirmButton, CopyButton, ErrorText, PageError, errorMessage, useLoad } from "../components/ui";
import { formatDateTime } from "../shared/summary";
import { INVITE_STATUS_LABELS, fullLink, inviteStatus, resetNotAllowedMessage, sortInvites } from "./courseAdmin";

export function inviteLink(token: string): string {
  return `${window.location.origin}/invite/${token}`;
}

/** Splits pasted text into email addresses (commas, semicolons, spaces or new lines). */
export function parseEmails(text: string): string[] {
  return [...new Set(text.split(/[\s,;]+/).map((part) => part.trim()).filter(Boolean))];
}

function CourseDetails({ course, reload }: { course: CourseDetail; reload: () => void }) {
  const [name, setName] = useState(course.name);
  const [term, setTerm] = useState(course.term);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const changed = name.trim() !== course.name || term.trim() !== course.term;

  async function save(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      await api.updateCourse(course.id, { name: name.trim(), term: term.trim() });
      setSaved(true);
      setTimeout(() => setSaved(false), 1500);
      reload();
    } catch (problem) {
      setError(errorMessage(problem));
    }
  }

  return (
    <details className="panel">
      <summary>
        <strong>Course details</strong>
      </summary>
      <form onSubmit={save} className="row wrap">
        <label className="inline">
          Name
          <input value={name} onChange={(e) => setName(e.target.value)} required maxLength={200} />
        </label>
        <label className="inline">
          Term
          <input value={term} onChange={(e) => setTerm(e.target.value)} required maxLength={50} />
        </label>
        <button type="submit" disabled={!changed || !name.trim() || !term.trim()}>
          Save
        </button>
        {saved && <span className="muted">Saved</span>}
      </form>
      <ErrorText error={error} />
    </details>
  );
}

/** Archive or restore one lab (professors). */
function LabArchiveButton({ lab, reload }: { lab: Lab; reload: () => void }) {
  const [error, setError] = useState<string | null>(null);
  if (lab.archived) {
    return (
      <>
        <button
          className="small secondary"
          onClick={() => {
            setError(null);
            api.updateLab(lab.id, { archived: false }).then(reload, (problem) => setError(errorMessage(problem)));
          }}
        >
          Restore
        </button>
        <ErrorText error={error} />
      </>
    );
  }
  return (
    <ConfirmButton
      label="Archive"
      question={`Archive ${lab.title}? Students will no longer see it. All records are kept.`}
      danger={false}
      onConfirm={async () => {
        await api.updateLab(lab.id, { archived: true });
        reload();
      }}
    />
  );
}

function Invites({ courseId }: { courseId: number }) {
  const invites = useLoad(() => api.invites(courseId), [courseId]);
  const [emails, setEmails] = useState("");
  const [role, setRole] = useState<CourseRole>("student");
  const [created, setCreated] = useState<CreatedInvite[]>([]);
  const [error, setError] = useState<string | null>(null);

  async function invite(event: FormEvent) {
    event.preventDefault();
    setError(null);
    const list = parseEmails(emails);
    if (list.length === 0) return setError("Paste at least one email address.");
    try {
      setCreated(await api.createInvites(courseId, list, role));
      setEmails("");
      invites.reload();
    } catch (problem) {
      setError(errorMessage(problem));
    }
  }

  const allLinks = created.map((item) => `${item.email}\t${inviteLink(item.token)}`).join("\n");
  const listed = sortInvites(invites.data ?? []);
  const pendingCount = listed.filter((item) => inviteStatus(item) === "pending").length;

  return (
    <section className="panel">
      <h2>Invite people</h2>
      <p className="muted">
        Paste email addresses. ClassCoder does not send email: copy each link and send it yourself. Each link works
        once, for 30 days.
      </p>
      <form onSubmit={invite} className="stack">
        <textarea
          rows={4}
          value={emails}
          onChange={(e) => setEmails(e.target.value)}
          placeholder={"ada@school.edu\ngrace@school.edu"}
        />
        <div className="row wrap">
          <label className="inline">
            Invite as
            <select value={role} onChange={(e) => setRole(e.target.value as CourseRole)}>
              <option value="student">Students</option>
              <option value="professor">Professors (co-teachers with full access to the course)</option>
            </select>
          </label>
          <button type="submit">Create invite links</button>
        </div>
      </form>
      <ErrorText error={error} />
      {created.length > 0 && (
        <div className="stack">
          <div className="row">
            <strong>New invite links</strong>
            <CopyButton text={allLinks} label="Copy all" />
          </div>
          <table>
            <tbody>
              {created.map((item) => (
                <tr key={item.token}>
                  <td>
                    {item.email}
                    {item.role === "professor" && <span className="muted"> (professor)</span>}
                  </td>
                  <td>
                    <code className="wrap-anywhere">{inviteLink(item.token)}</code>
                  </td>
                  <td>
                    <CopyButton text={inviteLink(item.token)} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <ErrorText error={invites.error} />
      {listed.length > 0 && (
        <details>
          <summary>
            All invites ({listed.length}, {pendingCount} pending)
          </summary>
          <p className="muted small-text">Revoking a pending invite makes its link stop working.</p>
          <table>
            <tbody>
              {listed.map((item) => {
                const status = inviteStatus(item);
                return (
                  <tr key={item.id} className={status === "revoked" ? "archived" : undefined}>
                    <td>{item.email}</td>
                    <td className="muted">{item.role === "professor" ? "professor" : "student"}</td>
                    <td>
                      <span className={`tag tag-${status === "revoked" ? "archived" : status}`}>
                        {INVITE_STATUS_LABELS[status]}
                      </span>
                    </td>
                    <td>
                      {status === "pending" && (
                        <span className="row">
                          {item.token && <CopyButton text={inviteLink(item.token)} label="Copy link" />}
                          <ConfirmButton
                            label="Revoke"
                            question={`Revoke the invite for ${item.email}?`}
                            onConfirm={async () => {
                              await api.revokeInvite(courseId, item.id);
                              invites.reload();
                            }}
                          />
                        </span>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </details>
      )}
    </section>
  );
}

function StudentRow({ courseId, student, reload }: { courseId: number; student: Student; reload: () => void }) {
  const [reset, setReset] = useState<CreatedPasswordReset | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function makeResetLink() {
    setError(null);
    setBusy(true);
    try {
      setReset(await api.createPasswordReset(courseId, student.id));
    } catch (problem) {
      // 403 reset_not_allowed: a professor or admin account; the server says to use the admin CLI.
      const notAllowed = resetNotAllowedMessage(problem);
      if (notAllowed) setReset(null);
      setError(notAllowed ?? errorMessage(problem));
    } finally {
      setBusy(false);
    }
  }

  const link = reset ? fullLink(window.location.origin, reset.path) : "";
  return (
    <tr>
      <td>{student.name}</td>
      <td className="muted">{student.email}</td>
      <td>
        <div className="stack">
          <span className="row wrap">
            <button className="small secondary" onClick={() => void makeResetLink()} disabled={busy}>
              {busy ? "Making link..." : reset ? "New reset link" : "Reset password"}
            </button>
            <ConfirmButton
              label="Remove"
              question={
                <>
                  Remove {student.name} from this course? They can no longer open it or change their work. Their work
                  and record are kept, and you can still see them. A new invite brings them back.
                </>
              }
              confirmLabel="Remove student"
              onConfirm={async () => {
                await api.removeStudent(courseId, student.id);
                reload();
              }}
            />
          </span>
          {reset && (
            <div className="small-text">
              <div className="row wrap">
                <code className="wrap-anywhere">{link}</code>
                <CopyButton text={link} label="Copy link" />
              </div>
              <span className="muted">
                Send this to {reset.email} yourself. It works once, until {formatDateTime(reset.expires_at)}, and
                logs them out everywhere when used. It is shown only now.
              </span>
            </div>
          )}
          <ErrorText error={error} />
        </div>
      </td>
    </tr>
  );
}

function People({ courseId }: { courseId: number }) {
  const students = useLoad(() => api.students(courseId), [courseId]);
  const professors = useLoad(() => api.professors(courseId), [courseId]);
  return (
    <>
      <section className="panel">
        <h2>Professors ({professors.data?.length ?? 0})</h2>
        <ErrorText error={professors.error} />
        <table>
          <tbody>
            {professors.data?.map((professor) => (
              <tr key={professor.id}>
                <td>{professor.name}</td>
                <td className="muted">{professor.email}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      <section className="panel">
        <h2>Students ({students.data?.length ?? 0})</h2>
        <p className="muted small-text">
          A student who forgot their password gets a one-time reset link from you. Professors reset theirs with the
          admin.
        </p>
        <ErrorText error={students.error} />
        {students.data?.length === 0 && <p className="muted">No students have joined yet.</p>}
        <table>
          <tbody>
            {students.data?.map((student) => (
              <StudentRow key={student.id} courseId={courseId} student={student} reload={students.reload} />
            ))}
          </tbody>
        </table>
      </section>
    </>
  );
}

export function CoursePage() {
  const courseId = Number(useParams().courseId);
  const course = useLoad(() => api.course(courseId), [courseId]);
  const [title, setTitle] = useState("");
  const [due, setDue] = useState("");
  const [error, setError] = useState<string | null>(null);

  async function createLab(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      await api.createLab(courseId, title.trim(), due ? new Date(due).toISOString() : null);
      setTitle("");
      setDue("");
      course.reload();
    } catch (problem) {
      setError(errorMessage(problem));
    }
  }

  if (course.error) return <PageError error={course.error} status={course.errorStatus} retry={course.reload} />;
  if (!course.data) return <p className="page">Loading...</p>;
  const isProfessor = course.data.role === "professor";

  return (
    <div className="page">
      <p>
        <Link to="/">My courses</Link>
      </p>
      <h1>
        {course.data.name} <span className="muted">{course.data.term}</span>
      </h1>
      {isProfessor && <CourseDetails key={`${course.data.name}|${course.data.term}`} course={course.data} reload={course.reload} />}
      <section className="panel">
        <h2>Labs</h2>
        {course.data.labs.length === 0 && <p className="muted">No labs yet.</p>}
        <ul className="card-list">
          {course.data.labs.map((lab) => (
            <li key={lab.id} className={`card${lab.archived ? " archived" : ""}`}>
              <div className="row wrap">
                <Link to={`/labs/${lab.id}`}>
                  <strong>{lab.title}</strong>
                </Link>
                {lab.archived && <ArchivedTag />}
                {lab.due_at && <span className="muted"> due {formatDateTime(lab.due_at)}</span>}
                {isProfessor && (
                  <>
                    <Link to={`/labs/${lab.id}/dashboard`}>dashboard</Link>
                    <LabArchiveButton lab={lab} reload={course.reload} />
                  </>
                )}
              </div>
            </li>
          ))}
        </ul>
        {isProfessor && course.data.labs.length > 0 && <p className="muted small-text">{ARCHIVE_NOTE}</p>}
        {isProfessor && (
          <form onSubmit={createLab} className="row wrap">
            <input placeholder="Lab title" value={title} onChange={(e) => setTitle(e.target.value)} required />
            <label className="inline">
              Due (optional)
              <input type="datetime-local" value={due} onChange={(e) => setDue(e.target.value)} />
            </label>
            <button type="submit">Create lab</button>
          </form>
        )}
        <ErrorText error={error} />
      </section>
      {isProfessor && (
        <>
          <Invites courseId={courseId} />
          <People courseId={courseId} />
        </>
      )}
    </div>
  );
}
