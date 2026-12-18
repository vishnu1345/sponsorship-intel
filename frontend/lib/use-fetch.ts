"use client";

import { useCallback, useEffect, useState } from "react";

import { ApiError, apiFetch } from "@/lib/api";
import { useApp } from "@/lib/app-context";

/** GET `path` (null = skip). Returns data, error, loading and a reload(). A 401 sends the user to /login. */
export function useFetch<T>(path: string | null) {
  const { onUnauthorized } = useApp();
  const [tick, setTick] = useState(0);
  const key = path === null ? null : `${path}#${tick}`;
  const [res, setRes] = useState<{ key: string; data: T | null; error: string | null } | null>(null);

  useEffect(() => {
    if (path === null || key === null) return;
    let cancelled = false;
    apiFetch<T>(path)
      .then((data) => !cancelled && setRes({ key, data, error: null }))
      .catch((err) => {
        if (cancelled) return;
        if (err instanceof ApiError && err.status === 401) onUnauthorized();
        else setRes({ key, data: null, error: err instanceof Error ? err.message : "Could not load data." });
      });
    return () => { cancelled = true; };
  }, [path, key, onUnauthorized]);

  const reload = useCallback(() => setTick((t) => t + 1), []);
  const current = res && res.key === key ? res : null;
  return { data: current?.data ?? res?.data ?? null, error: current?.error ?? null, loading: key !== null && !current, reload };
}
