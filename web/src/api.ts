/**
 * Every call to the ClassCoder API lives here. The contract is the code in api/app/routes/*.py.
 * Auth is a session cookie (cc_session) set by the API, so every request sends credentials.
 */
import type { ChainEvent } from "./shared/chain";
import type { Files } from "./shared/replay";
import type { Summary } from "./shared/summary";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    /** The parsed "detail" of the error response, if it had one. */
    readonly detail: unknown = undefined,
    /** From a Retry-After header (429, 503), in milliseconds. */
    readonly retryAfterMs: number | null = null,
  ) {
    super(message);
  }
}

export const TOO_MANY_REQUESTS = "Too many requests, try again in a moment.";

/** Retry-After as milliseconds: either a number of seconds or an HTTP date. */
export function parseRetryAfter(value: string | null, now = Date.now()): number | null {
  if (!value) return null;
  const trimmed = value.trim();
  if (/^\d+$/.test(trimmed)) return Number(trimmed) * 1000;
  const date = Date.parse(trimmed);
  return Number.isNaN(date) ? null : Math.max(0, date - now);
}

/** Reads an error response into an ApiError (FastAPI puts the reason in "detail"). */
async function errorFromResponse(response: Response, fallback: string): Promise<ApiError> {
  let message = fallback;
  let detail: unknown = undefined;
  try {
    const data = (await response.json()) as { detail?: unknown };
    if (data && data.detail !== undefined) {
      detail = data.detail;
      message = detailText(data.detail);
    }
  } catch {
    // not JSON
  }
  // Keep the server's own reason (for example "Too many failed logins") when it gave one.
  if (response.status === 429 && detail === undefined) message = TOO_MANY_REQUESTS;
  return new ApiError(response.status, message, detail, parseRetryAfter(response.headers.get("Retry-After")));
}

function detailText(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    const reason = (detail as { reason?: unknown; message?: unknown }).message ?? (detail as { reason?: unknown }).reason;
    if (typeof reason === "string") return reason;
  }
  if (Array.isArray(detail)) {
    // FastAPI validation errors: [{loc, msg, ...}]
    return detail
      .map((item) => {
        const entry = item as { loc?: unknown[]; msg?: string };
        const field = Array.isArray(entry.loc) ? entry.loc[entry.loc.length - 1] : "";
        return field ? `${String(field)}: ${entry.msg ?? ""}` : (entry.msg ?? "");
      })
      .join("; ");
  }
  return "Something went wrong.";
}

let onUnauthorized: (() => void) | null = null;

/** The app registers a handler so an expired session sends the user to the login page. */
export function setUnauthorizedHandler(handler: (() => void) | null): void {
  onUnauthorized = handler;
}

async function request<T>(method: string, path: string, body?: unknown, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = {};
  let payload: BodyInit | undefined;
  if (body instanceof FormData) {
    payload = body;
  } else if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }
  let response: Response;
  try {
    response = await fetch(path, { method, headers, body: payload, credentials: "same-origin", ...init });
  } catch {
    throw new ApiError(0, "Cannot reach the server. Check your connection.");
  }
  if (!response.ok) {
    const error = await errorFromResponse(response, `${response.status} ${response.statusText}`);
    if (response.status === 401 && onUnauthorized && !isWrongPassword(path, error)) onUnauthorized();
    throw error;
  }
  return (await response.json()) as T;
}

/** The API's 401 for a request without a valid session (app/auth.py current_user). */
export const SESSION_ENDED = "Please log in.";

/**
 * A 401 from login or change-password usually means a wrong password, not an ended session, so it
 * must not send the user to the login page. Change-password can also get the ended-session 401.
 */
export function isWrongPassword(path: string, error: ApiError): boolean {
  if (error.status !== 401) return false;
  if (path.startsWith("/api/auth/login")) return true;
  return path.startsWith("/api/auth/change-password") && error.message !== SESSION_ENDED;
}

const get = <T>(path: string) => request<T>("GET", path);
const post = <T>(path: string, body?: unknown, init?: RequestInit) => request<T>("POST", path, body ?? {}, init);
const put = <T>(path: string, body: unknown) => request<T>("PUT", path, body);
const patch = <T>(path: string, body: unknown) => request<T>("PATCH", path, body);
const del = <T>(path: string) => request<T>("DELETE", path);

