"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";

import { initials, pageWindow } from "@/lib/dashboard";
import { safeExternalUrl } from "@/lib/leads";

export function Skeleton({ lines = 3, label = "Loading" }: { lines?: number; label?: string }) {
  return (
    <div className="skeleton-block" role="status" aria-label={label} aria-busy="true">
      {Array.from({ length: lines }, (_, i) => <span key={i} className="skeleton" style={{ width: `${90 - ((i * 17) % 40)}%` }} />)}
    </div>
  );
}

export function EmptyState({ title, children, action }: { title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty-state">
      <p><strong>{title}</strong></p>
      {children ? <div className="hint">{children}</div> : null}
      {action}
    </div>
  );
}

export function ErrorState({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div role="alert" className="form-error error-state">
      <p>{message}</p>
      {onRetry ? <button type="button" className="secondary" onClick={onRetry}>Try again</button> : null}
    </div>
  );
}

export function BrandLogo({ name, url, large = false }: { name: string; url: string | null; large?: boolean }) {
  const safe = safeExternalUrl(url);
  if (!safe) return <span className={`logo-fallback${large ? " lg" : ""}`} aria-hidden="true">{initials(name).slice(0, 2)}</span>;
  // eslint-disable-next-line @next/next/no-img-element -- external registry logo; no image optimizer configured
  return <img className={`brand-logo${large ? " lg" : ""}`} src={safe} alt="" referrerPolicy="no-referrer" loading="lazy" />;
}

export function Pager({ page, pages, onPage, label }: { page: number; pages: number; onPage: (p: number) => void; label: string }) {
  if (pages <= 1) return null;
  return (
    <nav className="pager" aria-label={label}>
      <button type="button" className="secondary" disabled={page <= 1} onClick={() => onPage(page - 1)}>Previous</button>
      <span className="pager-pages">
        {pageWindow(page, pages).map((p, i) => p === "…" ? <span key={`e${i}`} aria-hidden="true">…</span> : (
          <button key={p} type="button" className={p === page ? "page-btn current" : "page-btn secondary"} aria-current={p === page ? "page" : undefined}
                  aria-label={`Page ${p}`} onClick={() => onPage(p)}>{p}</button>
        ))}
      </span>
      <button type="button" className="secondary" disabled={page >= pages} onClick={() => onPage(page + 1)}>Next</button>
    </nav>
  );
}

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="page-header">
      <div>
        <h1>{title}</h1>
        {subtitle ? <p className="hint">{subtitle}</p> : null}
      </div>
      {actions ? <div className="page-actions">{actions}</div> : null}
    </div>
  );
}

/** Animated 0-100 ring. Tier colours: high = saffron, medium = orchid, low = grey. */
export function ScoreRing({ score, tier, size = 64, label = "ranking score" }: { score: number; tier: string; size?: number; label?: string }) {
  const pct = Math.max(0, Math.min(100, Math.round(score)));
  return (
    <span className={`ring ring-${tier}`} style={{ ["--p" as string]: pct, width: size, height: size }} role="img" aria-label={`${label}: ${pct} out of 100, ${tier}`}>
      <span className="ring-value" style={{ fontSize: size * 0.3 }}>{pct}</span>
    </span>
  );
}

/** Counts up to `value` once on mount; shows the final value immediately when motion is reduced. */
export function CountUp({ value, ms = 800 }: { value: number; ms?: number }) {
  const [shown, setShown] = useState(0);
  const raf = useRef<number | null>(null);
  useEffect(() => {
    const instant = window.matchMedia("(prefers-reduced-motion: reduce)").matches || value === 0;
    const t0 = performance.now();
    const step = (t: number) => {
      const k = instant ? 1 : Math.min(1, (t - t0) / ms);
      setShown(Math.round(value * (1 - Math.pow(1 - k, 3))));
      if (k < 1) raf.current = requestAnimationFrame(step);
    };
    raf.current = requestAnimationFrame(step);
    return () => { if (raf.current) cancelAnimationFrame(raf.current); };
  }, [value, ms]);
  return <>{shown.toLocaleString("en-IN")}</>;
}

export function greeting(now = new Date()): string {
  const h = now.getHours();
  return h < 5 ? "Working late" : h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}
