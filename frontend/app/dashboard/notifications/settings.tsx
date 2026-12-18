"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState, type FormEvent } from "react";

import { ApiError, apiFetch } from "@/lib/api";
import { WEEKDAYS, hourLabel, scheduleSummary, timezoneOptions, whenText, type Frequency, type Preferences } from "@/lib/notifications";
import { useSession } from "@/lib/use-session";

export default function NotificationSettings() {
  const router = useRouter();
  const { state } = useSession("onboarded");
  const ready = state.status === "ready";
  const [prefs, setPrefs] = useState<Preferences | null>(null);
  const [draft, setDraft] = useState<Preferences | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const zones = useMemo(() => timezoneOptions(), []);

  useEffect(() => {
    if (!ready) return;
    let cancelled = false;
    apiFetch<Preferences>("/notifications/preferences")
      .then((p) => { if (!cancelled) { setPrefs(p); setDraft(p); } })
      .catch((err) => {
        if (cancelled) return;
        if (err instanceof ApiError && err.status === 401) router.replace("/login");
        else setError(err instanceof Error ? err.message : "Could not load your settings.");
      });
    return () => { cancelled = true; };
  }, [ready, router]);

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!draft) return;
    setBusy(true); setError(null); setSaved(false);
    try {
      const p = await apiFetch<Preferences>("/notifications/preferences", {
        method: "PATCH",
        body: JSON.stringify({
          digest_frequency: draft.digest_frequency, email_opt_in: draft.email_opt_in, in_app_enabled: draft.in_app_enabled,
          timezone: draft.timezone, delivery_hour: draft.delivery_hour, delivery_weekday: draft.delivery_weekday,
        }),
      });
      setPrefs(p); setDraft(p); setSaved(true);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) router.replace("/login");
      else setError(err instanceof Error ? err.message : "Could not save your settings.");
    } finally {
      setBusy(false);
    }
  }

  if (state.status === "error") return <p role="alert" className="form-error">{state.message}</p>;
  if (!draft || !prefs) return error ? <p role="alert" className="form-error">{error}</p> : <p>Loading settings…</p>;
  const set = <K extends keyof Preferences>(k: K, v: Preferences[K]) => setDraft({ ...draft, [k]: v });
  const off = draft.digest_frequency === "disabled";
  return (
    <>
      <p><Link href="/dashboard">← Dashboard</Link> · <Link href="/dashboard/digests">Digest history</Link></p>
      <form className="auth-form settings-form" onSubmit={save}>
        <label>Digest frequency
          <select value={draft.digest_frequency} onChange={(e) => set("digest_frequency", e.target.value as Frequency)} name="digest_frequency">
            <option value="weekly">Weekly</option>
            <option value="daily">Daily</option>
            <option value="disabled">Disabled</option>
          </select>
        </label>
        {draft.digest_frequency === "weekly" && (
          <label>Day of week
            <select value={draft.delivery_weekday} onChange={(e) => set("delivery_weekday", Number(e.target.value))} name="delivery_weekday">
              {WEEKDAYS.map((d, i) => <option key={d} value={i}>{d}</option>)}
            </select>
          </label>
        )}
        <label>Time
          <select value={draft.delivery_hour} disabled={off} onChange={(e) => set("delivery_hour", Number(e.target.value))} name="delivery_hour">
            {Array.from({ length: 24 }, (_, h) => <option key={h} value={h}>{hourLabel(h)}</option>)}
          </select>
        </label>
        <label>Timezone
          <select value={draft.timezone} disabled={off} onChange={(e) => set("timezone", e.target.value)} name="timezone">
            {(zones.includes(draft.timezone) ? zones : [draft.timezone, ...zones]).map((z) => <option key={z} value={z}>{z}</option>)}
          </select>
        </label>
        <label className="check">
          <input type="checkbox" checked={draft.in_app_enabled} disabled={off} onChange={(e) => set("in_app_enabled", e.target.checked)} name="in_app_enabled" />
          Show digests in the app (notification bell)
        </label>
        <label className="check">
          <input type="checkbox" checked={draft.email_opt_in} disabled={off} onChange={(e) => set("email_opt_in", e.target.checked)} name="email_opt_in" />
          Also email me my digest
        </label>
        <p className="hint">Email is off until you opt in here. You can unsubscribe at any time from any digest email or by clearing this box. {off ? "" : scheduleSummary(draft)}</p>
        {!off && prefs.next_digest_at && <p className="hint">Next digest: {whenText(prefs.next_digest_at, prefs.timezone)} · digests with nothing new are skipped.</p>}
        {error && <p role="alert" className="form-error">{error}</p>}
        {saved && <p role="status" className="form-success">Settings saved.</p>}
        <button type="submit" disabled={busy}>{busy ? "Saving…" : "Save settings"}</button>
      </form>
      <p className="hint">{prefs.note}</p>
    </>
  );
}
