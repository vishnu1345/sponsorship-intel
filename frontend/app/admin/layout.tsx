import { Suspense } from "react";

import AppShell from "@/components/app-shell";

export default function AdminLayout({ children }: LayoutProps<"/admin">) {
  return (
    <Suspense fallback={<p role="status" className="shell-loading">Loading…</p>}>
      <AppShell area="admin">{children}</AppShell>
    </Suspense>
  );
}
