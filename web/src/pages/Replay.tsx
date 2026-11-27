import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Link, useParams } from "react-router";

import { api, type TestResult, type TutorMessage, type WorkspaceRecord } from "../api";
import { useAuth } from "../auth";
import { LateTag, TestResults } from "../components/TestResults";
import {
  ErrorText,
  EvidenceNote,
  LevelBadge,
  PageError,
  RECEIPT_NOTE,
  Receipt,
  errorMessage,
  useLoad,
} from "../components/ui";
import { BASE_OPTIONS, monaco } from "../editor/monaco";
import { verifyChain, type ChainCheck, type ChainEvent } from "../shared/chain";
import { ReplayIndex, type Change } from "../shared/replay";
import {
  MARKER_LABELS,
  countPasswordResets,
  describe,
  describePasswordReset,
  earlierPasswordResets,
  eventTimes,
  insertedRanges,
  markerKind,
  rulesAt,
  rulesReason,
  sectionAtPosition,
  tutorQuestionPositions,
  type MarkerKind,
  type RulesInEffect,
} from "./replayHelpers";
import { RESULT_LABELS, countResults, resultState, testsText } from "./testResults";
import { formatDateTime, formatDuration, plural, sectionTitle, summarySectionLabel } from "../shared/summary";

const SPEEDS = [1, 2, 4, 8, 16, 32];
const TICK_MS = 50;
/** While playing, a pause longer than this (in recorded time) is skipped. */
const MAX_PLAY_GAP_MS = 2000;

function Output({ label, text, className }: { label: string; text: unknown; className?: string }) {
  if (typeof text !== "string" || text === "") return null;
  return (
    <>
      <div className="muted small-text">{label}</div>
      <pre className={className}>{text}</pre>
    </>
  );
}

