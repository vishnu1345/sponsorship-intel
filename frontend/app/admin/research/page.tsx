import type { Metadata } from "next";

import ResearchAdmin from "./research";

export const metadata: Metadata = { title: "Research · Admin · Sponsorship Intel" };

export default function Page() {
  return (
    <main className="dash-page">
      <ResearchAdmin />
    </main>
  );
}
