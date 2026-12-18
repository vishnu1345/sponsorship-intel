"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { ApiError, apiFetch } from "@/lib/api";
import {
  KIND_INFO,
  STATUS_LABELS,
  formatDate,
  formatScore,
  referenceDateText,
  safeExternalUrl,
  signalLabel,
  type LeadDetail,
} from "@/lib/leads";
import { useSession } from "@/lib/use-session";

import ContactsSection from "./contacts";
import CrmSection from "./crm";
import FeedbackSection from "./feedback";
import PitchSection from "./pitch";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export default function LeadDetailView() {
  const router = useRouter();
  const params = useParams<{ leadId: string }>();
  const leadId = params?.leadId ?? "";
  const { state } = useSession("onboarded");
  const ready = state.status === "ready";
  const [lead, setLead] = useState<LeadDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);

  const onUnauthorized = useCallback(() => router.replace("/login"), [router]);

  const load = useCallback(() => {
    if (!UUID.test(leadId)) return Promise.resolve();
    return apiFetch<LeadDetail>(`/creators/me/leads/${leadId}`)
      .then((d) => {
        setLead(d);
        setError(null);
      })
      .catch((err) => {
        if (err instanceof ApiError && err.status === 401) onUnauthorized();
        else if (err instanceof ApiError && err.status === 404) setNotFound(true);
        else setError(err instanceof Error ? err.message : "Could not load this opportunity.");
      });
  }, [leadId, onUnauthorized]);

  useEffect(() => {
    if (ready) void load();
  }, [ready, load]);

  const back = <p><Link href="/dashboard" className="back-link">← Back to opportunities</Link></p>;
  if (state.status === "error") return <p role="alert" className="form-error">{state.message}</p>;
  if (notFound || !UUID.test(leadId)) return <>{back}<h1>Opportunity not found</h1><p>It may not exist or may not be yours.</p></>;
  if (error) return <>{back}<p role="alert" className="form-error">{error}</p></>;
  if (!lead) return <p aria-live="polite">Loading opportunity…</p>;

  const kind = KIND_INFO[lead.opportunity_kind];
  const website = safeExternalUrl(lead.brand.website);
  const logo = safeExternalUrl(lead.brand.logo_url);
  const date = referenceDateText(lead.freshness);

  return (
    <article className="lead-detail" data-testid="lead-detail">
      {back}
      <header className="detail-header">
        {/* eslint-disable-next-line @next/next/no-img-element -- external registry logo */}
        {logo ? <img className="brand-logo lg" src={logo} alt="" referrerPolicy="no-referrer" /> : null}
        <div>
          <p className="opp-brand">{lead.brand.name}</p>
          <h1>{lead.event.title}</h1>
          <p className="tags">
            <span className={`kind-badge kind-${lead.opportunity_kind}`}>{kind.label}</span>
            <span className="tag">{signalLabel(lead.event.signal_type)}</span>
            <span className="tag">{STATUS_LABELS[lead.status]}</span>
          </p>
        </div>
      </header>

      <div className="detail-grid">
        <div className="detail-main">
          <section aria-labelledby="opp-overview" className="panel">
            <h2 id="opp-overview">Opportunity overview</h2>
            <p className="hint">{kind.description}</p>
            {lead.event.description ? <p>{lead.event.description}</p> : <p className="hint">No description was recorded.</p>}
            <dl className="facts">
              <dt>Signal</dt><dd>{signalLabel(lead.event.signal_type)}</dd>
              <dt>Event date</dt>
              <dd data-testid="event-date">
                {lead.event.event_date
                  ? `${formatDate(lead.event.event_date)} (known${lead.event.event_date_source === "reviewer" ? ", entered by a reviewer from the evidence" : ", from the evidence"})`
                  : "Not known"}
              </dd>
              <dt>Dated by</dt><dd>{date.text}</dd>
              <dt>First published</dt><dd>{lead.event.first_published_at ? formatDate(lead.event.first_published_at) : "Unknown"}</dd>
              <dt>First observed</dt><dd>{formatDate(lead.event.first_seen_at)} <span className="hint">(when the platform first saw it)</span></dd>
              <dt>Deadline / expiry</dt><dd>{lead.event.expires_at ? formatDate(lead.event.expires_at) : "None stated"}</dd>
              <dt>Creator collaboration</dt>
              <dd className={lead.sponsorship_confirmed ? "confirmed" : undefined}>
                {lead.sponsorship_confirmed ? "Confirmed. " : "Not confirmed. "}{lead.sponsorship_note}
              </dd>
              {lead.event.min_audience_size !== null && (
                <><dt>Stated audience requirement</dt><dd>{lead.event.min_audience_size.toLocaleString("en-IN")} followers</dd></>
              )}
              {lead.event.has_unresolved_information && (
                <><dt>Caveat</dt><dd>The evidence contains unresolved or contradictory information.</dd></>
              )}
            </dl>
          </section>

          <WhyThisMatches lead={lead} />
          <EvidenceSection lead={lead} />
          <PitchSection leadId={lead.id} onUnauthorized={onUnauthorized} />
          <FeedbackSection leadId={lead.id} onUnauthorized={onUnauthorized} />
        </div>

        <aside className="detail-side">
          <CrmSection lead={lead} onUnauthorized={onUnauthorized} onChanged={load} />
          <section aria-labelledby="brand-overview" className="panel">
            <h2 id="brand-overview">Brand overview</h2>
            <p className="brand-name">{lead.brand.name}</p>
            {lead.brand.description ? <p>{lead.brand.description}</p> : <p className="hint">No brand description recorded.</p>}
            <dl className="facts">
              <dt>Website</dt>
              <dd>{website ? <a href={website} target="_blank" rel="noopener noreferrer">{website}</a> : "Not recorded"}</dd>
              <dt>Industries</dt><dd>{lead.brand.industries.map((t) => t.label).join(", ") || "Not recorded"}</dd>
              <dt>Business models</dt><dd>{lead.brand.business_models.map((t) => t.label).join(", ") || "Not recorded"}</dd>
              <dt>Niches</dt><dd>{lead.brand.niches.map((n) => n.name).join(", ") || "None curated"}</dd>
            </dl>
          </section>
          <ContactsSection brandId={lead.brand.id} brandName={lead.brand.name} onUnauthorized={onUnauthorized} />
        </aside>
      </div>
    </article>
  );
}