function EventDetails({ event, record }: { event: ChainEvent; record: WorkspaceRecord }) {
  const payload = event.payload;
  const sections = record.sections;
  if (event.type === "run") {
    return (
      <div>
        <p>
          Exit code {String(payload.exit_code ?? "none")}
          {payload.timed_out ? ", stopped at the 10-second limit" : ""}, {String(payload.duration_ms)} ms
        </p>
        <Output label="input typed (stdin)" text={payload.stdin} />
        <Output label="output (stdout)" text={payload.stdout} />
        <Output label="errors (stderr)" text={payload.stderr} className="stderr" />
      </div>
    );
  }
  if (event.type === "paste") {
    return (
      <div>
        <p>
          {payload.external
            ? "This text did not come from a copy inside the editor."
            : "This text was copied or cut inside the editor shortly before."}
        </p>
        <Output label="pasted text" text={payload.content} />
      </div>
    );
  }
  if (event.type === "tutor_question" || event.type === "tutor_answer") {
    const messageId = payload.message_id;
    const answer = record.events.find((item) => item.type === "tutor_answer" && item.payload.message_id === messageId);
    const question = record.events.find(
      (item) => item.type === "tutor_question" && item.payload.message_id === messageId,
    );
    const citations =
      (answer?.payload.citations as { filename: string; page: number; location?: string | null }[] | undefined) ?? [];
    return (
      <div>
        <div className="muted small-text">question</div>
        <div className="prewrap">{String(question?.payload.question ?? "")}</div>
        <div className="muted small-text">
          answer
          {answer?.payload.status === "declined" && " (declined)"}
          {answer?.payload.status === "unavailable" && " (the tutor was unavailable; no answer was given)"}
        </div>
        <div className="prewrap">{String(answer?.payload.answer ?? "(no answer recorded)")}</div>
        {citations.length > 0 && (
          <p className="small-text">
            Sources:{" "}
            {citations.map((citation) => `${citation.filename}, ${citation.location || `page ${citation.page}`}`).join("; ")}
          </p>
        )}
        {Number(answer?.payload.code_lines_removed ?? 0) > 0 && (
          <p className="small-text muted">{String(answer?.payload.code_lines_removed)} lines of code were removed.</p>
        )}
      </div>
    );
  }
  if (event.type === "test_run" || event.type === "submit") {
    const results = ((event.type === "submit" ? payload.test_results : payload.results) as TestResult[]) ?? [];
    return (
      <div>
        {event.type === "submit" && <p>Replay of the record matched the submitted files: {payload.replay_matches ? "yes" : "no"}</p>}
        {results.length === 0 && <p className="muted">No tests.</p>}
        <ul className="plain-list">
          {results.map((result) => (
            <li key={result.test_id}>
              {RESULT_LABELS[resultState(result)]}: {result.name}
              {resultState(result) === "not_run" && <span className="muted small-text"> (the runner was unavailable)</span>}
            </li>
          ))}
        </ul>
      </div>
    );
  }
  if (event.type === "material_view") {
    return <p>The student opened {String(payload.filename ?? "a material")} in the Materials panel.</p>;
  }
  if (event.type === "section_rules") {
    const ruleSections = Array.isArray(payload.sections)
      ? (payload.sections as { id: number; title?: string; ai_level?: number; tutor_code_line_limit?: number; archived?: boolean }[])
      : [];
    return (
      <div>
        <p>
          The server recorded the lab's rules because {rulesReason(payload.reason)}. From here on these rules applied
          {payload.lab_archived ? " (the lab was archived)" : ""}:
        </p>
        <ul className="plain-list small-text">
          {ruleSections.map((item) => (
            <li key={item.id}>
              {item.title ?? `Section ${item.id}`}: <LevelBadge level={Number(item.ai_level)} />
              {item.ai_level === 2 && ` tutor code-line limit ${String(item.tutor_code_line_limit)}`}
              {item.archived && " (archived)"}
            </li>
          ))}
        </ul>
      </div>
    );
  }
  if (event.type === "section_switch") {
    return (
      <p>
        From {sectionTitle(sections, (payload.from ?? payload.archived_section_id ?? null) as number | null)} to{" "}
        {sectionTitle(sections, payload.to as number | null)}
        {payload.reason === "section_archived" && " (the professor archived the section the student was in)"}
      </p>
    );
  }
  if (event.type === "workspace_created" && earlierPasswordResets(event).length > 0) {
    return (
      <div>
        <p>The account had password resets before this lab was opened:</p>
        <ul className="plain-list small-text">
          {earlierPasswordResets(event).map((item, index) => (
            <li key={index}>
              {describePasswordReset(item)}
              {typeof item.at === "string" ? `, ${formatDateTime(item.at)}` : ""}
            </li>
          ))}
        </ul>
      </div>
    );
  }
  if (event.type === "password_reset") {
    return (
      <p>
        {describePasswordReset(payload)}
        {typeof payload.by_user_id === "number" && payload.stage !== "link_used" ? ` (user #${payload.by_user_id})` : ""}.
        {" "}The server recorded this; it changes no files.
      </p>
    );
  }
  if (event.type === "resync") {
    return (
      <p>
        {String(payload.reason ?? "")}. The autosaved files differed from what the record rebuilds, so the server
        recorded the autosaved files openly at this point.
      </p>
    );
  }
  if (event.type === "edit") {
    const changes = (payload.changes as Change[]) ?? [];
    return (
      <div>
        {changes.map((change, index) => (
          <div key={index} className="small-text">
            {change.length > 0 && `Replaced ${plural(change.length, "character")} at ${change.offset}`}
            {change.length === 0 && `Inserted at ${change.offset}`}
            {change.text && (
              <>
                : <code className="inline-code">{change.text.length > 200 ? change.text.slice(0, 200) + "..." : change.text}</code>
              </>
            )}
          </div>
        ))}
      </div>
    );
  }
  return null;
}

const STATUS_LABELS: Record<string, string> = {
  answered: "Answered",
  declined: "Declined",
  unavailable: "Tutor unavailable",
};

/**
 * Every tutor question and answer in the record (the AI log). Students see it on their own replay,
 * professors on any student's (transparency rule). A click moves the timeline to the question.
 */
