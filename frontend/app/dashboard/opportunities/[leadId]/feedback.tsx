"use client";

import { useCallback, useEffect, useState } from "react";

import { ApiError, apiFetch } from "@/lib/api";
import { formatDate } from "@/lib/leads";
import { reasonsAllowed, sameDetails, toggleReason, type Current, type FeedbackView } from "@/lib/feedback";

type Props = { leadId: string; onUnauthorized: () => void };

// Feedback is optional and private. Relevance (was the RECOMMENDATION good?) and outcome (what happened with the
// OPPORTUNITY?) are separate. Saving never changes the CRM stage, the score or notifications.
export default function FeedbackSection({ leadId, onUnauthorized }: Props) {
  const [view, setView] = useState<FeedbackView | null>(null);
  const [error, setError] = useState<string | null>(null);

  const fail = useCallback((err: unknown, fallback: string) => {
    if (err instanceof ApiError && err.status === 401) return onUnauthorized();
    setError(err instanceof Error ? err.message : fallback);
  }, [onUnauthorized]);

  useEffect(() => {
    let cancelled = false;
    apiFetch<FeedbackView>(`/creators/me/leads/${leadId}/feedback`)
      .then((v) => !cancelled && setView(v))
      .catch((err) => !cancelled && fail(err, "Could not load feedback."));
    return () => { cancelled = true; };
  }, [leadId, fail]);

  if (!view) return <section className="panel" aria-labelledby="fb-h"><h2 id="fb-h">Your feedback</h2>{error ? <p role="alert" className="form-error">{error}</p> : <p role="status">Loading…</p>}</section>;

  return (
    <section aria-labelledby="fb-h" className="panel">
      <h2 id="fb-h">Your feedback</h2>
      <p className="hint">{view.privacy_note}</p>
      {view.prompt ? <p className="hint fb-prompt" role="note">{view.prompt.text}</p> : null}
      {error ? <p role="alert" className="form-error">{error}</p> : null}
      <Editor key={`rel-${view.relevance?.created_at ?? "none"}`} kind="relevance" leadId={leadId} view={view}
              current={view.relevance} onSaved={(v) => { setView(v); setError(null); }} onError={(e) => fail(e, "Could not save feedback.")} />
      <Editor key={`out-${view.outcome?.created_at ?? "none"}`} kind="outcome" leadId={leadId} view={view}
              suggested={view.prompt?.suggested_outcome ?? null}
              current={view.outcome} onSaved={(v) => { setView(v); setError(null); }} onError={(e) => fail(e, "Could not save the outcome.")} />
      {view.history.length ? (
        <details>
          <summary>Feedback history ({view.history.length})</summary>
          <ul className="fb-history">
            {view.history.map((h) => (
              <li key={h.id}>
                <strong>{h.kind === "relevance" ? "Relevance" : "Outcome"}:</strong> {h.label}
                {h.reasons.length ? ` (${h.reasons.map((r) => view.options.reasons.find((o) => o.value === r)?.label ?? r).join(", ")})` : ""}
                {" · "}{h.created_at ? formatDate(h.created_at) : ""}
                {h.recommendation_at_the_time?.score != null ? <span className="hint"> · score then {h.recommendation_at_the_time.score.toFixed(1)}, {h.recommendation_at_the_time.scoring_version}</span> : null}
                {h.note ? <div className="hint">Private note: {h.note}</div> : null}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </section>
  );
}

type EditorProps = {
  kind: "relevance" | "outcome"; leadId: string; view: FeedbackView; current: Current | null; suggested?: string | null;
  onSaved: (v: FeedbackView) => void; onError: (e: unknown) => void;
};

function Editor({ kind, leadId, view, current, suggested, onSaved, onError }: EditorProps) {
  const [value, setValue] = useState(current?.value ?? "");
  const [reasons, setReasons] = useState<string[]>(current?.reasons ?? []);
  const [note, setNote] = useState(current?.note ?? "");
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const opts = kind === "relevance" ? view.options.relevance : view.options.outcomes;
  const showReasons = reasonsAllowed(kind, value, view);
  const dirty = !sameDetails({ value, reasons: showReasons ? reasons : [], note }, current);
  const id = `fb-${kind}`;

  async function save() {
    setBusy(true); setSaved(false);
    try {
      const v = await apiFetch<FeedbackView>(`/creators/me/leads/${leadId}/feedback/${kind}`, {
        method: "PUT",
        body: JSON.stringify({ value: value || null, reasons: showReasons ? reasons : [], note: note.trim() || null }),
      });
      setSaved(true); onSaved(v);
    } catch (err) { onError(err); } finally { setBusy(false); }
  }

  return (
    <div className="pitch-form">
      <label htmlFor={`${id}-v`}>{kind === "relevance" ? "Was this recommendation relevant?" : "What happened with this opportunity?"}</label>
      <select id={`${id}-v`} value={value} onChange={(e) => { setValue(e.target.value); setSaved(false); }} disabled={busy}>
        <option value="">{kind === "relevance" ? "No answer" : "Not recorded"}</option>
        {opts.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
      {kind === "outcome" && value ? <p className="hint">{view.options.outcomes.find((o) => o.value === value)?.hint ?? ""}</p> : null}
      {kind === "outcome" && !current && suggested && !value ? (
        <p><button type="button" className="secondary small" onClick={() => setValue(suggested)}>
          Suggested: {view.options.outcomes.find((o) => o.value === suggested)?.label}
        </button></p>
      ) : null}
      {showReasons ? (
        <fieldset>
          <legend className="hint">Why? (optional, up to {view.options.max_reasons})</legend>
          {view.options.reasons.map((r) => (
            <label key={r.value} className="check">
              <input type="checkbox" checked={reasons.includes(r.value)} disabled={busy}
                     onChange={() => setReasons((cur) => toggleReason(cur, r.value, view.options.max_reasons))} />
              {r.label}
            </label>
          ))}
        </fieldset>
      ) : null}
      {value ? (
        <>
          <label htmlFor={`${id}-n`}>Private note (optional)</label>
          <textarea id={`${id}-n`} rows={2} value={note} maxLength={view.options.note_max} disabled={busy}
                    onChange={(e) => setNote(e.target.value)} />
        </>
      ) : null}
      <div className="pitch-actions">
        <button type="button" onClick={save} disabled={busy || !dirty}>{busy ? "Saving…" : current && !value ? "Clear" : "Save"}</button>
        {saved ? <span role="status" className="hint">Saved.</span> : null}
        {current ? <span className="hint">{current.source_label}</span> : null}
      </div>
    </div>
  );
}
