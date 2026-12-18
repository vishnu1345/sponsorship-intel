"use client";

import { useCallback, useEffect, useState } from "react";

import { ApiError, apiFetch } from "@/lib/api";
import {
  clipboardText, isDirty, missingSummary, needsReplaceConfirmation,
  type Draft, type DraftResponse,
} from "@/lib/pitches";

type Props = { leadId: string; onUnauthorized: () => void };

// A draft is text for the creator to review and send THEMSELVES. Nothing here sends anything or changes the CRM stage.
export default function PitchSection({ leadId, onUnauthorized }: Props) {
  const [draft, setDraft] = useState<Draft | null>(null);
  const [aiEnabled, setAiEnabled] = useState(true);
  const [loaded, setLoaded] = useState(false);
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [busy, setBusy] = useState<"generate" | "save" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [conflict, setConflict] = useState<Draft | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const adopt = useCallback((d: Draft | null) => {
    setDraft(d);
    setSubject(d?.subject ?? "");
    setBody(d?.body ?? "");
  }, []);

  const fail = useCallback((err: unknown, fallback: string) => {
    if (err instanceof ApiError && err.status === 401) return onUnauthorized();
    setError(err instanceof Error ? err.message : fallback);
  }, [onUnauthorized]);

  useEffect(() => {
    let cancelled = false;
    apiFetch<DraftResponse>(`/creators/me/leads/${leadId}/draft`)
      .then((r) => { if (!cancelled) { adopt(r.draft); setAiEnabled(r.ai_drafting); setLoaded(true); } })
      .catch((err) => { if (!cancelled) { fail(err, "Could not load the draft."); setLoaded(true); } });
    return () => { cancelled = true; };
  }, [leadId, adopt, fail]);

  const dirty = !!draft && isDirty(draft, subject, body);

  async function generate(method: "auto" | "template" = "auto") {
    if (needsReplaceConfirmation(draft, dirty) &&
        !window.confirm("This will replace the draft you edited (including unsaved changes) with a new one. Continue?")) return;
    setBusy("generate"); setError(null); setNote(null); setConflict(null);
    try {
      const r = await apiFetch<{ draft: Draft }>(`/creators/me/leads/${leadId}/draft/generate`, {
        method: "POST",
        body: JSON.stringify({ method, confirm_replace: needsReplaceConfirmation(draft, dirty) }),
      });
      adopt(r.draft);
    } catch (err) {
      if (err instanceof ApiError && err.status === 502 && err.detail?.draft) {
        adopt(err.detail.draft as Draft); // existing draft is kept
        setError(err.message);
      } else if (err instanceof ApiError && err.detail?.code === "generation_in_progress") {
        setError("A draft is already being generated. Reload in a moment.");
      } else fail(err, "Could not generate a draft.");
    } finally {
      setBusy(null);
    }
  }

  async function save() {
    if (!draft) return;
    setBusy("save"); setError(null); setNote(null);
    try {
      const r = await apiFetch<{ draft: Draft }>(`/pitches/${draft.id}`, {
        method: "PATCH", body: JSON.stringify({ subject, body, revision: draft.revision }),
      });
      adopt(r.draft); setConflict(null); setNote("Saved.");
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && err.detail?.code === "revision_conflict") {
        setConflict((err.detail.draft as Draft) ?? null);
        setError(err.message);
      } else fail(err, "Could not save the draft.");
    } finally {
      setBusy(null);
    }
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(clipboardText(subject, body));
      setNote("Copied to the clipboard.");
    } catch {
      setError("Copy failed: select the text and copy it manually.");
    }
  }

  const g = draft?.grounding ?? null;
  const missing = g ? missingSummary(g.missing) : null;

  return (
    <section aria-labelledby="pitch-draft" className="panel">
      <h2 id="pitch-draft">Pitch draft</h2>
      <p className="hint">
        A starting point for an email you send yourself. Review every factual claim before you use it. Generating a draft sends nothing and does not change your CRM stage.
      </p>

      {!loaded ? <p role="status">Loading…</p> : null}
      {error ? <p role="alert" className="form-error">{error}</p> : null}
      {busy === "generate" ? <p role="status">Generating a draft with the local model… this can take a minute.</p> : null}

      {loaded && !draft ? (
        <button type="button" onClick={() => generate()} disabled={busy !== null}>Generate pitch</button>
      ) : null}
      {loaded && !draft && !aiEnabled ? <p className="hint">Local AI drafting is off: you will get a template draft.</p> : null}

      {draft && draft.has_draft ? (
        <div>
          <p>
            <span className="badge">{draft.method_label ?? "Draft"}</span>{" "}
            <span className="hint">revision {draft.revision}{draft.creator_edited ? " · edited by you" : ""}</span>
          </p>
          {draft.generation_method === "template" ? (
            <p className="hint">
              No AI model wrote this draft{draft.fallback_message ? `: ${draft.fallback_message}` : "."} It fills a fixed template with facts from your profile and this opportunity.
            </p>
          ) : null}
          {conflict ? (
            <p role="alert" className="form-error">
              Your changes were not saved. <button type="button" className="secondary small" onClick={() => { adopt(conflict); setConflict(null); setError(null); }}>Load the latest version</button>
            </p>
          ) : null}

          <div className="pitch-form">
          <label>Subject
            <input value={subject} maxLength={200} onChange={(e) => setSubject(e.target.value)} disabled={busy !== null} />
          </label>
          <label>Body
            <textarea rows={12} value={body} maxLength={4000} onChange={(e) => setBody(e.target.value)} disabled={busy !== null} />
          </label>
          </div>
          <div className="pitch-actions">
            <button type="button" onClick={save} disabled={busy !== null || !dirty || !subject.trim() || !body.trim()}>
              {busy === "save" ? "Saving…" : "Save changes"}
            </button>
            <button type="button" className="secondary" onClick={copy} disabled={!subject || !body}>Copy</button>
            <button type="button" className="secondary" onClick={() => generate()} disabled={busy !== null}>Regenerate</button>
            <button type="button" className="secondary" onClick={() => generate("template")} disabled={busy !== null}>Use template</button>
          </div>
          {dirty ? <p className="hint">You have unsaved changes.</p> : null}
          {note ? <p role="status" className="hint">{note}</p> : null}

          {g ? (
            <details>
              <summary>What this draft is based on</summary>
              <p className="hint">
                {g.sponsorship_confirmed ? "A reviewer confirmed a creator sponsorship for this event." : "A creator sponsorship has not been confirmed for this event: the draft does not claim the brand is seeking creators."}
                {g.contact_department ? ` Addressed to: ${g.contact_department.label}.` : ""}
              </p>
              {g.evidence.length ? (
                <ul>
                  {g.evidence.map((e) => (
                    <li key={e.url}>
                      <a href={e.url} target="_blank" rel="noopener noreferrer">{e.title ?? e.url}</a>
                      {e.source ? ` (${e.source}${e.published_at ? `, ${e.published_at}` : ""})` : ""}
                    </li>
                  ))}
                </ul>
              ) : <p className="hint">No supporting article evidence was available.</p>}
              {missing ? <p className="hint">{missing}</p> : null}
            </details>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
