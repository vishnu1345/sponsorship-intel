import type { Metadata } from "next";

import DigestList from "./digest-list";

export const metadata: Metadata = { title: "Digests · Sponsorship Intel" };

export default function DigestsPage() {
  return (
    <main className="dash-page">
      <h1>Digest history</h1>
      <DigestList />
    </main>
  );
}