// ---------- Types (mirror the *_json helpers in api/app/routes) ----------

export type Role = "student" | "professor" | "admin";
export type CourseRole = "student" | "professor";

export interface User {
  id: number;
  email: string;
  name: string;
  role: Role;
  notice_accepted: boolean;
  /** How long the record is kept, for the first-login notice ("... is kept until <this>"). Missing from an older API. */
  retention_notice?: string;
}

export interface InviteInfo {
  email: string;
  course: { name: string; term: string };
  /** The course role the invite gives. Missing from an older API (then it is a student invite). */
  role?: CourseRole;
  has_account: boolean;
}

export interface PasswordResetInfo {
  email: string;
  expires_at: string;
}

/** A new one-time reset link for a student; path is relative to the site (/reset-password/...). */
export interface CreatedPasswordReset {
  email: string;
  token: string;
  path: string;
  expires_at: string;
}

export interface CourseListItem {
  id: number;
  name: string;
  term: string;
  role: CourseRole;
}

export interface Lab {
  id: number;
  course_id: number;
  title: string;
  due_at: string | null;
  /** Archived labs are hidden from students; professors still see them. */
  archived?: boolean;
}

export interface CourseDetail {
  id: number;
  name: string;
  term: string;
  role: CourseRole;
  labs: Lab[];
}

export interface CreatedInvite {
  id?: number;
  email: string;
  /** Always set on a new invite. */
  token: string;
  role?: CourseRole;
}

export interface InviteListItem {
  id: number;
  email: string;
  role?: CourseRole;
  /** Only while the invite is still open (not accepted, not revoked). */
  token: string | null;
  accepted: boolean;
  revoked?: boolean;
}

export interface Student {
  id: number;
  name: string;
  email: string;
}

/** A professor of a course (same shape as a student). */
export type CourseProfessor = Student;

export interface Material {
  id: number;
  filename: string;
  kind: string;
  /** Professors only: number of indexed chunks. */
  chunks?: number;
}

/** POST materials: the stored material, and a warning when the tutor cannot use it (for example no text). */
export interface UploadedMaterial extends Material {
  warning?: string | null;
}

export interface TestCase {
  id: number;
  name: string;
  kind: "io" | "pytest";
  /** io tests: stdin and expected_stdout; pytest tests: pytest_code. Students see both kinds. */
  stdin?: string;
  expected_stdout?: string;
  pytest_code?: string;
}

export interface Section {
  id: number;
  lab_id: number;
  position: number;
  title: string;
  prompt: string;
  ai_level: number;
  level_name: string;
  tutor_code_line_limit: number;
  /** Only professors get archived sections; students never do. */
  archived?: boolean;
  materials: Material[];
  tests: TestCase[];
}

export interface LabDetail extends Lab {
  role: CourseRole;
  sections: Section[];
}

export interface SectionInput {
  title: string;
  prompt: string;
  ai_level: number;
  tutor_code_line_limit: number;
}

export interface TestCaseInput {
  name: string;
  kind: "io" | "pytest";
  stdin: string;
  expected_stdout: string;
  pytest_code: string;
}

export interface MaterialText {
  filename: string;
  kind: string;
  pages: { page: number; text: string }[];
}

export interface TestResult {
  test_id: number;
  section_id?: number;
  name: string;
  kind?: "io" | "pytest";
  /** null: the test could not be run at all (the runner was unavailable). Not a failure. */
  passed: boolean | null;
  timed_out?: boolean;
  exit_code?: number | null;
  stdout?: string;
  stderr?: string;
  error?: string;
}

export interface Submission {
  id: number;
  submitted_at: string;
  last_event_seq: number;
  replay_matches: boolean;
  /** Submitted after the lab's due date. Missing from an older API. */
  late?: boolean;
  test_results: TestResult[];
  snapshot: Files;
  /** Hash of the submit event: a receipt the student can keep. Missing on older submissions. */
  chain_head?: string;
}