function AiLog({
  record,
  position,
  onJump,
}: {
  record: WorkspaceRecord;
  position: number;
  onJump: (to: number) => void;
}) {
  const positions = useMemo(() => tutorQuestionPositions(record.events), [record.events]);
  const messages: TutorMessage[] = record.tutor_messages ?? [];
  return (
    <section className="panel ai-log">
      <h2>AI log ({messages.length})</h2>
      <p className="muted small-text">
        Every question asked to the course tutor in this lab, with the answer exactly as the student saw it.
        {messages.length > 0 && " Click a question to move the replay to that moment."}
      </p>
      {messages.length === 0 && <p className="muted">No tutor questions.</p>}
      <div className="stack">
        {messages.map((message) => {
          const at = positions.get(message.id);
          const isCurrent = at !== undefined && (position === at || position === at + 1);
          return (
            <div key={message.id} className={`ai-log-item${isCurrent ? " current" : ""}`}>
              <div className="row wrap small-text">
                {at !== undefined ? (
                  <button className="link-button" onClick={() => onJump(at)}>
                    Event {at + 1}, {formatDateTime(message.created_at)}
                  </button>
                ) : (
                  <span className="muted">{formatDateTime(message.created_at)} (not found in the record)</span>
                )}
                <span className="muted">in {sectionTitle(record.sections, message.section_id)}</span>
                <span className={`tag${message.status === "unavailable" ? " tag-unavailable" : ""}`}>
                  {STATUS_LABELS[message.status] ?? message.status}
                </span>
              </div>
              <div className="muted small-text">question</div>
              <div className="prewrap">{message.question}</div>
              <div className="muted small-text">answer</div>
              <div className={`prewrap${message.status === "answered" ? "" : " muted"}`}>{message.answer}</div>
              {message.citations.length > 0 && (
                <p className="small-text">
                  Sources:{" "}
                  {message.citations
                    .map((citation) => `${citation.filename}, ${citation.location || `page ${citation.page}`}`)
                    .join("; ")}
                </p>
              )}
              <p className="small-text muted">
                {message.code_lines_removed > 0
                  ? `${plural(message.code_lines_removed, "line")} of code removed by the code-line limit.`
                  : "No code removed."}
              </p>
            </div>
          );
        })}
      </div>
    </section>
  );
}

function SummaryPanel({ record }: { record: WorkspaceRecord }) {
  const { total, sections } = record.summary;
  // Older summaries do not count material views; the column is shown once the server sends them.
  const showViews = total.material_views !== undefined || sections.some((section) => section.material_views !== undefined);
  const views = (value: number | undefined) => (value === undefined ? "-" : value);
  const resets = countPasswordResets(record.events);
  return (
    <div className="stack">
      <h2>Summary</h2>
      <table>
        <thead>
          <tr>
            <th>Section</th>
            <th>Active time</th>
            <th>Runs</th>
            <th>Test runs</th>
            <th>Pastes from outside</th>
            <th>Pasted characters</th>
            <th>AI questions</th>
            {showViews && <th>Material views</th>}
          </tr>
        </thead>
        <tbody>
          {sections.map((section) => (
            <tr key={String(section.section_id)}>
              <td>{summarySectionLabel(record.sections, section.section_id)}</td>
              <td>{formatDuration(section.active_seconds)}</td>
              <td>{section.runs}</td>
              <td>{section.test_runs}</td>
              <td>{section.pastes}</td>
              <td>{section.paste_chars}</td>
              <td>{section.ai_questions}</td>
              {showViews && <td>{views(section.material_views)}</td>}
            </tr>
          ))}
          <tr className="total-row">
            <td>Total</td>
            <td>{formatDuration(total.active_seconds)}</td>
            <td>{total.runs}</td>
            <td>{total.test_runs}</td>
            <td>{total.pastes}</td>
            <td>{total.paste_chars}</td>
            <td>{total.ai_questions}</td>
            {showViews && <td>{views(total.material_views)}</td>}
          </tr>
        </tbody>
      </table>
      <p className="muted small-text">
        Active time counts the time between recorded events, leaving out gaps over a minute and time while the window
        had lost focus.
      </p>
      <p className="small-text">
        Password resets: {resets.resets}
        {resets.linksCreated > 0 && ` (${plural(resets.linksCreated, "reset link")} created)`}
        {resets.earlier > 0 && `; ${resets.earlier} of these before this lab was opened`}
      </p>
    </div>
  );
}

