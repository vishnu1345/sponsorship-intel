import type { Metadata } from "next";

import Sources from "./sources";

export const metadata: Metadata = { title: "Sources · Admin · Sponsorship Intel" };

export default function SourcesPage() {
  return (
    <main className="dash-page">
      <Sources />
    </main>
  );
}
