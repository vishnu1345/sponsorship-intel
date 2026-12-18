"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";

import { ApiError, apiFetch } from "@/lib/api";
import {
  CRM_STAGES,
  formatDate,
  stageLabel,
  type CrmNote,
  type CrmStage,
  type HistoryEntry,
  type LeadDetail,
  type StageUpdate,
} from "@/lib/leads";

const NOTE_MAX = 5000;

type Props = { lead: LeadDetail; onUnauthorized: () => void; onChanged: () => Promise<void> | void };

export default function CrmSection({ lead, onUnauthorized, onChanged }: Props) {
  const base = `/creators/me/leads/${lead.id}`;
  const [stage, setStage] = useState<CrmStage>(lead.crm.stage);
  const [reason, setReason] = useState("");
  const [history, setHistory] = useState<HistoryEntry[] | null>(null);
  const [notes, setNotes] = useState<CrmNote[] | null>(null);
  const [draft, setDraft] = useState("");
  const [editing, setEditing] = useState<{ id: string; content: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  const fail = useCallback(
    (err: unknown) => {
      if (err instanceof ApiError && err.status === 401) onUnauthorized();
      else setError(err instanceof Error ? err.message : "Something went wrong.");
    },
    [onUnauthorized],
  );

  const loadSide = useCallback(() => {
    Promise.all([
      apiFetch<{ items: HistoryEntry[] }>(`${base}/status-history`),
      apiFetch<{ items: CrmNote[] }>(`${base}/notes`),
    ])
      .then(([h, n]) => {
        setHistory(h.items);
        setNotes(n.items);
      })
      .catch(fail);
  }, [base, fail]);

  useEffect(() => {
    loadSide();
  }, [loadSide]);


  async function saveStage(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setSuccess(null);
    try {
      const r = await apiFetch<StageUpdate>(`${base}/status`, {
        method: "PATCH",
        body: JSON.stringify({ stage, reason: reason.trim() || null }),
      });
      setSuccess(r.changed ? `Stage set to ${r.crm.stage_label}.` : "Stage unchanged.");
      setReason("");
      setStage(r.crm.stage);
      await onChanged();
      loadSide();
    } catch (err) {
      fail(err);
    } finally {
      setBusy(false);
    }
  }

  async function addNote(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!draft.trim()) return;
    setBusy(true);
    setError(null);
    setSuccess(null);
    try {
      const n = await apiFetch<CrmNote>(`${base}/notes`, { method: "POST", body: JSON.stringify({ content: draft }) });
      setNotes((prev) => [n, ...(prev ?? [])]);
      setDraft("");
      setSuccess("Note saved.");
    } catch (err) {
      fail(err);
    } finally {
      setBusy(false);
    }
  }

  async function saveEdit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!editing || !editing.content.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const n = await apiFetch<CrmNote>(`${base}/notes/${editing.id}`, {
        method: "PATCH", body: JSON.stringify({ content: editing.content }),
      });
      setNotes((prev) => (prev ?? []).map((x) => (x.id === n.id ? n : x)));
      setEditing(null);
      setSuccess("Note updated.");
    } catch (err) {
      fail(err);
    } finally {
      setBusy(false);
    }
  }

  async function removeNote(id: string) {
    if (!window.confirm("Delete this note? This cannot be undone.")) return;
    setError(null);
    try {
      await apiFetch(`${base}/notes/${id}`, { method: "DELETE" });
      setNotes((prev) => (prev ?? []).filter((x) => x.id !== id));
      setSuccess("Note deleted.");
    } catch (err) {
      fail(err);
    }
  }

  const others = lead.crm.related_leads ?? [];
  const current = CRM_STAGES.find((s) => s.value === lead.crm.stage);

  return (
    <section aria-labelledby="crm-heading" className="panel crm" data-testid="crm">
      <h2 id="crm-heading">Your pipeline</h2>
      <p>
        Current stage: <strong data-testid="crm-stage">{lead.crm.stage_label}</strong>
        {current && <span className="hint"> — {current.description}</span>}
      </p>
      <p className="hint">
        The stage belongs to your relationship with {lead.brand.name}, so it is shared by
        {others.length ? ` all ${others.length + 1} of your opportunities with this brand` : " every opportunity with this brand"}.
        You update it yourself; the platform sends no messages.
      </p>

      <form className="stage-form" onSubmit={saveStage}>
        <label>
          Stage
          <select value={stage} onChange={(e) => setStage(e.target.value as CrmStage)} disabled={busy}>
            {CRM_STAGES.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
          </select>
        </label>
        <label>
          Reason (optional)
          <input value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} disabled={busy} />
        </label>
        <button type="submit" disabled={busy || stage === lead.crm.stage}>{busy ? "Saving…" : "Update stage"}</button>
      </form>

      <dl className="facts">
        <dt>First contacted</dt><dd>{lead.crm.first_contacted_at ? `${formatDate(lead.crm.first_contacted_at, true)} (reported by you)` : "—"}</dd>
        <dt>Last contacted</dt><dd>{lead.crm.last_contacted_at ? `${formatDate(lead.crm.last_contacted_at, true)} (reported by you)` : "—"}</dd>
      </dl>

      <div aria-live="polite">
        {error && <p role="alert" className="form-error">{error}</p>}
        {success && <p className="form-success">{success}</p>}
      </div>

      <h3>Recent history</h3>
      {history === null ? <p className="hint">Loading…</p> : history.length === 0 ? (
        <p className="hint">No stage changes yet.</p>
      ) : (
        <ol className="history" data-testid="crm-history">
          {history.slice(0, 10).map((h) => (
            <li key={h.id}>
              {h.previous_stage ? stageLabel(h.previous_stage) : "—"} → <strong>{h.new_stage_label}</strong>
              <span className="hint"> · {formatDate(h.created_at, true)}</span>
              {h.reason && <span className="hint"> · {h.reason}</span>}
            </li>
          ))}
        </ol>
      )}

      <h3>Private research notes</h3>
      <p className="hint">Only you can see these. They are never shared with brands or used for search or AI.</p>
      <form className="crm-note-form" onSubmit={addNote}>
        <label htmlFor="crm-note-new" className="visually-hidden">New research note</label>
        <textarea id="crm-note-new" value={draft} maxLength={NOTE_MAX} rows={3} disabled={busy}
          onChange={(e) => setDraft(e.target.value)} placeholder="Add a note about this brand" />
        <div className="row">
          <span className="hint">{draft.length}/{NOTE_MAX}</span>
          <button type="submit" disabled={busy || !draft.trim()}>Add note</button>
        </div>
      </form>
      {notes === null ? <p className="hint">Loading…</p> : notes.length === 0 ? (
        <p className="hint">No notes yet.</p>
      ) : (
        <ul className="crm-notes" data-testid="crm-notes">
          {notes.map((n) => (
            <li key={n.id}>
              {editing?.id === n.id ? (
                <form onSubmit={saveEdit} className="crm-note-form">
                  <label htmlFor={`edit-${n.id}`} className="visually-hidden">Edit note</label>
                  <textarea id={`edit-${n.id}`} value={editing.content} maxLength={NOTE_MAX} rows={3}
                    onChange={(e) => setEditing({ id: n.id, content: e.target.value })} />
                  <div className="row">
                    <button type="submit" disabled={busy || !editing.content.trim()}>Save</button>
                    <button type="button" className="secondary" onClick={() => setEditing(null)}>Cancel</button>
                  </div>
                </form>
              ) : (
                <>
                  <p className="note-content">{n.content}</p>
                  <div className="row">
                    <span className="hint">
                      {formatDate(n.created_at, true)}{n.updated_at !== n.created_at ? " · edited" : ""}
                    </span>
                    <span>
                      <button type="button" className="secondary small" onClick={() => setEditing({ id: n.id, content: n.content })}>Edit</button>{" "}
                      <button type="button" className="secondary small" onClick={() => removeNote(n.id)}>Delete</button>
                    </span>
                  </div>
                </>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
