import { useState } from "react";

import { api } from "../api";
import { ErrorText, EvidenceNote, errorMessage } from "../components/ui";
import { parsePublicKey, verifyBundle, type Bundle, type VerifyResult } from "../shared/verify";

/** Checks a signed replay bundle entirely in this browser. No login needed. */
export function VerifyPage() {
  const [bundle, setBundle] = useState<Bundle | null>(null);
  const [bundleName, setBundleName] = useState("");
  const [keyText, setKeyText] = useState("");
  const [keySource, setKeySource] = useState("");
  const [result, setResult] = useState<VerifyResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function readBundle(file: File | undefined) {
    setResult(null);
    setError(null);
    if (!file) return;
    try {
      const parsed = JSON.parse(await file.text()) as Bundle;
      if (!parsed || typeof parsed !== "object" || !Array.isArray(parsed.events)) {
        throw new Error("This file is not a ClassCoder replay bundle.");
      }
      setBundle(parsed);
      setBundleName(file.name);
    } catch (problem) {
      setBundle(null);
      setError(`Could not read the bundle: ${errorMessage(problem)}`);
    }
  }

  async function fetchKey() {
    setError(null);
    try {
      const info = await api.publicKey();
      setKeyText(info.public_key);
      setKeySource(`This server's key (key id ${info.key_id})`);
    } catch (problem) {
      setError(`Could not fetch the public key: ${errorMessage(problem)}`);
    }
  }

  async function verify() {
    if (!bundle) return;
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const key = parsePublicKey(keyText);
      setResult(await verifyBundle(bundle, key));
    } catch (problem) {
      setError(errorMessage(problem));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="page">
      <h1>Verify a replay bundle</h1>
      <p>
        A ClassCoder export is signed by the server. This page checks, in your browser and without sending the bundle
        anywhere, that nothing in it was changed after it was exported.
      </p>
      <EvidenceNote />
      <section className="panel stack">
        <label>
          1. Bundle file (.json)
          <input type="file" accept=".json,application/json" onChange={(e) => void readBundle(e.target.files?.[0])} />
        </label>
        {bundle && (
          <p className="small-text muted">
            {bundleName}: {bundle.events.length} events
            {typeof bundle.exported_at === "string" && `, exported ${bundle.exported_at}`}
            {typeof bundle.key_id === "string" && `, signed with key id ${bundle.key_id}`}
          </p>
        )}
        <div className="stack">
          <span>2. The server's public key (Ed25519)</span>
          <div className="row">
            <button type="button" className="secondary" onClick={() => void fetchKey()}>
              Use this server's key
            </button>
            <span className="muted small-text">or paste the key you were given:</span>
          </div>
          <textarea
            rows={2}
            className="code"
            value={keyText}
            onChange={(e) => {
              setKeyText(e.target.value);
              setKeySource("");
            }}
            placeholder="Base64 public key"
          />
          {keySource && <span className="small-text muted">{keySource}</span>}
        </div>
        <button onClick={() => void verify()} disabled={!bundle || !keyText.trim() || busy}>
          {busy ? "Checking..." : "3. Verify"}
        </button>
        <ErrorText error={error} />
      </section>
      {result && (
        <section className="panel">
          <h2 className={result.valid ? "ok" : "error"}>
            {result.valid ? "All checks passed: the bundle was not changed." : "Verification failed: do not trust this bundle."}
          </h2>
          <table>
            <tbody>
              {result.checks.map((check) => (
                <tr key={check.id}>
                  <td className={check.ok ? "ok" : check.notRecorded ? "muted" : "error"}>
                    {check.ok ? "Pass" : check.notRecorded ? "Not recorded" : "Fail"}
                  </td>
                  <td>
                    <strong>{check.label}</strong>
                  </td>
                  <td>{check.detail}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}
