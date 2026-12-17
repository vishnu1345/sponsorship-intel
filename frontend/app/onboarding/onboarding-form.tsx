"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState, type FormEvent } from "react";

import InstagramConnectPlaceholder from "@/components/instagram-connect-placeholder";
import { ApiError, apiFetch, type Category, type LegalInfo, type Profile } from "@/lib/api";
import {
  DISPLAY_NAME_MAX_LENGTH,
  normalizeIgHandle,
  parseAudienceSize,
  validateProfileForm,
  type ProfileFormErrors,
} from "@/lib/profile-validation";
import { useSession } from "@/lib/use-session";

type Errors = ProfileFormErrors & { form?: string };

export default function OnboardingForm() {
  const router = useRouter();
  const { state, refresh } = useSession("needs-onboarding");

  const [categories, setCategories] = useState<Category[] | null>(null);
  const [legal, setLegal] = useState<LegalInfo | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [displayName, setDisplayName] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [audienceSize, setAudienceSize] = useState("");
  const [igHandle, setIgHandle] = useState("");
  const [acceptTerms, setAcceptTerms] = useState(false);
  const [errors, setErrors] = useState<Errors>({});
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (state.status !== "ready") return;
    Promise.all([apiFetch<Category[]>("/taxonomy/categories"), apiFetch<LegalInfo>("/legal/current")])
      .then(([cats, info]) => {
        setCategories(cats);
        setLegal(info);
      })
      .catch(() => setLoadError("Could not load the onboarding form. Please refresh the page."));
  }, [state.status]);

  const allowed = useMemo(() => new Set((categories ?? []).map((c) => c.id)), [categories]);

  function toggleCategory(id: string) {
    setSelected((prev) => (prev.includes(id) ? prev.filter((c) => c !== id) : [...prev, id]));
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!legal) return;
    const found = validateProfileForm(
      { displayName, categories: selected, audienceSize, igHandle, acceptTerms },
      allowed,
      { requireTerms: true },
    );
    setErrors(found);
    if (Object.keys(found).length) return;

    setSubmitting(true);
    try {
      await apiFetch<Profile>("/users/profile", {
        method: "POST",
        body: JSON.stringify({
          display_name: displayName.trim(),
          categories: selected,
          audience_size: parseAudienceSize(audienceSize),
          ig_handle: normalizeIgHandle(igHandle),
          accept_terms: acceptTerms,
          terms_version: legal.terms_version,
        }),
      });
      const user = await refresh(); // refresh auth state before navigating
      router.replace(user.onboarding_completed ? "/dashboard" : "/onboarding");
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        router.replace("/login");
        return;
      }
      if (err instanceof ApiError && err.status === 422) {
        setErrors({ ...err.fieldErrors, form: "Please fix the highlighted fields." });
      } else if (err instanceof ApiError && err.status === 400) {
        setErrors({ accept_terms: err.message, form: err.message });
      } else {
        setErrors({ form: err instanceof Error ? err.message : "Could not save your profile." });
      }
      setSubmitting(false);
    }
  }

  if (state.status === "error") return <p role="alert" className="form-error">{state.message}</p>;
  if (state.status === "loading") return <p>Loading…</p>;
  if (loadError) return <p role="alert" className="form-error">{loadError}</p>;
  if (!categories || !legal) return <p>Loading the form…</p>;

  return (
    <form className="auth-form" onSubmit={onSubmit} noValidate aria-busy={submitting}>
      <p className="hint">Signed in as {state.user.email}</p>
      {errors.form && <p role="alert" className="form-error">{errors.form}</p>}

      <label>
        Display name
        <input name="display_name" value={displayName} maxLength={DISPLAY_NAME_MAX_LENGTH + 20}
          onChange={(e) => setDisplayName(e.target.value)} aria-invalid={!!errors.display_name} disabled={submitting} />
        {errors.display_name && <span className="field-error">{errors.display_name}</span>}
      </label>

      <fieldset className="categories" aria-invalid={!!errors.categories} disabled={submitting}>
        <legend>Content categories <span className="hint">(choose one or more)</span></legend>
        <div className="category-grid">
          {categories.map((c) => (
            <label key={c.id} className="check">
              <input type="checkbox" name="categories" value={c.id} checked={selected.includes(c.id)}
                onChange={() => toggleCategory(c.id)} />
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
            onChange={(e) => setIgHandle(e.target.value)} aria-invalid={!!errors.ig_handle} disabled={submitting} />
        </span>
        {errors.ig_handle && <span className="field-error">{errors.ig_handle}</span>}
      </label>

      <label>
        Instagram followers
        <input name="audience_size" inputMode="numeric" value={audienceSize} placeholder="e.g. 12500"
          onChange={(e) => setAudienceSize(e.target.value)} aria-invalid={!!errors.audience_size} disabled={submitting} />
        {errors.audience_size && <span className="field-error">{errors.audience_size}</span>}
      </label>

      <p className="hint">
        Your username and follower count are <strong>self-reported</strong> and shown as unverified until you can
        connect Instagram in a future release.
      </p>
      <InstagramConnectPlaceholder />

      <label className="check terms">
        <input type="checkbox" name="accept_terms" checked={acceptTerms} onChange={(e) => setAcceptTerms(e.target.checked)}
          aria-invalid={!!errors.accept_terms} disabled={submitting} />
        <span>
          I accept the <Link href={legal.terms_path} target="_blank">terms</Link> and{" "}
          <Link href={legal.privacy_path} target="_blank">privacy notice</Link>
          {legal.placeholder && <span className="hint"> (development placeholders)</span>}.
        </span>
      </label>
      {errors.accept_terms && <span className="field-error">{errors.accept_terms}</span>}

      <button type="submit" disabled={submitting}>{submitting ? "Saving…" : "Complete onboarding"}</button>
    </form>
  );
}
