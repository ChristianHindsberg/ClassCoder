import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router";

import { api, ApiError, isSectionGone, isStaleWriter, unavailableTutorMessage, workClosedReason, type WorkClosedReason, type ClientEvent, type EventConflict, type LabDetail, type Section, type Submission, type TestResult, type TutorMessage, type Workspace } from "../api";
import { useAuth } from "../auth";
import { LateTag, TestResults } from "../components/TestResults";
import { ErrorText, LevelBadge, RECEIPT_NOTE, Receipt, errorMessage } from "../components/ui";
import { BASE_OPTIONS, monaco } from "../editor/monaco";
import { RunTerminal, type RunTerminalHandle } from "../editor/RunTerminal";
import { startRun, type RunSession } from "../editor/runSocket";
import { WorkspaceFiles, fileNameProblem } from "../editor/WorkspaceFiles";
import { ClipboardTracker } from "../recorder/clipboard";
import { recordEditorClipboard, recordFocus, type RecordingContext } from "../recorder/editorRecorder";
import {
  EventQueue,
  browserStorage,
  clearStoredQueue,
  flushBriefly,
  flushStoredQueue,
  legacyQueueStorageKey,
  discardLeftoverEvents,
  queueStorageKey,
  workspacePointerKey,
  type QueueStatus,
  type StorageLike,
} from "../recorder/queue";
import { RESYNC_NOTICE, STALE_WRITER_MESSAGE, recoverFromConflict } from "../recorder/resync";
import { formatDateTime, materialLocation } from "../shared/summary";
import { closedNotice, movedNotice, questionAfterAnswer, sectionAfterRefresh } from "./labSections";
import { countResults, testsText } from "./testResults";

const AUTOSAVE_MS = 3000;

interface Session {
  workspace: Workspace;
  queue: EventQueue;
  files: WorkspaceFiles;
  context: RecordingContext;
}

const RESYNCING_MESSAGE = "Your editor is being re-synchronised with the server. Try again in a moment.";
const STILL_SAVING_NOTE = "Some edits are still being saved.";

/** The workspace id last opened for this lab, so its stored events can be sent before GET. */
function readWorkspacePointer(storage: StorageLike | null, userId: number, labId: number): number | null {
  try {
    const value = Number(storage?.getItem(workspacePointerKey(userId, labId)));
    return Number.isInteger(value) && value > 0 ? value : null;
  } catch {
    return null;
  }
}

// An older version kept unsaved files under this key and saved them before opening the workspace.
// GET workspace now rebuilds the files from the event log, so that copy is no longer needed.
function legacyUnsavedKey(userId: number, labId: number) {
  return `classcoder:unsaved:u${userId}:lab${labId}`;
}

function sectionKey(labId: number) {
  return `classcoder:section:lab${labId}`;
}

// ---------- Side panel parts ----------

function MaterialsPanel({ section }: { section: Section }) {
  const [openId, setOpenId] = useState<number | null>(null);
  const [texts, setTexts] = useState<Record<number, { page: number; text: string }[]>>({});
  const [error, setError] = useState<string | null>(null);

  async function open(materialId: number) {
    setOpenId(openId === materialId ? null : materialId);
    if (texts[materialId]) return;
    try {
      const result = await api.materialText(materialId);
      setTexts((current) => ({ ...current, [materialId]: result.pages }));
    } catch (problem) {
      setError(errorMessage(problem));
    }
  }

  if (section.materials.length === 0) return <p className="muted">No materials are attached to this section.</p>;
  return (
    <div className="stack">
      <p className="muted small-text">Allowed in this section: only these files.</p>
      {section.materials.map((material) => (
        <div key={material.id} className="material">
          <div className="row">
            <button className="link-button" onClick={() => void open(material.id)}>
              {openId === material.id ? "Hide" : "Show"} {material.filename}
            </button>
            <a href={api.materialFileUrl(material.id)} target="_blank" rel="noreferrer" className="small-text">
              Open original
            </a>
          </div>
          {openId === material.id && (
            <div className="material-text">
              {!texts[material.id] && <p className="muted">Loading...</p>}
              {texts[material.id]?.length === 0 && <p className="muted">No text could be extracted from this file.</p>}
              {texts[material.id]?.map((page) => (
                <div key={page.page} className="material-page">
                  <div className="muted small-text">
                    {materialLocation(material.kind, page.page)}
                  </div>
                  <div className="prewrap">{page.text}</div>
                </div>
              ))}
            </div>
          )}
        </div>
      ))}
      <ErrorText error={error} />
    </div>
  );
}