function ChainStatus({ record }: { record: WorkspaceRecord }) {
  const [browserCheck, setBrowserCheck] = useState<ChainCheck | null>(null);
  useEffect(() => {
    let cancelled = false;
    verifyChain(record.events).then((result) => !cancelled && setBrowserCheck(result));
    return () => {
      cancelled = true;
    };
  }, [record]);
  return (
    <div className="stack">
      <h2>Record integrity</h2>
      <p className={record.chain.ok ? "ok" : "error"}>
        Server check: {record.chain.ok ? "the hash chain is intact" : `the hash chain breaks at event ${record.chain.first_bad_seq}`}
      </p>
      <p className={browserCheck ? (browserCheck.ok ? "ok" : "error") : "muted"}>
        Checked again in this browser:{" "}
        {!browserCheck
          ? "checking..."
          : browserCheck.ok
            ? `all ${record.events.length} event hashes and links match`
            : `mismatch at event ${browserCheck.firstBadSeq}`}
      </p>
    </div>
  );
}

/** The AI level and tutor limit that held at the current scrubber position, for the section the student was in. */
function RulesNow({ rules }: { rules: RulesInEffect | null }) {
  if (!rules) return null;
  return (
    <div className="rules-now small-text" role="status">
      <span>Rules at this point in {rules.title}:</span>
      {rules.ai_level !== null ? <LevelBadge level={rules.ai_level} /> : <span className="muted">level not recorded</span>}
      {rules.ai_level === 2 && rules.tutor_code_line_limit !== null && (
        <span>tutor code-line limit {rules.tutor_code_line_limit}</span>
      )}
      {rules.archived && <span className="tag tag-archived">Section archived</span>}
      {rules.lab_archived && <span className="tag tag-archived">Lab archived</span>}
      <span className="muted">
        {rules.source === "recorded"
          ? `(recorded in the log at #${rules.sinceSeq})`
          : "(the log recorded no rules up to here; these are the current settings)"}
      </span>
    </div>
  );
}

