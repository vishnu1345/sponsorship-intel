import type { Metadata } from "next";

import Dashboard from "./dashboard";

export const metadata: Metadata = { title: "Dashboard · Sponsorship Intel" };

export default function DashboardPage() {
  return (
    <main className="auth-page">
      <h1>Dashboard</h1>
      <Dashboard />
    </main>
  );
}
