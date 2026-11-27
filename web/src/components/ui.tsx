import { useEffect, useState, type ReactNode } from "react";
import { Link } from "react-router";

import { ApiError } from "../api";

import { EVIDENCE_NOTE, LEVEL_NAMES } from "../shared/summary";

export function ErrorText({ error }: { error: string | null | undefined }) {
  if (!error) return null;
  return (
    <p className="error" role="alert">
      {error}
    </p>
  );
}

export function LevelBadge({ level, large = false }: { level: number; large?: boolean }) {
  return (
    <span className={`level-badge level-${level}${large ? " large" : ""}`} title={`AI level ${level}`}>
      Level {level}: {LEVEL_NAMES[level] ?? "Unknown"}
    </span>
  );
}

export function errorMessage(problem: unknown): string {
  return problem instanceof Error ? problem.message : String(problem);
}

/** Loads data for a page; reload() fetches again. errorStatus is the HTTP status of a failed load (0: no connection). */
export function useLoad<T>(load: () => Promise<T>, dependencies: unknown[]) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [errorStatus, setErrorStatus] = useState<number | null>(null);
  const [version, setVersion] = useState(0);
  useEffect(() => {
    let cancelled = false;
    setError(null);
    setErrorStatus(null);
    load()
      .then((value) => !cancelled && setData(value))
      .catch((problem) => {
        if (cancelled) return;
        setError(errorMessage(problem));
        setErrorStatus(problem instanceof ApiError ? problem.status : null);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...dependencies, version]);
  return { data, error, errorStatus, reload: () => setVersion((value) => value + 1), setData };
}

/** The heading of a page that could not load, by HTTP status. */
export function pageErrorTitle(status: number | null): string {
  if (status === 404) return "Not found";
  if (status === 403) return "You do not have access to this page";
  if (status === 0) return "Cannot reach the server";
  return "This page could not be loaded";
}

/** The explanation under the heading; the server's own message is shown for other errors. */
export function pageErrorText(status: number | null, serverMessage: string): string {
  if (status === 404) return "It may have been removed, or the link is wrong.";
  if (status === 403) return "It belongs to a course you are not in, or it is only for professors.";
  if (status === 0) return "Check your connection and try again.";
  return serverMessage;
}

/** A whole page for a load that failed: a back link, a friendly message, and a retry. */
export function PageError({
  error,
  status,
  backTo = "/",
  backLabel = "My courses",
  retry,
}: {
  error: string;
  status: number | null;
  backTo?: string;
  backLabel?: string;
  retry?: () => void;
}) {
  return (
    <div className="page">
      <p>
        <Link to={backTo}>{backLabel}</Link>
      </p>
      <h1>{pageErrorTitle(status)}</h1>
      <p className="error" role="alert">
        {pageErrorText(status, error)}
      </p>
      {retry && status !== 403 && status !== 404 && (
        <button className="secondary" onClick={retry}>
          Try again
        </button>
      )}
    </div>
  );
}

export function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="small"
      onClick={() => {
        void navigator.clipboard?.writeText(text).then(() => {
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        });
      }}
    >
      {copied ? "Copied" : label}
    </button>
  );
}

/**
 * A button that asks again in the page (no browser dialog): the first click shows the question
 * with a confirm and a cancel button. onConfirm may be async; errors are shown under it.
 */
export function ConfirmButton({
  label,
  question,
  confirmLabel = label,
  onConfirm,
  danger = true,
  disabled = false,
}: {
  label: string;
  question: ReactNode;
  confirmLabel?: string;
  onConfirm: () => Promise<void> | void;
  danger?: boolean;
  disabled?: boolean;
}) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      await onConfirm();
      setAsking(false);
    } catch (problem) {
      setError(errorMessage(problem));
    } finally {
      setBusy(false);
    }
  }

  if (!asking) {
    return (
      <button type="button" className="small secondary" onClick={() => setAsking(true)} disabled={disabled}>
        {label}
      </button>
    );
  }
  return (
    <span className="confirm-box" role="group">
      <span className="small-text">{question}</span>
      <span className="row">
        <button type="button" className={`small${danger ? " danger" : ""}`} onClick={() => void confirm()} disabled={busy}>
          {busy ? "Working..." : confirmLabel}
        </button>
        <button type="button" className="small secondary" onClick={() => setAsking(false)} disabled={busy}>
          Cancel
        </button>
      </span>
      <ErrorText error={error} />
    </span>
  );
}

export function ArchivedTag() {
  return <span className="tag tag-archived">Archived</span>;
}

export const ARCHIVE_NOTE =
  "Archiving hides it from students and stops new work in it. Every record, submission and replay is kept, and you can restore it at any time.";

export function EvidenceNote() {
  return <p className="evidence-note">{EVIDENCE_NOTE}</p>;
}

export const RECEIPT_NOTE =
  "The receipt is the hash of the submission in the record. Keep it: it lets you prove later that your record was not changed.";

/** "Receipt: 3f2a9c...": the hash of a submit event (chain_head), with the full value to copy. */
export function Receipt({ chainHead }: { chainHead: string | null | undefined }) {
  if (!chainHead) return null;
  return (
    <span className="receipt">
      <code title={chainHead}>Receipt: {chainHead.slice(0, 16)}...</code> <CopyButton text={chainHead} label="Copy" />
    </span>
  );
}
