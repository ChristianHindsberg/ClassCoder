import { useState, type FormEvent } from "react";
import { Link } from "react-router";

import { api, type LabDetail, type Section, type SectionInput, type TestCase, type TestCaseInput } from "../api";
import { ARCHIVE_NOTE, ArchivedTag, ConfirmButton, ErrorText, LevelBadge, errorMessage } from "../components/ui";
import { LEVEL_NAMES, formatDateTime } from "../shared/summary";
import { fromDateInputValue, toDateInputValue } from "./labDates";
import { movedOrder } from "./sectionOrder";

const MVP_LEVELS = [0, 1, 2];

function LevelSelect({ value, onChange }: { value: number; onChange: (level: number) => void }) {
  return (
    <select value={value} onChange={(e) => onChange(Number(e.target.value))}>
      {MVP_LEVELS.map((level) => (
        <option key={level} value={level}>
          {level}: {LEVEL_NAMES[level]}
        </option>
      ))}
    </select>
  );
}

function SectionFields({ value, onChange }: { value: SectionInput; onChange: (value: SectionInput) => void }) {
  return (
    <div className="stack">
      <label>
        Title
        <input value={value.title} onChange={(e) => onChange({ ...value, title: e.target.value })} required maxLength={200} />
      </label>
      <label>
        Prompt (what the student should do)
        <textarea rows={5} value={value.prompt} onChange={(e) => onChange({ ...value, prompt: e.target.value })} />
      </label>
      <div className="row wrap">
        <label className="inline">
          AI level
          <LevelSelect value={value.ai_level} onChange={(ai_level) => onChange({ ...value, ai_level })} />
        </label>
        <label className="inline">
          Tutor code-line limit
          <input
            type="number"
            min={0}
            max={20}
            value={value.tutor_code_line_limit}
            onChange={(e) => onChange({ ...value, tutor_code_line_limit: Number(e.target.value) })}
            disabled={value.ai_level !== 2}
          />
        </label>
      </div>
      <p className="muted small-text">
        0 Closed book: no materials, no AI. 1 Assigned materials: the files below, no AI. 2 Course tutor: the files
        below and a tutor that answers from them, with at most the line limit of code per answer.
      </p>
    </div>
  );
}

function Materials({ section, reload }: { section: Section; reload: () => void }) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  /** Warnings from uploads in this visit (for example: no text found, so the tutor cannot use it), by material id. */
  const [warnings, setWarnings] = useState<Record<number, string>>({});

  async function upload(files: FileList | null) {
    if (!files || files.length === 0) return;
    setError(null);
    setBusy(true);
    let uploaded = false;
    try {
      for (const file of Array.from(files)) {
        if (file.size > 25 * 1024 * 1024) throw new Error(`${file.name} is larger than 25 MB.`);
        const material = await api.uploadMaterial(section.id, file);
        uploaded = true;
        const warning = material.warning;
        if (warning) setWarnings((current) => ({ ...current, [material.id]: warning }));
      }
    } catch (problem) {
      setError(errorMessage(problem));
    } finally {
      setBusy(false);
      // Files uploaded before a failure are stored, so show them either way.
      if (uploaded) reload();
    }
  }

  async function remove(materialId: number) {
    await api.deleteMaterial(materialId);
    reload();
  }

  return (
    <div className="stack">
      <h3>Materials</h3>
      {section.ai_level === 0 && (
        <p className="muted small-text">This section is closed book: students do not see these materials.</p>
      )}
      {section.materials.length === 0 && <p className="muted">No materials yet.</p>}
      <ul className="plain-list">
        {section.materials.map((material) => (
          <li key={material.id} className="row">
            <a href={api.materialFileUrl(material.id)} target="_blank" rel="noreferrer">
              {material.filename}
            </a>
            <span className="muted small-text">
              {material.kind}
              {material.chunks !== undefined && `, ${material.chunks} indexed parts`}
            </span>
            {warnings[material.id] && (
              <span className="small-text upload-warning" role="status">
                {warnings[material.id]}
              </span>
            )}
            <ConfirmButton
              label="Delete"
              question={`Delete ${material.filename}?`}
              onConfirm={() => remove(material.id)}
            />
          </li>
        ))}
      </ul>
      <label className="inline">
        {busy ? "Uploading and indexing..." : "Upload PDF, slides (.pptx) or Markdown, up to 25 MB"}
        <input
          type="file"
          accept=".pdf,.pptx,.md,.markdown,.txt"
          multiple
          disabled={busy}
          onChange={(e) => {
            void upload(e.target.files);
            e.target.value = "";
          }}
        />
      </label>
      <ErrorText error={error} />
    </div>
  );
}

