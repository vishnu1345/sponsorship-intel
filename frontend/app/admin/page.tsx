import type { Metadata } from "next";

import AdminOverview from "./overview";

export const metadata: Metadata = { title: "Admin · Sponsorship Intel" };

export default function AdminPage() {
  return (
    <main className="dash-page">
      <AdminOverview />
    </main>
  );
}
