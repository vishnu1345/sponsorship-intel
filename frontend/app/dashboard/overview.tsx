"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { BrandLogo, CountUp, EmptyState, ErrorState, ScoreRing, Skeleton, greeting } from "@/components/ui";
import { ApiError, apiFetch, type Profile } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import { useFetch } from "@/lib/use-fetch";
import { METRIC_ORDER, type DashboardData } from "@/lib/dashboard";
import { formatDate, signalLabel } from "@/lib/leads";
import { whenText } from "@/lib/notifications";

export default function Overview() {
  const { onUnauthorized } = useApp();
  const profile = useFetch<Profile>("/users/profile").data;
  const [data, setData] = useState<DashboardData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);

  const load = useCallback(() => { setError(null); setTick((t) => t + 1); }, []);
  useEffect(() => {
    let cancelled = false;
    apiFetch<DashboardData>("/creators/me/dashboard")
      .then((d) => !cancelled && setData(d))
      .catch((err) => {
        if (cancelled) return;
        if (err instanceof ApiError && err.status === 401) onUnauthorized();
        else setError(err instanceof Error ? err.message : "Could not load your dashboard.");
      });
    return () => { cancelled = true; };
  }, [tick, onUnauthorized]);

  if (error) return <><h1>Overview</h1><ErrorState message={error} onRetry={load} /></>;
  if (!data) return <><h1>Overview</h1><Skeleton lines={6} label="Loading your dashboard" /></>;

  const m = data.metrics;
  const spot = data.top_opportunities[0] ?? null;
  const stages = Object.entries(data.crm.by_stage).filter(([, n]) => n > 0);
  return (
    <>
      <section className="hero" aria-labelledby="hero-h">
        <div className="hero-copy">
          <h1 id="hero-h">{greeting()}{profile ? `, ${profile.display_name.split(" ")[0]}` : ""}.</h1>
          <p className="hero-sub">
            {m.new_this_week > 0
              ? `${m.new_this_week} new ${m.new_this_week === 1 ? "brand opportunity" : "brand opportunities"} matched you this week${m.high_scoring ? `, ${m.high_scoring} scoring ${data.high_score_threshold}+` : ""}.`
              : "Nothing new yet. We check brand news every day, so check back soon."}
          </p>
          <p className="hint">Your own numbers, computed from your opportunities and the notes you record. Nothing here is estimated.</p>
        </div>
        {spot ? (
          <Link href={`/dashboard/opportunities/${spot.id}`} className="spotlight glow" aria-label={`Best match: ${spot.event.title}`}>
            <ScoreRing score={spot.score} tier={spot.tier} size={84} />
            <span className="spot-body">
              <span className="spot-kicker">Your best match right now</span>
              <span className="spot-title">{spot.event.title}</span>
              <span className="spot-meta"><BrandLogo name={spot.brand.name} url={spot.brand.logo_url} /> {spot.brand.name} · {signalLabel(spot.event.signal_type)}</span>
            </span>
            <span className="spot-go" aria-hidden="true">Open</span>
          </Link>
        ) : null}
      </section>

      <section aria-label="Key numbers" className="metric-grid">
        {METRIC_ORDER.map(({ key, label }, i) => (
          <div key={key} className={`metric glow metric-${i}`} data-testid={`metric-${key}`}>
            <p className="metric-value"><CountUp value={m[key]} /></p>
            <p className="metric-label">{label}</p>
            <p className="metric-def">{data.definitions[key]}</p>
          </div>
        ))}
      </section>
      {m.unread > 0 ? (
        <p className="unread-line">
          <span className="dot" aria-hidden="true" /> <strong>{m.unread}</strong> unread {m.unread === 1 ? "opportunity" : "opportunities"}.{" "}
          <Link href="/dashboard/opportunities?unread=1">Show unread</Link>
        </p>
      ) : null}

      <div className="overview-grid">
        <section className="panel" aria-labelledby="top-h">
          <h2 id="top-h">Top opportunities</h2>
          {data.top_opportunities.length === 0 ? (
            <EmptyState title="No opportunities yet">Recommendations appear after reviewed brand events match your profile.</EmptyState>
          ) : (
            <ul className="compact-list">
              {data.top_opportunities.map((l) => (
                <li key={l.id}>
                  <ScoreRing score={l.score} tier={l.tier} size={44} />
                  <div className="compact-main">
                    <Link href={`/dashboard/opportunities/${l.id}`} className="compact-title">
                      {!l.read ? <span className="dot" aria-label="Unread" /> : null} {l.event.title}
                    </Link>
                    <p className="hint">{l.brand.name} · {signalLabel(l.event.signal_type)} · CRM: {l.crm.stage_label}</p>
                  </div>
                </li>
              ))}
            </ul>
          )}
          <p><Link href="/dashboard/opportunities">All opportunities →</Link></p>
        </section>

        <section className="panel" aria-labelledby="notes-h">
          <h2 id="notes-h">Recent notifications {data.unread_notifications ? <span className="badge">{data.unread_notifications} unread</span> : null}</h2>
          {data.recent_notifications.length === 0 ? (
            <EmptyState title="No notifications yet">Digests you opt in to appear here.</EmptyState>
          ) : (
            <ul className="compact-list">
              {data.recent_notifications.map((n) => (
                <li key={n.id}>
                  <div className="compact-main">
                    <Link href={`/dashboard/digests/${n.digest_id}`} className="compact-title">
                      {!n.read_at ? <span className="dot" aria-label="Unread" /> : null} {n.title}
                    </Link>
                    <p className="hint">{whenText(n.created_at)}</p>
                  </div>
                </li>
              ))}
            </ul>
          )}
          <p><Link href="/dashboard/notifications">Notification settings →</Link></p>
        </section>

        <section className="panel wide" aria-labelledby="crm-h">
          <h2 id="crm-h">Your pipeline</h2>
          {stages.length === 0 ? (
            <EmptyState title="No brand relationships yet">
              Set a stage on an opportunity to start tracking a brand. <Link href="/dashboard/opportunities">Browse opportunities</Link>
            </EmptyState>
          ) : (
            <p className="chips">
              {stages.map(([s, n]) => (
                <Link key={s} className="chip" href={`/dashboard/relationships?stage=${s}`}>{data.crm.stage_labels[s] ?? s}: <strong>{n}</strong></Link>
              ))}
            </p>
          )}
          {data.crm.follow_ups.length > 0 ? (
            <>
              <h3>Worth a follow-up</h3>
              <p className="hint">You reported contacting these brands {data.crm.follow_up_days}+ days ago and have not recorded an outcome.</p>
              <ul className="compact-list">
                {data.crm.follow_ups.map((f) => (
                  <li key={`${f.brand}-${f.last_contacted_at}`}>
                    <div className="compact-main">
                      <span className="compact-title">{f.brand}</span>
                      <p className="hint">{f.stage_label} · contacted {formatDate(f.last_contacted_at)} ({f.days_since} days ago)</p>
                    </div>
                    {f.lead_id ? <Link className="button-link" href={`/dashboard/opportunities/${f.lead_id}`}>Open</Link> : null}
                  </li>
                ))}
              </ul>
            </>
          ) : null}
        </section>
      </div>
    </>
  );
}