export interface Workspace {
  id: number;
  lab_id: number;
  files: Files;
  last_client_seq: number;
  last_seq: number;
  /** Newest first. */
  submissions: Submission[];
  /**
   * New on every GET. Events and file saves must carry it; once another tab or device opens the
   * lab, the old session gets 409 stale_writer. Missing only from an older API.
   */
  writer_session?: string | null;
}

export interface Citation {
  source: string;
  material_id: number;
  filename: string;
  page: number;
  /** "page 3", "slide 2", "section 4"; older citations only have page. */
  location?: string | null;
  chunk_id: number;
}

export interface TutorMessage {
  id: number;
  section_id: number;
  question: string;
  answer: string;
  citations: Citation[];
  /** "unavailable": the model could not be reached; the question is still recorded. */
  status: "answered" | "declined" | "unavailable";
  code_lines_removed: number;
  created_at: string;
}

export interface ClientEvent {
  client_seq: number;
  type: string;
  payload: Record<string, unknown>;
  client_ts: number;
  section_id: number | null;
}

/**
 * The detail of a 409 from POST /api/workspaces/{id}/events or PUT .../files. The client adds
 * "file_event_refused" itself (a 400/422 for an event that changes files).
 */
export interface EventConflict {
  reason: "event_does_not_apply" | "client_seq_gap" | "conflicting_resend" | "stale_writer" | string;
  last_client_seq: number | null;
  client_seq?: number;
}

export interface EventBatchResult {
  last_client_seq: number;
  stored: number;
  /** Sections of this lab that are archived now (newer API; missing from older ones). */
  archived_section_ids?: number[];
}

export interface RecordSection {
  id: number;
  title: string;
  position: number;
  ai_level: number;
  level_name: string;
  /** Missing from an older API. */
  tutor_code_line_limit?: number;
  archived?: boolean;
}

/**
 * One entry of a record's rules_history: from this seq on (until the next entry) these rules
 * held. The server builds it from the workspace_created payload and the section_rules events.
 */
export interface RulesEntry {
  seq: number;
  server_ts: string;
  reason: string | null;
  lab_archived: boolean | null;
  sections: RecordSection[];
}

export interface WorkspaceRecord {
  workspace: { id: number; lab_id: number; files: Files };
  student: { id: number; name: string; email: string };
  lab: { id: number; title: string };
  course: { id: number; name: string; term: string };
  /** Every section of the lab as it is now, archived ones too. */
  sections: RecordSection[];
  /** Oldest first. Missing from an older API; empty for a log from before rules were recorded. */
  rules_history?: RulesEntry[];
  events: ChainEvent[];
  chain: { ok: boolean; first_bad_seq: number | null };
  summary: Summary;
  submissions: Submission[];
  tutor_messages: TutorMessage[];
}

export interface ProfessorTestRun {
  workspace_id: number;
  submission_id: number | null;
  section_id: number | null;
  entry: string | null;
  results: TestResult[];
  run_ids: number[];
}

export interface PublicKeyInfo {
  algorithm: string;
  public_key: string;
  key_id: string;
}

export interface DashboardStudent {
  user_id: number;
  name: string;
  email: string;
  workspace_id: number | null;
  started: boolean;
  submitted_at: string | null;
  replay_matches: boolean | null;
  active_seconds: number;
  runs: number;
  pastes: number;
  paste_chars: number;
  ai_questions: number;
  /** null when not submitted or the lab has no due date. */
  late?: boolean | null;
  tests_passed: number | null;
  /** Tests with a real result; tests_passed is out of these. */
  tests_run?: number | null;
  tests_total: number | null;
  /** True when some tests could not run (the runner was unavailable at submit). */
  tests_incomplete?: boolean | null;
}

export interface DashboardSection {
  section_id: number;
  title: string;
  ai_level: number;
  students_started: number;
  median_active_seconds: number;
  median_runs: number;
  total_runs: number;
  tutor_questions: number;
  topics: { label: string; count: number; examples: string[] }[];
}

export interface Dashboard {
  lab: { id: number; title: string; due_at?: string | null };
  sections: { id: number; title: string; ai_level: number }[];
  students: DashboardStudent[];
  class_view: DashboardSection[];
}