function ReplayView({ record }: { record: WorkspaceRecord }) {
  const events = record.events;
  const index = useMemo(() => new ReplayIndex(events), [events]);
  const times = useMemo(() => eventTimes(events), [events]);
  const markers = useMemo(
    () =>
      events
        .map((event, position) => ({ position, kind: markerKind(event), event }))
        .filter((item): item is { position: number; kind: MarkerKind; event: ChainEvent } => item.kind !== null),
    [events],
  );
  const [position, setPosition] = useState(events.length - 1);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(4);
  const [selectedFile, setSelectedFile] = useState<string | null>(null);
  const [follow, setFollow] = useState(true);
  const clock = useRef(0);
  const editorHost = useRef<HTMLDivElement>(null);
  const editor = useRef<monaco.editor.IStandaloneCodeEditor | null>(null);
  const decorations = useRef<monaco.editor.IEditorDecorationsCollection | null>(null);

  const event = events[position] ?? null;
  const files = useMemo(() => index.filesAt(position), [index, position]);
  const fileNames = useMemo(() => (files ? Object.keys(files).sort() : []), [files]);

  // Follow the file being edited.
  const eventFile = event && typeof event.payload.file === "string" ? (event.payload.file as string) : null;
  const shownFile =
    follow && eventFile && files && Object.prototype.hasOwnProperty.call(files, eventFile)
      ? eventFile
      : selectedFile && fileNames.includes(selectedFile)
        ? selectedFile
        : (fileNames.find((name) => name === "main.py") ?? fileNames[0] ?? null);

  useEffect(() => {
    if (!editorHost.current) return;
    const model = monaco.editor.createModel("", "python");
    model.setEOL(monaco.editor.EndOfLineSequence.LF);
    const created = monaco.editor.create(editorHost.current, {
      ...BASE_OPTIONS,
      model,
      readOnly: true,
      domReadOnly: true,
    });
    editor.current = created;
    decorations.current = created.createDecorationsCollection();
    return () => {
      created.dispose();
      model.dispose();
      editor.current = null;
    };
  }, []);

  useEffect(() => {
    const model = editor.current?.getModel();
    if (!model) return;
    const text = files && shownFile ? (files[shownFile] ?? "") : "";
    if (model.getValue() !== text) model.setValue(text);
    const ranges: monaco.editor.IModelDeltaDecoration[] = [];
    if (event && event.type === "edit" && event.payload.file === shownFile) {
      for (const [start, end] of insertedRanges((event.payload.changes as Change[]) ?? [])) {
        const from = model.getPositionAt(start);
        const to = model.getPositionAt(Math.max(end, start + 1));
        ranges.push({
          range: new monaco.Range(from.lineNumber, from.column, to.lineNumber, to.column),
          options: { inlineClassName: "replay-change", className: end === start ? "replay-delete" : undefined },
        });
      }
      if (ranges.length) editor.current?.revealRangeInCenterIfOutsideViewport(ranges[0].range);
    }
    decorations.current?.set(ranges);
  }, [files, shownFile, event]);

  // Playback: advances through recorded time at the chosen speed, skipping long pauses.
  useEffect(() => {
    if (!playing) return;
    const timer = setInterval(() => {
      setPosition((current) => {
        if (current >= events.length - 1) {
          setPlaying(false);
          return current;
        }
        clock.current += TICK_MS * speed;
        let next = current;
        while (next + 1 < events.length && times[next + 1] <= clock.current) next++;
        if (next + 1 < events.length && times[next + 1] - clock.current > MAX_PLAY_GAP_MS) {
          clock.current = times[next + 1] - MAX_PLAY_GAP_MS;
        }
        return next;
      });
    }, TICK_MS);
    return () => clearInterval(timer);
  }, [playing, speed, events.length, times]);

  function jump(to: number) {
    const clamped = Math.max(0, Math.min(events.length - 1, to));
    setPosition(clamped);
    clock.current = times[clamped] ?? 0;
  }

  function togglePlay() {
    if (playing) return setPlaying(false);
    if (position >= events.length - 1) jump(0);
    else clock.current = times[position] ?? 0;
    setPlaying(true);
  }

  if (events.length === 0) return <p className="muted">There are no recorded events yet.</p>;

  const startTime = times[0];
  const eventSection = event ? record.sections.find((section) => section.id === event.section_id) : undefined;
  const rules = event
    ? rulesAt(record.rules_history, record.sections, event.seq, sectionAtPosition(events, position))
    : null;

  return (
    <div className="replay">
      <div className="timeline">
        <div className="row">
          <button onClick={togglePlay}>{playing ? "Pause" : "Play"}</button>
          <button className="secondary small" onClick={() => jump(position - 1)}>
            Back one
          </button>
          <button className="secondary small" onClick={() => jump(position + 1)}>
            Forward one
          </button>
          <label className="inline small-text">
            Speed
            <select value={speed} onChange={(e) => setSpeed(Number(e.target.value))}>
              {SPEEDS.map((value) => (
                <option key={value} value={value}>
                  {value}x
                </option>
              ))}
            </select>
          </label>
          <span className="small-text">
            Event {position + 1} of {events.length}
            {event && ` - ${formatDateTime(event.server_ts)}`}
            {` - ${formatDuration(Math.round((times[position] - startTime) / 1000))} after start`}
          </span>
        </div>
        <RulesNow rules={rules} />
        <div className="scrubber">
          <input
            type="range"
            min={0}
            max={events.length - 1}
            value={position}
            onChange={(e) => {
              setPlaying(false);
              jump(Number(e.target.value));
            }}
            aria-label="Timeline"
          />
          <div className="markers">
            {markers.map((marker) => (
              <button
                key={marker.position}
                className={`marker marker-${marker.kind}`}
                style={{ left: `${events.length > 1 ? (marker.position / (events.length - 1)) * 100 : 0}%` }}
                title={`${MARKER_LABELS[marker.kind]}: event ${marker.position + 1}`}
                onClick={() => {
                  setPlaying(false);
                  jump(marker.position);
                }}
              />
            ))}
          </div>
        </div>
        <div className="legend small-text">
          {(Object.keys(MARKER_LABELS) as MarkerKind[]).map((kind) => (
            <span key={kind}>
              <span className={`marker-swatch marker-${kind}`} /> {MARKER_LABELS[kind]}
            </span>
          ))}
          <span className="muted">While playing, pauses over 2 s are skipped.</span>
        </div>
      </div>

      <div className="replay-body">
        <div className="replay-code">
          <div className="file-bar">
            <div className="file-tabs">
              {fileNames.map((name) => (
                <button
                  key={name}
                  className={`file-tab${name === shownFile ? " active" : ""}`}
                  onClick={() => {
                    setSelectedFile(name);
                    setFollow(false);
                  }}
                >
                  {name}
                </button>
              ))}
            </div>
            <label className="inline small-text">
              <input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} /> Follow edits
            </label>
          </div>
          {!files && (
            <p className="error">
              The files cannot be rebuilt from event {(index.brokenStretchAt(position)?.start ?? 0) + 1} until
              the next resync: {index.brokenStretchAt(position)?.reason}
            </p>
          )}
          <div className="editor-host replay-editor" ref={editorHost} />
        </div>
        <div className="replay-details">
          <h2>This event</h2>
          {event && (
            <div className="stack">
              <div>
                <strong>{describe(event)}</strong>
              </div>
              <div className="small-text muted">
                #{event.seq}, received {formatDateTime(event.server_ts)}
                {eventSection && (
                  <>
                    {" "}
                    in {eventSection.title} <LevelBadge level={eventSection.ai_level} />
                  </>
                )}
              </div>
              <EventDetails event={event} record={record} />
            </div>
          )}
          <h3>Marked moments</h3>
          {markers.length === 0 && (
            <p className="muted small-text">No pastes from outside, runs, tutor questions, resyncs, submits, rule changes or password resets.</p>
          )}
          <ul className="plain-list marker-list">
            {markers.map((marker) => (
              <li key={marker.position}>
                <button
                  className={`link-button${marker.position === position ? " current" : ""}`}
                  onClick={() => {
                    setPlaying(false);
                    jump(marker.position);
                  }}
                >
                  <span className={`marker-swatch marker-${marker.kind}`} /> {describe(marker.event)}
                </button>
                <span className="muted small-text"> {formatDateTime(marker.event.server_ts)}</span>
              </li>
            ))}
          </ul>
        </div>
      </div>
      <AiLog
        record={record}
        position={position}
        onJump={(to) => {
          setPlaying(false);
          jump(to);
          window.scrollTo({ top: 0, behavior: "smooth" });
        }}
      />
    </div>
  );
}

