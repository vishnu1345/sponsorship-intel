"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState } from "react";

import { apiFetch } from "@/lib/api";

// Public page: the link's token is the credential and only turns OFF digest email. The action needs a click
// (not a page load) so mail scanners that prefetch links cannot unsubscribe anyone by accident.
export default function UnsubscribeForm() {
  const token = useSearchParams().get("token") ?? "";
  const [state, setState] = useState<"idle" | "busy" | "done" | "error">("idle");
  const [message, setMessage] = useState("");

  async function confirm() {
    setState("busy");
    try {
      const r = await apiFetch<{ message: string }>("/notifications/unsubscribe", { method: "POST", body: JSON.stringify({ token }) });
      setMessage(r.message);
      setState("done");
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Something went wrong.");
      setState("error");
    }
  }

  if (!token) return <p role="alert" className="form-error">This unsubscribe link is incomplete.</p>;
  if (state === "done") {
    return (
      <>
        <p role="status" className="form-success" data-testid="unsubscribed">{message}</p>
        <p className="hint">You can opt back in any time in <Link href="/dashboard/notifications">notification settings</Link>.</p>
      </>
    );
  }
  return (
    <>
      <p>This stops sponsorship digest emails for the account this link was sent to. In-app notifications are not affected.</p>
      {state === "error" && <p role="alert" className="form-error">{message}</p>}
      <button type="button" onClick={confirm} disabled={state === "busy"}>{state === "busy" ? "Unsubscribing…" : "Unsubscribe"}</button>
    </>
  );
}