/** GET /api/health (app/main.py). demo_mode is missing from an older API (then it is off). */
export interface Health {
  status: string;
  database: boolean;
  runner: boolean;
  demo_mode?: boolean;
}

/** One account on the login page's demo panel (app/routes/demo.py, demo mode only). */
export interface DemoAccount {
  user_id: number;
  key: string;
  label: string;
  name: string;
  email: string;
  role: Role;
  /** Students only: "has work" once they opened the lab, "fresh" before. */
  status: "has work" | "fresh" | null;
}

// ---------- Calls ----------

export const api = {
  // auth.py
  login: (email: string, password: string) => post<User>("/api/auth/login", { email, password }),
  logout: () => post<{ ok: boolean }>("/api/auth/logout"),
  me: () => get<User>("/api/auth/me"),
  health: () => get<Health>("/api/health"),
  // demo.py: these routes exist only when the server runs in demo mode.
  demoAccounts: () => get<DemoAccount[]>("/api/demo/accounts"),
  /** Logs in as a demo account without a password (demo mode only). */
  demoLogin: (userId: number) => post<User>("/api/demo/login", { user_id: userId }),
  acceptNotice: () => post<User>("/api/auth/accept-notice"),
  inviteInfo: (token: string) => get<InviteInfo>(`/api/invites/${encodeURIComponent(token)}`),
  acceptInvite: (token: string, name: string, password: string) =>
    post<User>(`/api/invites/${encodeURIComponent(token)}/accept`, { name, password }),
  /** Ends every other login of this user; this one stays. 401: the current password is wrong. */
  changePassword: (currentPassword: string, newPassword: string) =>
    post<User>("/api/auth/change-password", { current_password: currentPassword, new_password: newPassword }),
  passwordResetInfo: (token: string) => get<PasswordResetInfo>(`/api/password-resets/${encodeURIComponent(token)}`),
  /** Sets the new password, ends every login of the user, and logs this browser in. */
  resetPassword: (token: string, password: string) =>
    post<User>(`/api/password-resets/${encodeURIComponent(token)}`, { password }),

  // courses.py
  courses: () => get<CourseListItem[]>("/api/courses"),
  createCourse: (name: string, term: string) => post<CourseListItem>("/api/courses", { name, term }),
  course: (courseId: number) => get<CourseDetail>(`/api/courses/${courseId}`),
  updateCourse: (courseId: number, changes: { name?: string; term?: string }) =>
    patch<CourseListItem>(`/api/courses/${courseId}`, changes),
  createInvites: (courseId: number, emails: string[], role: CourseRole = "student") =>
    post<CreatedInvite[]>(`/api/courses/${courseId}/invites`, { emails, role }),
  invites: (courseId: number) => get<InviteListItem[]>(`/api/courses/${courseId}/invites`),
  /** The link stops working; the invite stays in the list, marked revoked. */
  revokeInvite: (courseId: number, inviteId: number) =>
    del<InviteListItem>(`/api/courses/${courseId}/invites/${inviteId}`),
  students: (courseId: number) => get<Student[]>(`/api/courses/${courseId}/students`),
  professors: (courseId: number) => get<CourseProfessor[]>(`/api/courses/${courseId}/professors`),
  /** The student's workspaces, events and submissions are kept. */
  removeStudent: (courseId: number, studentId: number) =>
    del<{ ok: boolean }>(`/api/courses/${courseId}/students/${studentId}`),
  createPasswordReset: (courseId: number, studentId: number) =>
    post<CreatedPasswordReset>(`/api/courses/${courseId}/students/${studentId}/password-reset`),
  createLab: (courseId: number, title: string, dueAt: string | null) =>
    post<Lab>(`/api/courses/${courseId}/labs`, { title, due_at: dueAt }),

  // labs.py
  lab: (labId: number) => get<LabDetail>(`/api/labs/${labId}`),
  /** archived true hides the lab from students and stops new work; false brings it back. */
  updateLab: (labId: number, changes: { title?: string; due_at?: string | null; archived?: boolean }) =>
    patch<Lab>(`/api/labs/${labId}`, changes),
  createSection: (labId: number, section: SectionInput) => post<Section>(`/api/labs/${labId}/sections`, section),
  updateSection: (sectionId: number, changes: Partial<SectionInput> & { position?: number; archived?: boolean }) =>
    patch<Section>(`/api/sections/${sectionId}`, changes),
  /** sectionIds: every section of the lab, archived ones too, each once, in the new order. */
  orderSections: (labId: number, sectionIds: number[]) =>
    put<Section[]>(`/api/labs/${labId}/sections/order`, { section_ids: sectionIds }),
  uploadMaterial: (sectionId: number, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<UploadedMaterial>("POST", `/api/sections/${sectionId}/materials`, form);
  },
  materialText: (materialId: number) => get<MaterialText>(`/api/materials/${materialId}/text`),
  materialFileUrl: (materialId: number) => `/api/materials/${materialId}/file`,
  deleteMaterial: (materialId: number) => del<{ ok: boolean }>(`/api/materials/${materialId}`),
  createTest: (sectionId: number, test: TestCaseInput) => post<TestCase>(`/api/sections/${sectionId}/tests`, test),
  /** Changes only the fields given. Results stored with earlier runs and submissions stay. */
  updateTest: (testId: number, changes: Partial<TestCaseInput>) => patch<TestCase>(`/api/tests/${testId}`, changes),
  deleteTest: (testId: number) => del<{ ok: boolean }>(`/api/tests/${testId}`),

  // workspaces.py
  openWorkspace: (labId: number) => get<Workspace>(`/api/labs/${labId}/workspace`),
  saveFiles: (workspaceId: number, writerSession: string | null, files: Files) =>
    put<{ ok: boolean; updated_at: string }>(`/api/workspaces/${workspaceId}/files`, writerBody(writerSession, { files })),
  /** Best effort while the page closes (keepalive bodies are limited to 64 KB). */
  saveFilesOnUnload: (workspaceId: number, writerSession: string | null, files: Files): boolean => {
    const body = JSON.stringify(writerBody(writerSession, { files }));
    if (body.length >= 60000) return false;
    void fetch(`/api/workspaces/${workspaceId}/files`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body,
      keepalive: true,
      credentials: "same-origin",
    }).catch(() => undefined);
    return true;
  },
  runTests: (workspaceId: number, sectionId: number, entry: string) =>
    post<{ results: TestResult[] }>(`/api/workspaces/${workspaceId}/tests/run`, { section_id: sectionId, entry }),
  /** Professors: run the tests on the current files (submissionId null) or a submission; sectionId null runs all. */
  professorTests: (workspaceId: number, sectionId: number | null, submissionId: number | null, entry: string) =>
    post<ProfessorTestRun>(`/api/workspaces/${workspaceId}/professor-tests`, {
      section_id: sectionId,
      submission_id: submissionId,
      entry,
    }),
  submit: (workspaceId: number, entry: string) => post<Submission>(`/api/workspaces/${workspaceId}/submit`, { entry }),
  tutorHistory: (workspaceId: number) => get<TutorMessage[]>(`/api/workspaces/${workspaceId}/tutor`),
  askTutor: (workspaceId: number, sectionId: number, question: string) =>
    post<TutorMessage>(`/api/workspaces/${workspaceId}/tutor`, { section_id: sectionId, question }),
  runSocketUrl: (workspaceId: number) => {
    const scheme = window.location.protocol === "https:" ? "wss" : "ws";
    return `${scheme}://${window.location.host}/api/workspaces/${workspaceId}/run`;
  },

  // records.py
  record: (workspaceId: number) => get<WorkspaceRecord>(`/api/workspaces/${workspaceId}/record`),
  exportBundle: (workspaceId: number) => downloadFile(`/api/workspaces/${workspaceId}/export`, `classcoder-workspace${workspaceId}.json`),
  publicKey: () => get<PublicKeyInfo>("/api/export/public-key"),

  // dashboard.py
  dashboard: (labId: number) => get<Dashboard>(`/api/labs/${labId}/dashboard`),
};

