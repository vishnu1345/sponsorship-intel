"use client";

import { useEffect, useState } from "react";

import { ApiError, apiFetch } from "@/lib/api";
import { contactHref, formatDate, safeExternalUrl, type BrandContact, type ContactList } from "@/lib/leads";

type Props = { brandId: string; brandName: string; onUnauthorized: () => void };

// Copying or opening a contact never changes the CRM stage: the creator records outreach themselves.
export default function ContactsSection({ brandId, brandName, onUnauthorized }: Props) {
  const [data, setData] = useState<ContactList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    apiFetch<ContactList>(`/brands/${brandId}/contacts?limit=10`)
      .then((d) => !cancelled && setData(d))
      .catch((err) => {
        if (cancelled) return;
        if (err instanceof ApiError && err.status === 401) onUnauthorized();
        else setError(err instanceof Error ? err.message : "Could not load contacts.");
      });
    return () => {
      cancelled = true;
    };
  }, [brandId, onUnauthorized]);

  async function copy(c: BrandContact) {
    try {
      await navigator.clipboard.writeText(c.contact_value);
      setCopied(c.id);
    } catch {
      setCopied(null);
      setError("Copy failed: select the address and copy it manually.");
    }
  }

  return (
    <section aria-labelledby="contacts-heading" className="panel" data-testid="contacts">
      <h2 id="contacts-heading">Public business contacts</h2>
      {error && <p role="alert" className="form-error">{error}</p>}
      {data === null && !error ? <p className="hint">Loading contacts…</p> : null}
      {data && data.items.length === 0 && (
        <p className="empty-state" data-testid="contacts-empty">
          No public business contact has been recorded for {brandName} yet. Contacts are added only when they are
          published by the brand at a source we can cite.
        </p>
      )}
      {data && data.items.length > 0 && (
        <>
          <p className="hint">{data.note}</p>
          <ul className="contact-list">
            {data.items.map((c) => {
              const href = contactHref(c);
              const source = safeExternalUrl(c.source_url);
              return (
                <li key={c.id} className="contact" data-testid="contact">
                  <p className="contact-head">
                    <span className="tag">{c.contact_type_label}</span>
                    <span className={`suit suit-${c.suitability.tier}`}>{c.suitability.label}</span>
                  </p>
                  <p className="contact-value">
                    {c.contact_type === "email" ? <code>{c.contact_value}</code> : (href ? (
                      <a href={href} target="_blank" rel="noopener noreferrer">{c.contact_value}</a>
                    ) : c.contact_value)}
                  </p>
                  <p className="hint">Purpose: {c.department_label}</p>
                  {(c.contact_name || c.job_title) && (
                    <p className="hint">{[c.contact_name, c.job_title].filter(Boolean).join(", ")} (as published at the source)</p>
                  )}
                  {c.description && <p className="hint">{c.description}</p>}
                  <p className="hint">{c.suitability.explanation}</p>
                  <p className={c.verification_status === "source_verified" ? "verify ok" : "verify warn"}>
                    {c.verification_label}
                    {c.last_verified_at ? ` · last verified ${formatDate(c.last_verified_at)}` : ""}
                  </p>
                  <div className="row">
                    {c.contact_type === "email" ? (
                      <button type="button" className="secondary small" onClick={() => copy(c)}
                        aria-label={`Copy email address ${c.contact_value}`}>
                        {copied === c.id ? "Copied" : "Copy email"}
                      </button>
                    ) : href ? (
                      <a className="button-link small" href={href} target="_blank" rel="noopener noreferrer">
                        Open {c.contact_type === "instagram" || c.contact_type === "linkedin" ? "profile" : "page"}
                      </a>
                    ) : null}
                    {source && (
                      <a className="hint" href={source} target="_blank" rel="noopener noreferrer">Source</a>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
          <p className="hint">Copying or opening a contact does not change your pipeline stage. Mark the brand as contacted yourself once you reach out.</p>
        </>
      )}
    </section>
  );
}
