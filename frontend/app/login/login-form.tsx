"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState, type FormEvent } from "react";

import { apiFetch, homeFor, validateEmail, type User } from "@/lib/api";

type Errors = { email?: string; password?: string; form?: string };

export default function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const registered = params.get("registered") === "1";
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [errors, setErrors] = useState<Errors>({});
  const [submitting, setSubmitting] = useState(false);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const found: Errors = {};
    const emailError = validateEmail(email);
    if (emailError) found.email = emailError;
    if (!password) found.password = "Password is required.";
    setErrors(found);
    if (Object.keys(found).length) return;

    setSubmitting(true);
    try {
      const user = await apiFetch<User>("/auth/login", { method: "POST", body: JSON.stringify({ email, password }) });
      router.replace(homeFor(user)); // /onboarding until the creator profile is complete

    } catch (err) {
      setErrors({ form: err instanceof Error ? err.message : "Login failed." });
      setSubmitting(false);
    }
  }

  return (
    <form className="auth-form" onSubmit={onSubmit} noValidate>
      {registered && !errors.form && <p role="status" className="form-success">Account created. Please log in.</p>}
      {errors.form && <p role="alert" className="form-error">{errors.form}</p>}
      <label>
        Email
        <input type="email" name="email" autoComplete="email" value={email}
          onChange={(e) => setEmail(e.target.value)} aria-invalid={!!errors.email} disabled={submitting} />
        {errors.email && <span className="field-error">{errors.email}</span>}
      </label>
      <label>
        Password
        <input type="password" name="password" autoComplete="current-password" value={password}
          onChange={(e) => setPassword(e.target.value)} aria-invalid={!!errors.password} disabled={submitting} />
        {errors.password && <span className="field-error">{errors.password}</span>}
      </label>
      <button type="submit" disabled={submitting}>{submitting ? "Logging in…" : "Log in"}</button>
      <p>New here? <Link href="/signup">Create an account</Link></p>
    </form>
  );
}
