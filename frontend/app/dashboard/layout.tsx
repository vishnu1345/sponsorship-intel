import { Suspense } from "react";

import AppShell from "@/components/app-shell";

export default function DashboardLayout({ children }: LayoutProps<"/dashboard">) {
  return (
    <Suspense fallback={<p role="status" className="shell-loading">Loading…</p>}>
      <AppShell>{children}</AppShell>
    </Suspense>
  );
}