const EMPTY_TEST: TestCaseInput = { name: "", kind: "io", stdin: "", expected_stdout: "", pytest_code: "" };

/** The fields of a test, for adding one and for editing one. */
function TestFields({ value, onChange }: { value: TestCaseInput; onChange: (value: TestCaseInput) => void }) {
  return (
    <>
      <div className="row wrap">
        <input
          placeholder="Test name"
          value={value.name}
          onChange={(e) => onChange({ ...value, name: e.target.value })}
          required
          maxLength={200}
        />
        <select value={value.kind} onChange={(e) => onChange({ ...value, kind: e.target.value as "io" | "pytest" })}>
          <option value="io">Input and expected output</option>
          <option value="pytest">pytest code</option>
        </select>
      </div>
      {value.kind === "io" ? (
        <div className="two-columns">
          <label>
            stdin (what is typed)
            <textarea rows={4} value={value.stdin} onChange={(e) => onChange({ ...value, stdin: e.target.value })} />
          </label>
          <label>
            Expected stdout
            <textarea
              rows={4}
              value={value.expected_stdout}
              onChange={(e) => onChange({ ...value, expected_stdout: e.target.value })}
            />
          </label>
        </div>
      ) : (
        <label>
          pytest code (runs next to the student's files in the sandbox; students can see the test and its code)
          <textarea
            rows={8}
            className="code"
            value={value.pytest_code}
            onChange={(e) => onChange({ ...value, pytest_code: e.target.value })}
            placeholder={"from main import add\n\ndef test_add():\n    assert add(2, 3) == 5"}
          />
        </label>
      )}
      <p className="muted small-text">Trailing spaces and blank lines at the end do not make an output test fail.</p>
    </>
  );
}

/** A test as the form edits it: missing fields become empty text. */
export function testInput(test: TestCase): TestCaseInput {
  return {
    name: test.name,
    kind: test.kind,
    stdin: test.stdin ?? "",
    expected_stdout: test.expected_stdout ?? "",
    pytest_code: test.pytest_code ?? "",
  };
}

function TestItem({ test, reload }: { test: TestCase; reload: () => void }) {
  const [editing, setEditing] = useState<TestCaseInput | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!editing) return;
    setError(null);
    setBusy(true);
    try {
      await api.updateTest(test.id, editing);
      setEditing(null);
      reload();
    } catch (problem) {
      setError(errorMessage(problem));
    } finally {
      setBusy(false);
    }
  }

  if (editing) {
    return (
      <form onSubmit={save} className="stack panel inner">
        <strong>Edit test</strong>
        <TestFields value={editing} onChange={setEditing} />
        <p className="muted small-text">Results of earlier runs and submissions keep what this test was then.</p>
        <div className="row">
          <button type="submit" disabled={busy || !editing.name.trim()}>
            {busy ? "Saving..." : "Save test"}
          </button>
          <button type="button" className="secondary" onClick={() => setEditing(null)} disabled={busy}>
            Cancel
          </button>
        </div>
        <ErrorText error={error} />
      </form>
    );
  }
  return (
    <details className="test-case">
      <summary>
        {test.name} <span className="muted">({test.kind === "io" ? "input and expected output" : "pytest"})</span>
      </summary>
      {test.kind === "io" ? (
        <div className="two-columns">
          <div>
            <div className="muted small-text">stdin</div>
            <pre>{test.stdin || "(none)"}</pre>
          </div>
          <div>
            <div className="muted small-text">expected stdout</div>
            <pre>{test.expected_stdout}</pre>
          </div>
        </div>
      ) : (
        <pre>{test.pytest_code}</pre>
      )}
      <div className="row">
        <button type="button" className="small secondary" onClick={() => setEditing(testInput(test))}>
          Edit
        </button>
        <ConfirmButton
          label="Delete"
          question={`Delete the test ${test.name}?`}
          onConfirm={async () => {
            await api.deleteTest(test.id);
            reload();
          }}
        />
      </div>
    </details>
  );
}