/**
 * GETs a file and returns it with the name from Content-Disposition. Errors become ApiError, so a
 * failed download can be shown instead of the browser saving an error page.
 */
async function downloadFile(path: string, fallbackName: string): Promise<{ blob: Blob; filename: string }> {
  let response: Response;
  try {
    response = await fetch(path, { credentials: "same-origin" });
  } catch {
    throw new ApiError(0, "Cannot reach the server. Check your connection.");
  }
  if (!response.ok) {
    if (response.status === 401 && onUnauthorized) onUnauthorized();
    throw await errorFromResponse(response, `${response.status} ${response.statusText}`);
  }
  const disposition = response.headers.get("Content-Disposition") ?? "";
  const match = /filename="([^"]+)"/.exec(disposition);
  return { blob: await response.blob(), filename: match ? match[1] : fallbackName };
}

/** The recorded message of a 503 tutor_unavailable from POST .../tutor, or null for any other error. */
export function unavailableTutorMessage(problem: unknown): TutorMessage | null {
  if (!(problem instanceof ApiError) || problem.status !== 503) return null;
  const detail = problem.detail as { reason?: unknown; tutor_message?: unknown } | undefined;
  if (!detail || typeof detail !== "object" || detail.reason !== "tutor_unavailable") return null;
  const message = detail.tutor_message;
  if (!message || typeof message !== "object") return null;
  return message as TutorMessage;
}

