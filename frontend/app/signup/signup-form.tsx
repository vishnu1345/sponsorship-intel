"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { ApiError, apiFetch, PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH, validateEmail } from "@/lib/api";

type Errors = { email?: string; password?: string; confirm?: string; form?: string };

export default function SignupForm() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [errors, setErrors] = useState<Errors>({});
  const [submitting, setSubmitting] = useState(false);

  function validate(): Errors {
    const e: Errors = {};
    const emailError = validateEmail(email);
    if (emailError) e.email = emailError;
    if (password.length < PASSWORD_MIN_LENGTH)
      e.password = `Use at least ${PASSWORD_MIN_LENGTH} characters. A passphrase of several words works well.`;
    else if (password.length > PASSWORD_MAX_LENGTH) e.password = `Use at most ${PASSWORD_MAX_LENGTH} characters.`;
    if (confirm !== password) e.confirm = "Passwords do not match.";
    return e;
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const found = validate();
    setErrors(found);
    if (Object.keys(found).length) return;

    setSubmitting(true);
    try {
      await apiFetch("/auth/signup", { method: "POST", body: JSON.stringify({ email, password }) });
      router.push("/login?registered=1");
    } catch (err) {
      const message =
        err instanceof ApiError && err.status === 409
          ? "An account with this email already exists. Try logging in."
          : err instanceof Error
            ? err.message
            : "Signup failed.";
      setErrors({ form: message });
      setSubmitting(false);
    }
  }

  return (
    <form className="auth-form" onSubmit={onSubmit} noValidate>
      {errors.form && <p role="alert" className="form-error">{errors.form}</p>}
      <label>
        Email
        <input type="email" name="email" autoComplete="email" value={email}
          onChange={(e) => setEmail(e.target.value)} aria-invalid={!!errors.email} disabled={submitting} />
        {errors.email && <span className="field-error">{errors.email}</span>}
      </label>
      <label>
        Password
        <input type="password" name="password" autoComplete="new-password" value={password}
          onChange={(e) => setPassword(e.target.value)} aria-invalid={!!errors.password} disabled={submitting} />
        <span className="hint">At least {PASSWORD_MIN_LENGTH} characters.</span>
        {errors.password && <span className="field-error">{errors.password}</span>}
      </label>
      <label>
        Confirm password
        <input type="password" name="confirm" autoComplete="new-password" value={confirm}
          onChange={(e) => setConfirm(e.target.value)} aria-invalid={!!errors.confirm} disabled={submitting} />
        {errors.confirm && <span className="field-error">{errors.confirm}</span>}
      </label>
      <button type="submit" disabled={submitting}>{submitting ? "Creating account…" : "Create account"}</button>
      <p>Already have an account? <Link href="/login">Log in</Link></p>
    </form>
  );
}
