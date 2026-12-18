"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import InstagramConnectPlaceholder from "@/components/instagram-connect-placeholder";
import { ErrorState, PageHeader, Skeleton } from "@/components/ui";
import { ApiError, apiFetch, type Category, type Profile } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import {
  DISPLAY_NAME_MAX_LENGTH,
  normalizeIgHandle,
  parseAudienceSize,
  validateProfileForm,
  type ProfileFormErrors,
} from "@/lib/profile-validation";

type Errors = ProfileFormErrors & { form?: string };

export default function Settings() {
  const { user, onUnauthorized } = useApp();
  const [profile, setProfile] = useState<Profile | null>(null);
  const [categories, setCategories] = useState<Category[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);

  const [editing, setEditing] = useState(false);
  const [displayName, setDisplayName] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [audienceSize, setAudienceSize] = useState("");
  const [igHandle, setIgHandle] = useState("");
  const [errors, setErrors] = useState<Errors>({});
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    let cancelled = false;
    Promise.all([apiFetch<Profile>("/users/profile"), apiFetch<Category[]>("/taxonomy/categories")])
      .then(([p, c]) => { if (!cancelled) { setProfile(p); setCategories(c); } })
      .catch((err) => {
        if (cancelled) return;
        if (err instanceof ApiError && err.status === 401) onUnauthorized();
        else setLoadError(err instanceof Error ? err.message : "Could not load your profile.");
      });
    return () => { cancelled = true; };
  }, [tick, onUnauthorized]);

  const retry = useCallback(() => { setLoadError(null); setTick((t) => t + 1); }, []);

  function startEdit(p: Profile) {
    setDisplayName(p.display_name);
    setSelected(p.categories);
    setAudienceSize(String(p.audience_size));
    setIgHandle(p.ig_handle);
    setErrors({});
    setSaved(false);
    setEditing(true);
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!categories) return;
    const allowed = new Set(categories.map((c) => c.id));
    const found = validateProfileForm({ displayName, categories: selected, audienceSize, igHandle, acceptTerms: false }, allowed, { requireTerms: false });
    setErrors(found);
    if (Object.keys(found).length) return;
    setSaving(true);
    try {
      const p = await apiFetch<Profile>("/users/profile", {
        method: "POST",
        body: JSON.stringify({
          display_name: displayName.trim(),
          categories: selected,
          audience_size: parseAudienceSize(audienceSize),
          ig_handle: normalizeIgHandle(igHandle),
        }),
      });
      setProfile(p);
      setEditing(false);
      setSaved(true);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) { onUnauthorized(); return; }
      if (err instanceof ApiError && err.status === 422) setErrors({ ...err.fieldErrors, form: "Please fix the highlighted fields." });
      else setErrors({ form: err instanceof Error ? err.message : "Could not save your profile." });
    } finally {
      setSaving(false);
    }
  }

  const labels = Object.fromEntries((categories ?? []).map((c) => [c.id, c.label]));
  if (loadError) return <><PageHeader title="Settings" /><ErrorState message={loadError} onRetry={retry} /></>;
  if (!profile || !categories) return <><PageHeader title="Settings" /><Skeleton lines={6} label="Loading your settings" /></>;

  return (
    <>
      <PageHeader title="Settings" subtitle="Your profile drives how opportunities are matched and ranked." />
      {saved ? <p role="status" className="success-note">Profile saved. Matching will use the new details on its next run.</p> : null}

      <section className="profile-card" aria-labelledby="profile-heading">
        <div className="row">
          <h2 id="profile-heading" data-testid="profile-display-name">{profile.display_name}</h2>
          {!editing ? <button type="button" className="secondary" onClick={() => startEdit(profile)}>Edit profile</button> : null}
        </div>

        {!editing ? (
          <>
            <dl>
              <dt>Categories</dt>
              <dd data-testid="profile-categories">{profile.categories.map((c) => labels[c] ?? c).join(", ")}</dd>
              <dt>Instagram</dt>
              <dd>
                <span data-testid="profile-ig-handle">@{profile.ig_handle}</span>{" "}
                <span className="badge" title="Entered by you; not verified with Instagram">Self-reported · unverified</span>
              </dd>
              <dt>Followers</dt>
              <dd>
                <span data-testid="profile-audience-size">{profile.audience_size.toLocaleString("en-US")}</span>{" "}
                <span className="badge" title="Entered by you; not verified with Instagram">Self-reported · unverified</span>
              </dd>
            </dl>
            <p className="hint">Verified data from Instagram will appear separately once account connection is available.</p>
            <InstagramConnectPlaceholder />
          </>
        ) : (
          <form className="auth-form" onSubmit={onSubmit} noValidate aria-busy={saving} aria-label="Edit profile">
            {errors.form && <p role="alert" className="form-error">{errors.form}</p>}
            <label>
              Display name
              <input name="display_name" value={displayName} maxLength={DISPLAY_NAME_MAX_LENGTH + 20}
                     onChange={(e) => setDisplayName(e.target.value)} aria-invalid={!!errors.display_name} disabled={saving} />
              {errors.display_name && <span className="field-error">{errors.display_name}</span>}
            </label>
            <fieldset className="categories" aria-invalid={!!errors.categories} disabled={saving}>
              <legend>Content categories</legend>
              <div className="category-grid">
                {categories.map((c) => (
                  <label key={c.id} className="check">
                    <input type="checkbox" name="categories" value={c.id} checked={selected.includes(c.id)}
                           onChange={() => setSelected((prev) => prev.includes(c.id) ? prev.filter((x) => x !== c.id) : [...prev, c.id])} />
                    {c.label}
                  </label>
                ))}
              </div>
              {errors.categories && <span className="field-error">{errors.categories}</span>}
            </fieldset>
            <label>
              Instagram username
              <span className="input-prefix">
                <span aria-hidden="true">@</span>
                <input name="ig_handle" value={igHandle} autoCapitalize="none" autoCorrect="off" spellCheck={false}
                       onChange={(e) => setIgHandle(e.target.value)} aria-invalid={!!errors.ig_handle} disabled={saving} />
              </span>
              {errors.ig_handle && <span className="field-error">{errors.ig_handle}</span>}
            </label>
            <label>
              Instagram followers
              <input name="audience_size" inputMode="numeric" value={audienceSize}
                     onChange={(e) => setAudienceSize(e.target.value)} aria-invalid={!!errors.audience_size} disabled={saving} />
              {errors.audience_size && <span className="field-error">{errors.audience_size}</span>}
            </label>
            <p className="hint">Username and follower count are self-reported and shown as unverified.</p>
            <div className="opp-actions">
              <button type="submit" disabled={saving}>{saving ? "Saving…" : "Save profile"}</button>
              <button type="button" className="secondary" disabled={saving} onClick={() => setEditing(false)}>Cancel</button>
            </div>
          </form>
        )}
      </section>

      <section className="panel" aria-labelledby="acct-h">
        <h2 id="acct-h">Account</h2>
        <dl className="kv">
          <dt>Email</dt><dd>{user.email}</dd>
          <dt>Onboarding completed</dt>
          <dd>{profile.onboarding_completed_at ? new Date(profile.onboarding_completed_at).toLocaleString() : "Not yet"}</dd>
          <dt>Terms accepted</dt>
          <dd>{profile.terms_accepted_at ? new Date(profile.terms_accepted_at).toLocaleDateString() : "—"}{" "}
            <span className="hint">(version {profile.terms_version})</span></dd>
        </dl>
        <p>
          <Link href="/dashboard/notifications">Notification preferences</Link> · <Link href="/dashboard/digests">Digest history</Link> ·{" "}
          <Link href="/dashboard/relationships">Brand relationships</Link>
        </p>
      </section>
    </>
  );
}