/** Professors: run the lab's tests again on the student's current files or on one submission. */
function ProfessorTests({ record }: { record: WorkspaceRecord }) {
  const [source, setSource] = useState("current");
  const [sectionChoice, setSectionChoice] = useState("all");
  const [entry, setEntry] = useState("main.py");
  const [results, setResults] = useState<TestResult[] | null>(null);
  const [ranOn, setRanOn] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submission = record.submissions.find((item) => String(item.id) === source) ?? null;
  const files = submission ? submission.snapshot : record.workspace.files;
  const pythonFiles = Object.keys(files ?? {})
    .filter((name) => name.endsWith(".py"))
    .sort();
  const chosenEntry = pythonFiles.includes(entry) ? entry : (pythonFiles[0] ?? "main.py");

  async function run(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const sectionId = sectionChoice === "all" ? null : Number(sectionChoice);
      const response = await api.professorTests(record.workspace.id, sectionId, submission?.id ?? null, chosenEntry);
      setResults(response.results);
      const what = submission ? `the submission of ${formatDateTime(submission.submitted_at)}` : "the current files";
      const where = sectionId === null ? "all sections" : sectionTitle(record.sections, sectionId);
      setRanOn(`${what}, ${where}${response.entry ? `, running ${response.entry}` : ""}`);
    } catch (problem) {
      setError(errorMessage(problem));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel">
      <h2>Run the tests</h2>
      <p className="muted small-text">
        Runs this lab's tests in the sandbox. Nothing is added to the student's record. Results are advisory: read
        the code before grading on them.
      </p>
      <form onSubmit={run} className="row wrap">
        <label className="inline small-text">
          Files
          <select value={source} onChange={(e) => setSource(e.target.value)}>
            <option value="current">Current files</option>
            {record.submissions.map((item) => (
              <option key={item.id} value={String(item.id)}>
                Submission of {formatDateTime(item.submitted_at)}
                {item.late ? " (late)" : ""}
              </option>
            ))}
          </select>
        </label>
        <label className="inline small-text">
          Section
          <select value={sectionChoice} onChange={(e) => setSectionChoice(e.target.value)}>
            <option value="all">All sections</option>
            {record.sections.map((item) => (
              <option key={item.id} value={String(item.id)}>
                {item.position}. {item.title}
              </option>
            ))}
          </select>
        </label>
        <label className="inline small-text">
          File to run
          <select value={chosenEntry} onChange={(e) => setEntry(e.target.value)}>
            {pythonFiles.map((name) => (
              <option key={name}>{name}</option>
            ))}
          </select>
        </label>
        <button type="submit" disabled={busy}>
          {busy ? "Running tests..." : "Run tests"}
        </button>
      </form>
      <ErrorText error={error} />
      {results && (
        <div className="stack">
          <p className="small-text muted">Ran on {ranOn}.</p>
          <TestResults results={results} />
        </div>
      )}
    </section>
  );
}