function TutorPanel({
  section,
  messages,
  ask,
}: {
  section: Section;
  messages: TutorMessage[];
  ask: (question: string) => Promise<void>;
}) {
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const own = messages.filter((message) => message.section_id === section.id);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!question.trim() || busy) return;
    const sent = question;
    setBusy(true);
    setError(null);
    try {
      await ask(sent.trim());
      // Clear only what was sent: text typed while waiting for the answer stays.
      setQuestion((current) => questionAfterAnswer(current, sent));
    } catch (problem) {
      setError(errorMessage(problem));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      <p className="muted small-text">
        The course tutor answers syntax and concept questions from this section's materials and cites them. It does
        not solve the lab, and code in answers is limited to {section.tutor_code_line_limit} lines. Every question
        and answer is recorded.
      </p>
      <div className="tutor-log">
        {own.length === 0 && <p className="muted">No questions yet.</p>}
        {own.map((message) => (
          <div key={message.id} className={`tutor-message${message.status === "unavailable" ? " tutor-unavailable" : ""}`}>
            <div className="tutor-question">{message.question}</div>
            {message.status === "unavailable" && (
              <div className="small-text">
                <span className="tag tag-unavailable">Tutor unavailable</span> The tutor could not be reached, so
                this question got no answer. It is recorded, but it does not count toward your daily limit. Try
                again in a few minutes.
              </div>
            )}
            <div className={`tutor-answer prewrap${message.status !== "answered" ? " muted" : ""}`}>{message.answer}</div>
            {message.citations.length > 0 && (
              <div className="small-text muted">
                Sources:{" "}
                {message.citations.map((citation, index) => (
                  <span key={`${citation.source}-${index}`}>
                    {index > 0 && "; "}
                    {citation.filename}, {citation.location || `page ${citation.page}`}
                  </span>
                ))}
              </div>
            )}
            {message.code_lines_removed > 0 && (
              <div className="small-text muted">
                {message.code_lines_removed} lines of code were removed (over the section's limit).
              </div>
            )}
          </div>
        ))}
      </div>
      <form onSubmit={submit} className="stack">
        <textarea
          rows={3}
          maxLength={2000}
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="Ask about Python syntax or a concept from the slides"
        />
        <button type="submit" disabled={busy || !question.trim()}>
          {busy ? "Asking..." : "Ask the tutor"}
        </button>
      </form>
      <ErrorText error={error} />
    </div>
  );
}

function TestsPanel({ section, runTests }: { section: Section; runTests: () => Promise<TestResult[]> }) {
  const [results, setResults] = useState<TestResult[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => setResults(null), [section.id]);

  async function run() {
    setBusy(true);
    setError(null);
    try {
      setResults(await runTests());
    } catch (problem) {
      setError(errorMessage(problem));
    } finally {
      setBusy(false);
    }
  }

  if (section.tests.length === 0) return <p className="muted">This section has no tests.</p>;
  return (
    <div className="stack">
      {section.tests.map((test) => (
        <details key={test.id}>
          <summary>
            {test.name} <span className="muted small-text">{test.kind === "io" ? "input and output" : "pytest"}</span>
          </summary>
          {test.kind === "io" ? (
            <>
              <div className="muted small-text">input</div>
              <pre>{test.stdin || "(none)"}</pre>
              <div className="muted small-text">expected output</div>
              <pre>{test.expected_stdout}</pre>
            </>
          ) : (
            <>
              <div className="muted small-text">pytest code (runs next to your files)</div>
              <pre>{test.pytest_code || "(not shown)"}</pre>
            </>
          )}
        </details>
      ))}
      <button onClick={() => void run()} disabled={busy}>
        {busy ? "Running tests..." : "Run tests"}
      </button>
      <ErrorText error={error} />
      {results && <TestResults results={results} />}
    </div>
  );
}