function Tests({ section, reload }: { section: Section; reload: () => void }) {
  const [draft, setDraft] = useState<TestCaseInput>(EMPTY_TEST);
  const [error, setError] = useState<string | null>(null);

  async function add(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      await api.createTest(section.id, draft);
      setDraft(EMPTY_TEST);
      reload();
    } catch (problem) {
      setError(errorMessage(problem));
    }
  }

  return (
    <div className="stack">
      <h3>Tests</h3>
      {section.tests.length === 0 && <p className="muted">No tests yet.</p>}
      {section.tests.map((test) => (
        <TestItem key={test.id} test={test} reload={reload} />
      ))}
      <form onSubmit={add} className="stack panel inner">
        <strong>Add a test</strong>
        <TestFields value={draft} onChange={setDraft} />
        <button type="submit">Add test</button>
      </form>
      <ErrorText error={error} />
    </div>
  );
}

/**
 * Moves a section one place up (-1) or down (+1) among all the lab's sections (archived ones
 * too), sending the whole new order, so the result does not depend on stale position numbers.
 */
async function moveSection(lab: LabDetail, section: Section, direction: -1 | 1): Promise<void> {
  const ids = lab.sections.map((item) => item.id);
  await api.orderSections(lab.id, movedOrder(ids, section.id, direction));
}

function SectionEditor({
  lab,
  section,
  isFirst,
  isLast,
  reload,
}: {
  lab: LabDetail;
  section: Section;
  isFirst: boolean;
  isLast: boolean;
  reload: () => void;
}) {
  const [value, setValue] = useState<SectionInput>({
    title: section.title,
    prompt: section.prompt,
    ai_level: section.ai_level,
    tutor_code_line_limit: section.tutor_code_line_limit,
  });
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const changed =
    value.title !== section.title ||
    value.prompt !== section.prompt ||
    value.ai_level !== section.ai_level ||
    value.tutor_code_line_limit !== section.tutor_code_line_limit;

  const [moving, setMoving] = useState(false);

  async function move(direction: -1 | 1) {
    setError(null);
    setMoving(true);
    try {
      await moveSection(lab, section, direction);
      reload();
    } catch (problem) {
      setError(errorMessage(problem));
    } finally {
      setMoving(false);
    }
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      await api.updateSection(section.id, value);
      setSaved(true);
      setTimeout(() => setSaved(false), 1500);
      reload();
    } catch (problem) {
      setError(errorMessage(problem));
    }
  }

  async function setArchived(archived: boolean) {
    await api.updateSection(section.id, { archived });
    reload();
  }

  return (
    <section className={`panel${section.archived ? " archived" : ""}`}>
      <div className="row wrap">
        <h2>
          {section.position}. {section.title}
        </h2>
        <LevelBadge level={section.ai_level} />
        {section.archived && <ArchivedTag />}
        <button
          type="button"
          className="small secondary"
          onClick={() => void move(-1)}
          disabled={isFirst || moving}
          aria-label={`Move ${section.title} up`}
        >
          Move up
        </button>
        <button
          type="button"
          className="small secondary"
          onClick={() => void move(1)}
          disabled={isLast || moving}
          aria-label={`Move ${section.title} down`}
        >
          Move down
        </button>
        {section.archived ? (
          <button
            type="button"
            className="small secondary"
            onClick={() => {
              setError(null);
              setArchived(false).catch((problem) => setError(errorMessage(problem)));
            }}
          >
            Restore
          </button>
        ) : (
          <ConfirmButton
            label="Archive"
            question={`Archive ${section.title}? Students will no longer see it; anyone working in it is moved to another section. All records are kept.`}
            danger={false}
            onConfirm={() => setArchived(true)}
          />
        )}
      </div>
      {section.archived && (
        <p className="muted small-text">Archived: students do not see this section. Its records are kept.</p>
      )}
      <form onSubmit={save} className="stack">
        <SectionFields value={value} onChange={setValue} />
        <div className="row">
          <button type="submit" disabled={!changed}>
            Save section
          </button>
          {saved && <span className="muted">Saved</span>}
        </div>
        <ErrorText error={error} />
      </form>
      <div className="two-columns">
        <Materials section={section} reload={reload} />
        <Tests section={section} reload={reload} />
      </div>
    </section>
  );
}