/** Adds writer_session to a request body when there is one. */
function writerBody<T extends object>(writerSession: string | null, body: T): T & { writer_session?: string } {
  return writerSession === null ? body : { writer_session: writerSession, ...body };
}

/** True for the 409 the server sends once another tab or device has opened the lab. */
export function isStaleWriter(problem: unknown): boolean {
  return (
    problem instanceof ApiError &&
    problem.status === 409 &&
    typeof problem.detail === "object" &&
    problem.detail !== null &&
    (problem.detail as { reason?: unknown }).reason === "stale_writer"
  );
}

/**
 * POST a batch of recorded events. Kept separate from `api` so the recorder can be tested with a
 * mocked fetch and can use keepalive when the page is closing.
 */
export async function postEvents(
  workspaceId: number,
  writerSession: string | null,
  events: ClientEvent[],
  options: { keepalive?: boolean; fetchImpl?: typeof fetch } = {},
): Promise<EventBatchResult> {
  const fetchImpl = options.fetchImpl ?? fetch;
  let response: Response;
  try {
    response = await fetchImpl(`/api/workspaces/${workspaceId}/events`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(writerBody(writerSession, { events })),
      credentials: "same-origin",
      keepalive: options.keepalive,
    });
  } catch {
    throw new ApiError(0, "Cannot reach the server.");
  }
  if (!response.ok) throw await errorFromResponse(response, `${response.status}`);
  return (await response.json()) as EventBatchResult;
}

/** The machine-readable reason of an error response ({"detail": {"reason", "message"}}), or null. */
export function errorReason(problem: unknown): string | null {
  if (!(problem instanceof ApiError)) return null;
  const detail = problem.detail;
  if (!detail || typeof detail !== "object" || Array.isArray(detail)) return null;
  const reason = (detail as { reason?: unknown }).reason;
  return typeof reason === "string" ? reason : null;
}

/** Reasons the server gives when a request names a section a student may no longer use. */
export const SECTION_GONE_REASONS = new Set(["section_archived", "section_not_in_lab"]);

/** Why the workspace takes no more work at all: the lab was archived, or the student was removed. */
export type WorkClosedReason = "lab_archived" | "not_enrolled";

/** The reason when a refusal means the workspace is closed for good (403 lab_archived / not_enrolled). */
export function workClosedReason(problem: unknown): WorkClosedReason | null {
  const reason = errorReason(problem);
  return reason === "lab_archived" || reason === "not_enrolled" ? reason : null;
}

/** True when a run, test run, tutor question or event was refused because of its section. */
export function isSectionGone(problem: unknown): boolean {
  const reason = errorReason(problem);
  return reason !== null && SECTION_GONE_REASONS.has(reason);
}
