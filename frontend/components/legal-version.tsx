"use client";

import { useEffect, useState } from "react";

import { apiFetch, type LegalInfo } from "@/lib/api";

export default function LegalVersion() {
  const [version, setVersion] = useState<string | null>(null);
  useEffect(() => {
    apiFetch<LegalInfo>("/legal/current")
      .then((info) => setVersion(info.terms_version))
      .catch(() => setVersion("unavailable"));
  }, []);
  return <code>{version ?? "…"}</code>;
}