function LabDetails({ lab, reload }: { lab: LabDetail; reload: () => void }) {
  const [title, setTitle] = useState(lab.title);
  const [due, setDue] = useState(toDateInputValue(lab.due_at));
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const changed = title.trim() !== lab.title || due !== toDateInputValue(lab.due_at);

  async function save(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      await api.updateLab(lab.id, { title: title.trim(), due_at: fromDateInputValue(due) });
      setSaved(true);
      setTimeout(() => setSaved(false), 1500);
      reload();
    } catch (problem) {
      setError(errorMessage(problem));
    }
  }

  return (
    <section className="panel">
      <h2>Lab details</h2>
      <form onSubmit={save} className="stack">
        <div className="row wrap">
          <label className="inline">
            Title
            <input value={title} onChange={(e) => setTitle(e.target.value)} required maxLength={200} />
          </label>
          <label className="inline">
            Due (optional)
            <input type="datetime-local" value={due} onChange={(e) => setDue(e.target.value)} />
          </label>
          {due && (
            <button type="button" className="small secondary" onClick={() => setDue("")}>
              No due date
            </button>
          )}
        </div>
        <p className="muted small-text">
          {lab.due_at ? `Due now: ${formatDateTime(lab.due_at)}.` : "No due date now."} Submissions after the due
          date are marked late; students can still submit.
        </p>
        <div className="row">
          <button type="submit" disabled={!changed || !title.trim()}>
            Save lab details
          </button>
          {saved && <span className="muted">Saved</span>}
        </div>
        <ErrorText error={error} />
      </form>
    </section>
  );
}

const NEW_SECTION: SectionInput = { title: "", prompt: "", ai_level: 0, tutor_code_line_limit: 3 };

export function LabProfessor({ lab, reload }: { lab: LabDetail; reload: () => void }) {
  const [draft, setDraft] = useState<SectionInput>(NEW_SECTION);
  const [error, setError] = useState<string | null>(null);

  async function addSection(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      await api.createSection(lab.id, draft);
      setDraft(NEW_SECTION);
      reload();
    } catch (problem) {
      setError(errorMessage(problem));
    }
  }

  return (
    <div className="page">
      <p>
        <Link to={`/courses/${lab.course_id}`}>Back to course</Link>
      </p>
      <div className="row">
        <h1>{lab.title}</h1>
        <Link className="button-link" to={`/labs/${lab.id}/dashboard`}>
          Open dashboard
        </Link>
      </div>
      {lab.due_at && <p className="muted">Due {formatDateTime(lab.due_at)}</p>}
      <LabDetails key={`${lab.title}|${lab.due_at}`} lab={lab} reload={reload} />
      {lab.archived && (
        <p className="banner banner-error">
          <ArchivedTag /> This lab is archived: students do not see it and it takes no new work. Restore it on the
          course page.
        </p>
      )}
      {lab.sections.length === 0 && <p className="muted">This lab has no sections yet. Add one below.</p>}
      {lab.sections.length > 0 && <p className="muted small-text">{ARCHIVE_NOTE}</p>}
      {lab.sections.map((section, index) => (
        <SectionEditor
          key={`${section.id}`}
          lab={lab}
          section={section}
          isFirst={index === 0}
          isLast={index === lab.sections.length - 1}
          reload={reload}
        />
      ))}
      <section className="panel">
        <h2>Add a section</h2>
        <form onSubmit={addSection} className="stack">
          <SectionFields value={draft} onChange={setDraft} />
          <button type="submit">Add section</button>
          <ErrorText error={error} />
        </form>
      </section>
    </div>
  );
}
