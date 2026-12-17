"use client";

import { useEffect, useState } from "react";

type HealthState =
  | { kind: "loading" }
  | { kind: "ok"; status: string }
  | { kind: "error"; message: string };

export default function HealthStatus() {
  const [state, setState] = useState<HealthState>({ kind: "loading" });

  useEffect(() => {
    const controller = new AbortController();

    fetch("/api/health", { cache: "no-store", signal: controller.signal })
      .then(async (res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const body: unknown = await res.json();
        const status =
          typeof body === "object" && body !== null && "status" in body
            ? String((body as { status: unknown }).status)
            : "unknown";
        setState({ kind: "ok", status });
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setState({ kind: "error", message: err instanceof Error ? err.message : String(err) });
      });

    return () => controller.abort();
  }, []);

  if (state.kind === "loading") return <p data-testid="backend-status">Checking backend…</p>;
  if (state.kind === "error")
    return <p data-testid="backend-status">Backend unreachable: {state.message}</p>;
  return (
    <p data-testid="backend-status">
      Backend status: <strong>{state.status}</strong>
    </p>
  );
}