function humanize(key: string | undefined): string {
  if (!key) return "?";
  const s = key.replace(/_/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}

function num(v: unknown): string {
  return typeof v === "number" ? formatScore(v) : "—";
}

function WhyThisMatches({ lead }: { lead: LeadDetail }) {
  const b = lead.score_breakdown;
  const f = b.compatibility.features ?? {};
  const cat = f.category as { available?: boolean; value?: number; creator_category?: string; brand_industry?: string; mapping_weight?: number } | undefined;
  const sem = f.semantic as { value?: number | null } | undefined;
  const industry = lead.brand.industries.find((t) => t.key === cat?.brand_industry)?.label ?? cat?.brand_industry ?? "?";
  const category = humanize(cat?.creator_category);
  const adjustments = b.intent.adjustments.filter((a) => a.points !== 0);
  const nk = f.niche_keyword as { value?: number | null; exact_niches?: string[]; related_niches?: string[]; matched_keywords?: string[] } | undefined;
  return (
    <section aria-labelledby="why" className="panel" data-testid="why-matches">
      <h2 id="why">Why this matches</h2>
      <p className="hint">
        Experimental ranking indicator (scoring version {lead.scoring_version}). Scores are 0–100 and computed by the
        platform; they are not a probability of a sponsorship, a reply or revenue.
      </p>
      <div className="score-grid">
        <ScoreTile label="Final ranking score" value={lead.score} emphasis />
        <ScoreTile label="Intent" value={lead.scores.intent} />
        <ScoreTile label="Compatibility" value={lead.scores.compatibility} />
        <ScoreTile label="Freshness" value={lead.scores.freshness} />
      </div>
      <p className="hint formula">Formula: {b.formula}</p>
      <dl className="facts">
        <dt>Category relationship</dt>
        <dd>
          {cat?.available
            ? `${num(cat.value)} — your ${category} category relates to the brand's ${industry} industry`
            : "Not available"}
        </dd>
        <dt>Semantic relevance</dt>
        <dd>{sem && typeof sem.value === "number" ? num(sem.value) : "Not available (no compatible embedding)"}</dd>
        <dt>Niche / keyword match</dt>
        <dd>
          {nk && typeof nk.value === "number" ? num(nk.value) : "No match"}
          {nk?.exact_niches?.length ? ` · niches: ${nk.exact_niches.join(", ")}` : ""}
          {nk?.related_niches?.length ? ` · related niches: ${nk.related_niches.join(", ")}` : ""}
          {nk?.matched_keywords?.length ? ` · your keywords found: ${nk.matched_keywords.join(", ")}` : ""}
        </dd>
        {adjustments.length > 0 && (
          <>
            <dt>Intent adjustments</dt>
            <dd><ul className="plain">{adjustments.map((a) => (
              <li key={a.code}>{a.points > 0 ? "+" : ""}{a.points}: {a.detail}</li>))}</ul></dd>
          </>
        )}
      </dl>
      <h3>Reasons</h3>
      <ul className="reasons">
        {lead.reasons.map((r, i) => <li key={i} className={`reason-${r.kind}`}><span className="tag">{r.kind.replace("_", " ")}</span> {r.text}</li>)}
      </ul>
    </section>
  );
}

function ScoreTile({ label, value, emphasis }: { label: string; value: number; emphasis?: boolean }) {
  return (
    <div className={emphasis ? "score-tile main" : "score-tile"}>
      <span className="score-value">{formatScore(value)}</span>
      <span className="score-label">{label}</span>
    </div>
  );
}

function EvidenceSection({ lead }: { lead: LeadDetail }) {
  return (
    <section aria-labelledby="evidence" className="panel" data-testid="evidence">
      <h2 id="evidence">Evidence</h2>
      {lead.evidence.length === 0 ? (
        <p className="hint">No evidence items are stored for this event.</p>
      ) : (
        <ul className="evidence-list">
          {lead.evidence.map((e) => {
            const href = safeExternalUrl(e.url);
            return (
              <li key={e.url}>
                <p className="ev-title">
                  {href ? <a href={href} target="_blank" rel="noopener noreferrer">{e.title ?? href}</a> : (e.title ?? e.url)}
                </p>
                <p className="hint">
                  {e.source ?? "Unknown source"} · published {e.published_at ? formatDate(e.published_at) : "date unknown"}
                  {e.retrieved_at ? ` · retrieved ${formatDate(e.retrieved_at, true)}` : ""}
                </p>
                {e.verified_excerpt && <blockquote>“{e.verified_excerpt}”</blockquote>}
                {!e.verified_excerpt && e.summary && <p className="ev-summary">{e.summary}</p>}
                {e.supports_claim && <p className="hint">Supports: {e.supports_claim}</p>}
                {!e.verified_excerpt && !e.summary && <p className="hint">No summary was stored for this item.</p>}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
