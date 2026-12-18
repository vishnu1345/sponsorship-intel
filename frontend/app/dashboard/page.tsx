import type { Metadata } from "next";

import Overview from "./overview";

export const metadata: Metadata = { title: "Overview · Sponsorship Intel" };

export default function DashboardPage() {
  return (
    <main className="dash-page">
      <Overview />
    </main>
  );
}