/** Fetches the signed bundle and saves it, so a failure shows a message instead of an error file. */
function ExportButton({ workspaceId }: { workspaceId: number }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function download() {
    setBusy(true);
    setError(null);
    try {
      const { blob, filename } = await api.exportBundle(workspaceId);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (problem) {
      setError(`The bundle could not be exported: ${errorMessage(problem)}`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      <button onClick={() => void download()} disabled={busy}>
        {busy ? "Exporting..." : "Export signed bundle"}
      </button>
      <ErrorText error={error} />
    </div>
  );
}

export default function ReplayPage() {
  const workspaceId = Number(useParams().workspaceId);
  const { user } = useAuth();
  const record = useLoad(() => api.record(workspaceId), [workspaceId]);

  if (record.error) return <PageError error={record.error} status={record.errorStatus} retry={record.reload} />;
  if (!record.data) return <p className="page">Loading the record...</p>;
  const data = record.data;
  const isOwn = user?.id === data.student.id;

  return (
    <div className="page wide">
      <p>
        <Link to={`/labs/${data.lab.id}`}>{isOwn ? "Back to the lab" : "Lab"}</Link>
        {!isOwn && (
          <>
            {" "}
            - <Link to={`/labs/${data.lab.id}/dashboard`}>Dashboard</Link>
          </>
        )}
      </p>
      <div className="row wrap">
        <h1>
          Replay: {data.student.name} - {data.lab.title}
        </h1>
        <ExportButton workspaceId={workspaceId} />
      </div>
      <p className="muted">
        {data.course.name}, {data.course.term}. {isOwn ? "This is exactly what your professor sees." : "The student sees exactly this view of their own work."}
      </p>
      <EvidenceNote />
      <ReplayView record={data} />
      {!isOwn && <ProfessorTests record={data} />}
      <div className="two-columns">
        <SummaryPanel record={data} />
        <div className="stack">
          <ChainStatus record={data} />
          <h2>Submissions</h2>
          {data.submissions.length === 0 && <p className="muted">Not submitted.</p>}
          <ul className="plain-list">
            {data.submissions.map((submission) => (
              <li key={submission.id}>
                {formatDateTime(submission.submitted_at)} <LateTag late={submission.late} />, replay matches:{" "}
                {submission.replay_matches ? "yes" : "no"}, tests {testsText(countResults(submission.test_results))}
                {submission.chain_head && (
                  <>
                    {" "}
                    <Receipt chainHead={submission.chain_head} />
                  </>
                )}
              </li>
            ))}
          </ul>
          {data.submissions.some((submission) => submission.chain_head) && (
            <p className="muted small-text">{RECEIPT_NOTE}</p>
          )}
        </div>
      </div>
    </div>
  );
}