function SubmitPanel({
  workspaceId,
  dueAt,
  submissions,
  submit,
}: {
  workspaceId: number;
  dueAt: string | null;
  submissions: Submission[];
  submit: () => Promise<void>;
}) {
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function go() {
    setBusy(true);
    setError(null);
    try {
      await submit();
      setConfirming(false);
    } catch (problem) {
      setError(errorMessage(problem));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      <p className="muted small-text">
        Submitting saves a snapshot of all your files and of your record up to now. You can submit again later; the
        newest submission counts.
        {dueAt && ` Due ${formatDateTime(dueAt)}; a submission after that is marked late.`}
      </p>
      {!confirming ? (
        <button onClick={() => setConfirming(true)}>Submit lab</button>
      ) : (
        <div className="row">
          <button onClick={() => void go()} disabled={busy}>
            {busy ? "Submitting..." : "Yes, submit now"}
          </button>
          <button className="secondary" onClick={() => setConfirming(false)} disabled={busy}>
            Cancel
          </button>
        </div>
      )}
      <ErrorText error={error} />
      {submissions.length > 0 && (
        <table>
          <thead>
            <tr>
              <th>Submitted</th>
              <th>Replay matches</th>
              <th>Tests</th>
              <th>Receipt</th>
            </tr>
          </thead>
          <tbody>
            {submissions.map((submission) => (
              <tr key={submission.id}>
                <td>
                  {formatDateTime(submission.submitted_at)} <LateTag late={submission.late} />
                </td>
                <td>{submission.replay_matches ? "Yes" : "No"}</td>
                <td>
                  {submission.test_results.length ? testsText(countResults(submission.test_results)) : "none"}
                </td>
                <td>
                  <Receipt chainHead={submission.chain_head} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {submissions.some((submission) => submission.chain_head) && <p className="muted small-text">{RECEIPT_NOTE}</p>}
      <Link to={`/workspaces/${workspaceId}/replay`}>See my replay (exactly what the professor sees)</Link>
    </div>
  );
}

// ---------- The page ----------

type PanelName = "prompt" | "materials" | "tutor" | "tests" | "submit";

export default function LabStudent({ lab }: { lab: LabDetail }) {
  const { user } = useAuth();
  const userId = user!.id;
  const storage = useMemo(() => browserStorage(), []);

  const [session, setSession] = useState<Session | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [fileNames, setFileNames] = useState<string[]>([]);
  const [activeFile, setActiveFile] = useState<string>("");
  const [entry, setEntry] = useState("main.py");
  const [sectionId, setSectionId] = useState<number | null>(() => {
    try {
      const saved = Number(storage?.getItem(sectionKey(lab.id)));
      if (lab.sections.some((section) => section.id === saved)) return saved;
    } catch {
      // ignore
    }
    return lab.sections[0]?.id ?? null;
  });
  const [panel, setPanel] = useState<PanelName>("prompt");
  /** The open sections; reloaded when one is archived while the lab is open. */
  const [sections, setSections] = useState(lab.sections);
  /** Shown after the student was moved out of an archived section, or the lab was archived. */
  const [sectionNotice, setSectionNotice] = useState<string | null>(null);
  const [saveState, setSaveState] = useState<"saved" | "saving" | "unsaved" | "error">("saved");
  const [queueStatus, setQueueStatus] = useState<QueueStatus | null>(null);
  const [running, setRunning] = useState(false);
  const [submissions, setSubmissions] = useState<Submission[]>([]);
  const [tutorMessages, setTutorMessages] = useState<TutorMessage[]>([]);
  const [fileAction, setFileAction] = useState<{ kind: "new" | "rename"; value: string } | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [fileError, setFileError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [resyncing, setResyncing] = useState(false);
  const [resyncNotice, setResyncNotice] = useState<string | null>(null);
  /** Persistent: the server refused the editor files during a resync, and why. */
  const [filesRefused, setFilesRefused] = useState<string | null>(null);
  /** Another tab or device opened the lab: this page is read-only until reloaded. */
  const [staleWriter, setStaleWriter] = useState(false);
  /** The lab was archived or the student removed: this page is read-only for good. */
  const [closedReason, setClosedReason] = useState<WorkClosedReason | null>(null);

  const sectionRef = useRef<number | null>(sectionId);
  const editorHost = useRef<HTMLDivElement>(null);
  const editorRef = useRef<monaco.editor.IStandaloneCodeEditor | null>(null);
  const viewStates = useRef(new Map<string, monaco.editor.ICodeEditorViewState | null>());
  const activeRef = useRef("");
  const terminal = useRef<RunTerminalHandle>(null);
  const runSession = useRef<RunSession | null>(null);
  const savedVersion = useRef(0);
  const saving = useRef(false);
  const sessionRef = useRef<Session | null>(null);
  const recovering = useRef(false);
  const stale = useRef(false);
  const closed = useRef<WorkClosedReason | null>(null);
  const unmounted = useRef(false);
  const sectionsRef = useRef(lab.sections);
  const refreshingSections = useRef(false);
  const tracker = useMemo(() => new ClipboardTracker(), []);

  const section = sections.find((item) => item.id === sectionId) ?? null;

  /** A queue and editor models for the files the server returned. Loading records no edit events. */
  function makeSession(workspace: Workspace, restored: ClientEvent[]): Session {
    const queue = new EventQueue({
      workspaceId: workspace.id,
      writerSession: workspace.writer_session ?? null,
      lastClientSeq: workspace.last_client_seq,
      storage,
      storageKey: queueStorageKey(userId, workspace.id),
      restored,
      onConflict: (conflict) => {
        if (conflict.reason === "stale_writer") enterStaleWriter(conflict);
        else void recover();
      },
      // The server refused an event because of its section: reload the sections.
      onSectionGone: () => void refreshSections(),
      // 403 lab_archived / not_enrolled on events: read-only for good; the events stay stored.
      onClosed: (reason) => enterClosed(reason),
      // The events response says the student's section is archived now: move them at once.
      onArchivedSections: (archived) => {
        if (sectionRef.current !== null && archived.includes(sectionRef.current)) void refreshSections();
      },
    });
    const context: RecordingContext = { queue, currentSection: () => sectionRef.current };
    const files = new WorkspaceFiles(workspace.id, workspace.files, context, () => setSaveState("unsaved"));
    return { workspace, queue, files, context };
  }

  function showSession(created: Session, preferredFile?: string) {
    sessionRef.current = created;
    savedVersion.current = 0;
    const names = created.files.names();
    const first =
      preferredFile && names.includes(preferredFile) ? preferredFile : names.includes("main.py") ? "main.py" : names[0];
    activeRef.current = first;
    setFileNames(names);
    setActiveFile(first);
    setEntry((current) =>
      names.includes(current)
        ? current
        : names.includes("main.py")
          ? "main.py"
          : (names.find((name) => name.endsWith(".py")) ?? first),
    );
    setSubmissions(created.workspace.submissions);
    setSaveState(created.files.version === 0 ? "saved" : "unsaved");
    created.queue.start();
    setSession(created);
  }

  /**
   * Another tab or device opened this lab (409 stale_writer on events or on a file save). Stop all
   * sending and autosave and make the editor read-only. No automatic recovery: reopening the
   * workspace would take the lab back from the other tab, and the two would take turns forever.
   */
  function enterStaleWriter(conflict: EventConflict = { reason: "stale_writer", last_client_seq: null }) {
    stale.current = true;
    sessionRef.current?.queue.halt(conflict);
    editorRef.current?.updateOptions({ readOnly: true });
    runSession.current?.stop();
    setStaleWriter(true);
  }

  /**
   * The lab was archived or the student was removed from the course (403 lab_archived or
   * not_enrolled on events, autosave, a run, tests or the tutor). Nothing more can be saved, so
   * stop sending and autosave and make the editor read-only. Unsent events stay in localStorage.
   */
  function enterClosed(reason: WorkClosedReason) {
    if (closed.current) return;
    closed.current = reason;
    sessionRef.current?.queue.close(reason);
    editorRef.current?.updateOptions({ readOnly: true });
    runSession.current?.stop();
    setClosedReason(reason);
  }

  /**
   * Loads the lab again after a section may have been archived. If the student is in a section
   * that is gone, they move to the first open one, with a short notice. Edits are never lost: the
   * server keeps taking events of the archived section, so they are sent unchanged.
   */
  async function refreshSections() {
    if (refreshingSections.current) return;
    refreshingSections.current = true;
    try {
      let fresh: LabDetail;
      try {
        fresh = await api.lab(lab.id);
      } catch (problem) {
        if (problem instanceof ApiError && problem.status === 404 && !unmounted.current) {
          setSectionNotice("This lab was archived by your professor and takes no more work. Everything you did is kept.");
        }
        return;
      }
      if (unmounted.current) return;
      const before = sectionsRef.current;
      const current = sectionRef.current;
      sectionsRef.current = fresh.sections;
      setSections(fresh.sections);
      const choice = sectionAfterRefresh(fresh.sections, current);
      if (!choice.moved) return;
      const queue = sessionRef.current?.queue;
      sectionRef.current = choice.sectionId;
      // from is null (the server checks it names an open section); archived_section_id says where the student was.
      queue?.record(
        "section_switch",
        { from: null, to: choice.sectionId, reason: "section_archived", archived_section_id: current },
        choice.sectionId,
      );
      setSectionId(choice.sectionId);
      setPanel("prompt");
      try {
        if (choice.sectionId !== null) storage?.setItem(sectionKey(lab.id), String(choice.sectionId));
      } catch {
        // ignore
      }
      const oldTitle = before.find((item) => item.id === current)?.title ?? null;
      const newTitle = fresh.sections.find((item) => item.id === choice.sectionId)?.title ?? null;
      setSectionNotice(movedNotice(oldTitle, newTitle));
    } finally {
      refreshingSections.current = false;
    }
  }

  /**
   * For tests and the tutor: a refusal for an archived section reloads the sections and says so;
   * a refusal because the lab is archived (or the student removed) makes the page read-only.
   */
  function refusalError(problem: unknown): unknown {
    const closedFor = workClosedReason(problem);
    if (closedFor) {
      enterClosed(closedFor);
      return new Error(closedNotice(closedFor, 0));
    }
    if (!isSectionGone(problem)) return problem;
    void refreshSections();
    return new Error("This section was just archived by your professor. Your work is kept.");
  }

  /** Why Run, tests, submit and the tutor cannot be used right now, or null. */
  function blockedReason(current: Session | null): string | null {
    if (stale.current) return STALE_WRITER_MESSAGE;
    if (closed.current) return closedNotice(closed.current, 0);
    if (recovering.current || current?.queue.stopped) return RESYNCING_MESSAGE;
    return null;
  }

  /**
   * The server refused recorded events (409, or 400/422 for a file event): save the editor files,
   * drop the queue, reopen the workspace and rebuild the editor from the server's files
   * (see recorder/resync.ts).
   */
  async function recover() {
    const old = sessionRef.current;
    if (!old || recovering.current || stale.current || closed.current) return;
    recovering.current = true;
    setResyncing(true);
    const editor = editorRef.current;
    const openName = activeRef.current;
    if (editor) {
      editor.updateOptions({ readOnly: true });
      if (openName && old.files.model(openName)) viewStates.current.set(openName, editor.saveViewState());
    }
    try {
      const result = await recoverFromConflict({
        labId: lab.id,
        workspaceId: old.workspace.id,
        queue: old.queue,
        editorFiles: old.files.files(),
        onRetry: () => setSaveState("error"),
        cancelled: () => unmounted.current,
      });
      if (unmounted.current || sessionRef.current !== old) return;
      if (result.kind === "stale_writer") {
        enterStaleWriter();
        return;
      }
      if (result.kind === "closed") {
        enterClosed(result.reason);
        return;
      }
      editorRef.current?.setModel(null);
      old.files.dispose();
      showSession(makeSession(result.workspace, []), openName);
      setResyncNotice(RESYNC_NOTICE);
      setFilesRefused(result.savedFilesRefused);
    } catch (problem) {
      if (!unmounted.current) setLoadError(errorMessage(problem));
    } finally {
      recovering.current = false;
      setResyncing(false);
    }
  }

  // Load: send events left from an earlier visit first, then open the workspace. Its files are
  // the server's authoritative start state (rebuilt from the event log).
  useEffect(() => {
    let cancelled = false;
    unmounted.current = false;
    // Keys from older versions: unsaved files, and a queue without a writer session (its events
    // can no longer be sent).
    clearStoredQueue(storage, legacyUnsavedKey(userId, lab.id));
    clearStoredQueue(storage, legacyQueueStorageKey(userId, lab.id));
    (async () => {
      // Events an earlier visit left go out first, with the writer session they were recorded under.
      const knownWorkspace = readWorkspacePointer(storage, userId, lab.id);
      let conflict: EventConflict | null = null;
      if (knownWorkspace !== null) {
        conflict = (await flushStoredQueue(storage, queueStorageKey(userId, knownWorkspace))).conflict;
      }
      const workspace = await api.openWorkspace(lab.id);
      if (cancelled) return;
      try {
        storage?.setItem(workspacePointerKey(userId, lab.id), String(workspace.id));
      } catch {
        // storage blocked: the queue still works in memory
      }
      // Events the flush above could not send are never sent under the new session: the GET may
      // already have resynchronised to the autosave, and replaying them on top would duplicate text.
      const dropped = discardLeftoverEvents(storage, queueStorageKey(userId, workspace.id), workspace.writer_session ?? null);
      showSession(makeSession(workspace, []));
      // A stale_writer on old events only means another tab took over earlier; the server's
      // autosave handling covers it. Any other refusal, or dropped leftovers, means the editor
      // starts from the server's files.
      if ((conflict && conflict.reason !== "stale_writer") || dropped > 0) setResyncNotice(RESYNC_NOTICE);
      api.tutorHistory(workspace.id).then(setTutorMessages, () => undefined);
    })().catch((problem) => !cancelled && setLoadError(errorMessage(problem)));
    return () => {
      cancelled = true;
      unmounted.current = true;
      const current = sessionRef.current;
      sessionRef.current = null;
      if (current) {
        current.queue.stop();
        void current.queue.flush();
        current.files.dispose();
      }
    };
    // makeSession and showSession only use refs, state setters and values fixed for this lab.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lab.id, userId, storage]);

  useEffect(() => session?.queue.onStatus(setQueueStatus), [session]);

  // The editor itself.
  useEffect(() => {
    if (!session || !editorHost.current) return;
    const editor = monaco.editor.create(editorHost.current, {
      ...BASE_OPTIONS,
      model: session.files.model(activeRef.current),
      readOnly: stale.current || closed.current !== null,
    });
    editorRef.current = editor;
    const stopClipboard = recordEditorClipboard(editor, session.context, tracker, (model) =>
      session.files.fileOf(model),
    );
    const stopFocus = recordFocus(session.context);
    // After a resync the editor is rebuilt; put the cursor and scroll position back.
    const viewState = viewStates.current.get(activeRef.current);
    if (viewState) editor.restoreViewState(viewState);
    editor.focus();
    return () => {
      stopClipboard();
      stopFocus();
      editor.dispose();
      editorRef.current = null;
    };
  }, [session, tracker]);

  const saveNow = useCallback(async (): Promise<boolean> => {
    if (!session || recovering.current || stale.current || closed.current || session.queue.stopped) return false;
    if (saving.current) {
      // Wait for the save in progress, then save again if needed.
      await new Promise((resolve) => setTimeout(resolve, 200));
      return saveNow();
    }
    const version = session.files.version;
    if (version === savedVersion.current) return true;
    saving.current = true;
    setSaveState("saving");
    try {
      await api.saveFiles(session.workspace.id, session.queue.writerSession, session.files.files());
      savedVersion.current = version;
      setSaveState(session.files.version === version ? "saved" : "unsaved");
      return true;
    } catch (problem) {
      const closedFor = workClosedReason(problem);
      if (isStaleWriter(problem)) {
        enterStaleWriter();
        setSaveState("unsaved");
      } else if (closedFor) {
        enterClosed(closedFor);
        setSaveState("unsaved");
      } else {
        setSaveState("error");
      }
      return false;
    } finally {
      saving.current = false;
    }
  }, [session]);

  // Autosave every 3 seconds when something changed.
  useEffect(() => {
    if (!session) return;
    const timer = setInterval(() => {
      if (session.files.version !== savedVersion.current && !saving.current) void saveNow();
    }, AUTOSAVE_MS);
    return () => clearInterval(timer);
  }, [session, saveNow]);

  // Page hidden or closing: autosave and send what can be sent (best effort; pending events stay
  // in localStorage and go out on the next load, before the workspace is opened).
  useEffect(() => {
    if (!session) return;
    const keep = () => {
      if (recovering.current || stale.current || session.queue.stopped) return;
      if (session.files.version !== savedVersion.current) {
        api.saveFilesOnUnload(session.workspace.id, session.queue.writerSession, session.files.files());
      }
      session.queue.flushOnUnload();
    };
    const onVisibility = () => {
      if (document.visibilityState === "hidden") keep();
    };
    window.addEventListener("pagehide", keep);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.removeEventListener("pagehide", keep);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [session]);

  // Back in this tab after a while: a section may have been archived meanwhile.
  useEffect(() => {
    if (!session) return;
    const onVisible = () => {
      if (document.visibilityState === "visible" && !stale.current && !closed.current) void refreshSections();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
    // refreshSections only uses refs, state setters and values fixed for this lab.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session]);

  function openFile(name: string) {
    const editor = editorRef.current;
    if (!session || !editor) return;
    const model = session.files.model(name);
    if (!model) return;
    if (activeRef.current && session.files.model(activeRef.current)) {
      viewStates.current.set(activeRef.current, editor.saveViewState());
    }
    editor.setModel(model);
    const state = viewStates.current.get(name);
    if (state) editor.restoreViewState(state);
    editor.focus();
    activeRef.current = name;
    setActiveFile(name);
  }

  function refreshNames(open?: string) {
    if (!session) return;
    const names = session.files.names();
    setFileNames(names);
    if (!names.includes(entry)) setEntry(names.find((name) => name.endsWith(".py")) ?? names[0]);
    const target = open ?? (names.includes(activeRef.current) ? activeRef.current : names[0]);
    activeRef.current = "";
    openFile(target);
  }

  function submitFileAction(event: FormEvent) {
    event.preventDefault();
    if (!session || !fileAction) return;
    const name = fileAction.value.trim();
    try {
      if (fileAction.kind === "new") {
        const finalName = name.includes(".") ? name : `${name}.py`;
        session.files.create(finalName);
        setFileAction(null);
        refreshNames(finalName);
      } else {
        const oldName = activeRef.current;
        if (name !== oldName) {
          const problem = fileNameProblem(name, fileNames.filter((item) => item !== oldName));
          if (problem) throw new Error(problem);
          session.files.rename(oldName, name);
          viewStates.current.delete(oldName);
          if (entry === oldName) setEntry(name);
        }
        setFileAction(null);
        refreshNames(name);
      }
      setFileError(null);
    } catch (problem) {
      setFileError(errorMessage(problem));
    }
  }

  function deleteActiveFile() {
    if (!session) return;
    try {
      const name = activeRef.current;
      session.files.delete(name);
      viewStates.current.delete(name);
      setDeleting(false);
      setFileError(null);
      refreshNames();
    } catch (problem) {
      setFileError(errorMessage(problem));
      setDeleting(false);
    }
  }

  function switchSection(to: number) {
    if (!session || to === sectionRef.current) return;
    const from = sectionRef.current;
    sectionRef.current = to;
    session.queue.record("section_switch", { from, to }, to);
    setSectionId(to);
    try {
      storage?.setItem(sectionKey(lab.id), String(to));
    } catch {
      // ignore
    }
    const next = sectionsRef.current.find((item) => item.id === to);
    if (next && ((panel === "materials" && next.ai_level < 1) || (panel === "tutor" && next.ai_level < 2))) {
      setPanel("prompt");
    }
  }

  async function run() {
    if (!session || running) return;
    const blocked = blockedReason(session);
    if (blocked) {
      setActionError(blocked);
      return;
    }
    setActionError(null);
    const term = terminal.current;
    term?.clear();
    term?.writeNote(`Running ${entry} ...`);
    setRunning(true);
    // Try to send the recording first, but never hold the run up for long (429 or offline).
    const flushed = await flushBriefly(session.queue);
    const blockedNow = blockedReason(session);
    if (blockedNow) {
      term?.writeNote(blockedNow);
      setRunning(false);
      return;
    }
    if (!flushed) setActionError(STILL_SAVING_NOTE);
    runSession.current = startRun(
      api.runSocketUrl(session.workspace.id),
      {
        writer_session: session.queue.writerSession,
        section_id: sectionRef.current,
        entry,
        files: session.files.files(),
      },
      {
        onOutput: (stream, data) => {
          term?.write(stream === "stderr" ? `\x1b[31m${data}\x1b[0m` : data);
        },
        onExit: (exit) => {
          if (exit.timed_out) term?.writeNote("\r\nStopped: the program ran longer than the 10-second limit.");
          else term?.writeNote(`\r\nProgram finished with exit code ${exit.exit_code ?? "unknown"} (${exit.duration_ms} ms).`);
        },
        onError: (message, reason) => {
          term?.write(`\r\n\x1b[31m${message}\x1b[0m\r\n`);
          if (reason === "lab_archived" || reason === "not_enrolled") enterClosed(reason);
          else if (reason === "section_archived" || reason === "section_not_in_lab") void refreshSections();
        },
        // Another tab or device opened the lab: the same read-only state as a 409 on autosave.
        onStaleWriter: (message) => {
          term?.write(`\r\n\x1b[31m${message}\x1b[0m\r\n`);
          enterStaleWriter();
        },
        onClosed: () => {
          runSession.current = null;
          setRunning(false);
        },
      },
    );
    term?.focus();
  }

  async function prepareForServerAction(): Promise<void> {
    if (!session) throw new Error("The workspace is not loaded.");
    const blocked = blockedReason(session);
    if (blocked) throw new Error(blocked);
    // Tests and submit need the whole record on the server, so these do wait for it (briefly).
    const flushed = await flushBriefly(session.queue);
    const blockedNow = blockedReason(session);
    if (blockedNow) throw new Error(blockedNow);
    const saved = await saveNow();
    if (stale.current) throw new Error(STALE_WRITER_MESSAGE);
    if (closed.current) throw new Error(closedNotice(closed.current, 0));
    if (!flushed || !saved) throw new Error("Could not reach the server to save your work first. Try again.");
  }

  async function runTests(): Promise<TestResult[]> {
    await prepareForServerAction();
    try {
      const response = await api.runTests(session!.workspace.id, sectionRef.current!, entry);
      return response.results;
    } catch (problem) {
      throw refusalError(problem);
    }
  }

  async function submit(): Promise<void> {
    await prepareForServerAction();
    const submission = await api.submit(session!.workspace.id, entry);
    setSubmissions((current) => [submission, ...current]);
  }

  async function ask(question: string): Promise<void> {
    if (!session || sectionRef.current === null) return;
    const blocked = blockedReason(session);
    if (blocked) throw new Error(blocked);
    const flushed = await flushBriefly(session.queue);
    const blockedNow = blockedReason(session);
    if (blockedNow) throw new Error(blockedNow);
    setActionError(flushed ? null : STILL_SAVING_NOTE);
    let message: TutorMessage;
    try {
      message = await api.askTutor(session.workspace.id, sectionRef.current, question);
    } catch (problem) {
      // 503 tutor_unavailable: the question was recorded with an "unavailable" answer; show it in the log.
      const recorded = unavailableTutorMessage(problem);
      if (!recorded) throw refusalError(problem);
      message = recorded;
    }
    setTutorMessages((current) => [...current, message]);
  }

  if (loadError) {
    return (
      <div className="page">
        <ErrorText error={loadError} />
      </div>
    );
  }

  const level = section?.ai_level ?? 0;
  const panels: { name: PanelName; label: string; shown: boolean }[] = [
    { name: "prompt", label: "Task", shown: true },
    { name: "materials", label: "Materials", shown: level >= 1 },
    { name: "tutor", label: "Tutor", shown: level >= 2 },
    { name: "tests", label: "Tests", shown: true },
    { name: "submit", label: "Submit", shown: true },
  ];
  const pythonFiles = fileNames.filter((name) => name.endsWith(".py"));
  /** Another tab is the writer, or the lab takes no more work. */
  const readOnly = staleWriter || closedReason !== null;

  return (
    <div className="lab-student">
      {staleWriter && (
        <div className="banner banner-error" role="alert">
          {STALE_WRITER_MESSAGE}{" "}
          <button className="small" onClick={() => window.location.reload()}>
            Reload
          </button>
        </div>
      )}
      {closedReason && (
        <div className="banner banner-error" role="alert">
          {closedNotice(closedReason, queueStatus?.pending ?? 0)}{" "}
          {session && <Link to={`/workspaces/${session.workspace.id}/replay`}>Open my replay</Link>}
        </div>
      )}
      {filesRefused && (
        <div className="banner banner-error" role="alert">
          {filesRefused}{" "}
          <button className="small secondary" onClick={() => setFilesRefused(null)}>
            Dismiss
          </button>
        </div>
      )}
      <div className="lab-header">
        <div className="row">
          <Link to={`/courses/${lab.course_id}`}>Back</Link>
          <h1 className="lab-title">{lab.title}</h1>
          {section && <LevelBadge level={section.ai_level} large />}
          {lab.due_at && <span className="small-text muted">Due {formatDateTime(lab.due_at)}</span>}
          {session && (
            <Link className="small-text" to={`/workspaces/${session.workspace.id}/replay`}>
              My replay
            </Link>
          )}
        </div>
        <div className="section-tabs" role="tablist">
          {sections.map((item) => (
            <button
              key={item.id}
              role="tab"
              aria-selected={item.id === sectionId}
              className={`section-tab${item.id === sectionId ? " active" : ""}`}
              onClick={() => switchSection(item.id)}
              disabled={!session || readOnly}
            >
              {item.position}. {item.title} <span className={`level-dot level-${item.ai_level}`}>L{item.ai_level}</span>
            </button>
          ))}
        </div>
      </div>

      <div className="lab-body">
        <div className="editor-column">
          <div className="file-bar">
            <div className="file-tabs">
              {fileNames.map((name) => (
                <button
                  key={name}
                  className={`file-tab${name === activeFile ? " active" : ""}`}
                  onClick={() => openFile(name)}
                >
                  {name}
                </button>
              ))}
            </div>
            <div className="row">
              {fileAction ? (
                <form onSubmit={submitFileAction} className="row">
                  <input
                    autoFocus
                    className="file-name-input"
                    value={fileAction.value}
                    onChange={(e) => setFileAction({ ...fileAction, value: e.target.value })}
                    placeholder="name.py"
                  />
                  <button type="submit" className="small">
                    {fileAction.kind === "new" ? "Create" : "Rename"}
                  </button>
                  <button type="button" className="small secondary" onClick={() => setFileAction(null)}>
                    Cancel
                  </button>
                </form>
              ) : deleting ? (
                <>
                  <span className="small-text">Delete {activeFile}?</span>
                  <button className="small danger" onClick={deleteActiveFile}>
                    Delete
                  </button>
                  <button className="small secondary" onClick={() => setDeleting(false)}>
                    Cancel
                  </button>
                </>
              ) : (
                <>
                  <button className="small secondary" onClick={() => setFileAction({ kind: "new", value: "" })} disabled={!session || readOnly}>
                    New file
                  </button>
                  <button
                    className="small secondary"
                    onClick={() => setFileAction({ kind: "rename", value: activeFile })}
                    disabled={!session || readOnly}
                  >
                    Rename
                  </button>
                  <button
                    className="small secondary"
                    onClick={() => setDeleting(true)}
                    disabled={!session || readOnly || fileNames.length <= 1}
                  >
                    Delete
                  </button>
                </>
              )}
            </div>
          </div>
          <ErrorText error={fileError} />
          <div className="editor-host" ref={editorHost}>
            {!session && <p className="muted page">Loading your workspace...</p>}
          </div>
          <div className="run-bar">
            <button onClick={() => void run()} disabled={!session || readOnly || running || pythonFiles.length === 0}>
              {running ? "Running..." : "Run"}
            </button>
            <button className="secondary" onClick={() => runSession.current?.stop()} disabled={!running}>
              Stop
            </button>
            <label className="inline small-text">
              File to run
              <select value={entry} onChange={(e) => setEntry(e.target.value)}>
                {pythonFiles.map((name) => (
                  <option key={name}>{name}</option>
                ))}
              </select>
            </label>
            <span className="status small-text">
              {saveState === "saved" && "All changes saved"}
              {saveState === "saving" && "Saving..."}
              {saveState === "unsaved" && "Changes not saved yet"}
              {saveState === "error" && <span className="error-inline">Could not save, retrying</span>}
              {queueStatus?.failing && (
                <span className="error-inline"> - recording not sent yet ({queueStatus.pending} events kept)</span>
              )}
              {queueStatus && queueStatus.rejected > 0 && (
                <span className="error-inline"> - {queueStatus.rejected} recorded events were refused by the server</span>
              )}
              {queueStatus && queueStatus.rejectedPastes > 0 && (
                <span className="error-inline">
                  {" "}
                  - {queueStatus.rejectedPastes === 1 ? "a paste was" : `${queueStatus.rejectedPastes} pastes were`} not
                  recorded as a paste (the server refused it); the pasted text is still in your record as edits
                </span>
              )}
              {queueStatus?.otherWriter && (
                <span className="error-inline"> - this lab is open in another tab or device; use only one</span>
              )}
              {resyncing && <span className="error-inline"> - re-synchronising with the server...</span>}
            </span>
          </div>
          {resyncNotice && !resyncing && (
            <div className="resync-notice small-text" role="status">
              <span>{resyncNotice}</span>
              <button className="link-button small-text" onClick={() => setResyncNotice(null)}>
                Dismiss
              </button>
            </div>
          )}
          {sectionNotice && (
            <div className="resync-notice small-text" role="status">
              <span>{sectionNotice}</span>
              <button className="link-button small-text" onClick={() => setSectionNotice(null)}>
                Dismiss
              </button>
            </div>
          )}
          <ErrorText error={actionError} />
          <RunTerminal
            acceptsInput={running}
            onLine={(line) => runSession.current?.sendStdin(line)}
            onInterrupt={() => runSession.current?.stop()}
            ref={terminal}
          />
        </div>

        <aside className="side-panel">
          <div className="panel-tabs">
            {panels
              .filter((item) => item.shown)
              .map((item) => (
                <button
                  key={item.name}
                  className={`panel-tab${panel === item.name ? " active" : ""}`}
                  onClick={() => setPanel(item.name)}
                >
                  {item.label}
                </button>
              ))}
          </div>
          <div className="panel-content">
            {!section && <p className="muted">This lab has no sections yet.</p>}
            {section && panel === "prompt" && (
              <div className="stack">
                <h2>
                  {section.position}. {section.title}
                </h2>
                <LevelBadge level={section.ai_level} />
                <p className="small-text">
                  {section.ai_level === 0 && "Closed book: no materials and no AI help in this section."}
                  {section.ai_level === 1 && "Assigned materials: you may use the files in the Materials tab. No AI help."}
                  {section.ai_level === 2 &&
                    "Course tutor: you may use the Materials and ask the course tutor. No other AI help."}{" "}
                  Pasting is allowed and recorded.
                </p>
                <div className="prewrap prompt">{section.prompt || <span className="muted">No prompt.</span>}</div>
              </div>
            )}
            {section && panel === "materials" && level >= 1 && <MaterialsPanel key={section.id} section={section} />}
            {section && panel === "tutor" && level >= 2 && (
              <TutorPanel section={section} messages={tutorMessages} ask={ask} />
            )}
            {section && panel === "tests" && <TestsPanel section={section} runTests={runTests} />}
            {panel === "submit" && session && (
              <SubmitPanel workspaceId={session.workspace.id} dueAt={lab.due_at} submissions={submissions} submit={submit} />
            )}
          </div>
        </aside>
      </div>
    </div>
  );
}
