"use client";

import { useState, type FormEvent, type ReactNode } from "react";

import { ApiError, apiFetch } from "@/lib/api";

export type FieldDef = { name: string; label: string; type?: "text" | "url" | "number" | "select" | "textarea"; options?: readonly string[]; hint?: string; required?: boolean };

/** Generic create/edit form for admin records. Validation is the server's (shared with the API); 422 messages are shown per field. */
export default function AdminForm({ title, fields, initial, submitLabel, onSubmit, onCancel, extra }: {
  title: string;
  fields: FieldDef[];
  initial: Record<string, string>;
  submitLabel: string;
  onSubmit: (values: Record<string, string>) => Promise<void>;
  onCancel: () => void;
  extra?: ReactNode;
}) {
  const [values, setValues] = useState(initial);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const local: Record<string, string> = {};
    for (const f of fields) if (f.required && !values[f.name]?.trim()) local[f.name] = `${f.label} is required.`;
    setErrors(local); setFormError(null);
    if (Object.keys(local).length) return;
    setBusy(true);
    try { await onSubmit(values); }
    catch (err) {
      if (err instanceof ApiError && err.status === 422) { setErrors(err.fieldErrors as Record<string, string>); setFormError("Please fix the highlighted fields."); }
      else setFormError(err instanceof Error ? err.message : "Could not save.");
    } finally { setBusy(false); }
  }

  return (
    <form className="panel auth-form admin-form" onSubmit={submit} noValidate aria-label={title} aria-busy={busy}>
      <h2>{title}</h2>
      {formError ? <p role="alert" className="form-error">{formError}</p> : null}
      {fields.map((f) => (
        <label key={f.name}>
          {f.label}{f.required ? " *" : ""}
          {f.type === "select" ? (
            <select name={f.name} value={values[f.name] ?? ""} onChange={(e) => setValues({ ...values, [f.name]: e.target.value })} disabled={busy}>
              {f.options?.map((o) => <option key={o} value={o}>{o}</option>)}
            </select>
          ) : f.type === "textarea" ? (
            <textarea name={f.name} rows={3} value={values[f.name] ?? ""} onChange={(e) => setValues({ ...values, [f.name]: e.target.value })} disabled={busy} aria-invalid={!!errors[f.name]} />
          ) : (
            <input name={f.name} type={f.type === "number" ? "text" : "text"} inputMode={f.type === "number" ? "numeric" : undefined} value={values[f.name] ?? ""}
                   onChange={(e) => setValues({ ...values, [f.name]: e.target.value })} disabled={busy} aria-invalid={!!errors[f.name]} />
          )}
          {f.hint ? <span className="hint">{f.hint}</span> : null}
          {errors[f.name] ? <span className="field-error">{errors[f.name]}</span> : null}
        </label>
      ))}
      {extra}
      <div className="opp-actions">
        <button type="submit" disabled={busy}>{busy ? "Saving…" : submitLabel}</button>
        <button type="button" className="secondary" onClick={onCancel} disabled={busy}>Cancel</button>
      </div>
    </form>
  );
}

export async function adminWrite<T>(method: "POST" | "PATCH", path: string, body: unknown): Promise<T> {
  return apiFetch<T>(path, { method, body: JSON.stringify(body) });
}
