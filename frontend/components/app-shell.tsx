"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import NotificationBell from "@/components/notification-bell";
import { AppContext } from "@/lib/app-context";
import { apiFetch } from "@/lib/api";
import { useSession } from "@/lib/use-session";

export type NavItem = { href: string; label: string; exact?: boolean };

const CREATOR_NAV: NavItem[] = [
  { href: "/dashboard", label: "Overview", exact: true },
  { href: "/dashboard/opportunities", label: "Opportunities" },
  { href: "/dashboard/relationships", label: "Relationships" },
  { href: "/dashboard/digests", label: "Digests" },
  { href: "/dashboard/settings", label: "Settings" },
];

const ADMIN_NAV: NavItem[] = [
  { href: "/admin", label: "Overview", exact: true },
  { href: "/admin/brands", label: "Brands" },
  { href: "/admin/sources", label: "Sources" },
  { href: "/admin/signals", label: "Signals" },
  { href: "/admin/research", label: "Research" },
  { href: "/admin/health", label: "Source health" },
  { href: "/admin/jobs", label: "Jobs" },
  { href: "/dashboard", label: "← Creator view", exact: true },
];

/** `area="admin"` swaps the navigation. Admin pages are guarded by the server on every request; the check here only avoids showing a dead UI. */
export default function AppShell({ children, area = "creator" }: { children: ReactNode; area?: "creator" | "admin" }) {
  const router = useRouter();
  const pathname = usePathname();
  const { state } = useSession("onboarded");
  const [navFor, setNavFor] = useState<string | null>(null); // path the mobile nav was opened on: navigating closes it
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  const navOpen = navFor === pathname;

  const onUnauthorized = useCallback(() => router.replace("/login"), [router]);

  // Cursor glow: cards read --mx/--my (pointer position inside the card) for a soft highlight. Cosmetic only.
  useEffect(() => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const onMove = (e: PointerEvent) => {
      const el = (e.target as HTMLElement | null)?.closest<HTMLElement>(".glow");
      if (!el) return;
      const r = el.getBoundingClientRect();
      el.style.setProperty("--mx", `${e.clientX - r.left}px`);
      el.style.setProperty("--my", `${e.clientY - r.top}px`);
    };
    document.addEventListener("pointermove", onMove, { passive: true });
    return () => document.removeEventListener("pointermove", onMove);
  }, []);

  useEffect(() => {
    if (!menuOpen) return;
    const onDown = (e: MouseEvent) => !menuRef.current?.contains(e.target as Node) && setMenuOpen(false);
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setMenuOpen(false);
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("mousedown", onDown); document.removeEventListener("keydown", onKey); };
  }, [menuOpen]);

  useEffect(() => {
    if (!navOpen) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setNavFor(null);
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [navOpen]);

  const ctx = useMemo(() => (state.status === "ready" ? { user: state.user, onUnauthorized } : null), [state, onUnauthorized]);

  async function logout() {
    try { await apiFetch("/auth/logout", { method: "POST" }); } catch { /* leave anyway */ }
    router.replace("/login");
  }

  if (state.status === "error") return <main className="dash-page"><p role="alert" className="form-error">{state.message}</p></main>;
  if (!ctx) return <div className="shell-loading" role="status" aria-label="Loading your account"><span className="skeleton" style={{ width: "40%" }} /></div>;

  const active = (n: NavItem) => (n.exact ? pathname === n.href : pathname === n.href || pathname.startsWith(`${n.href}/`));
  return (
    <AppContext.Provider value={ctx}>
      <a className="skip-link" href="#main-content">Skip to content</a>
      <div className="shell">
        <header className="shell-header">
          <button type="button" className="icon-btn nav-toggle" aria-label="Menu" aria-expanded={navOpen} aria-controls="app-nav"
                  onClick={() => setNavFor(navOpen ? null : pathname)}>☰</button>
          <Link href={area === "admin" ? "/admin" : "/dashboard"} className="brand-mark">Sponsorship Intel{area === "admin" ? " · Admin" : ""}</Link>
          <div className="shell-header-actions">
            <NotificationBell onUnauthorized={onUnauthorized} />
            <div className="account" ref={menuRef}>
              <button type="button" className="account-btn secondary" aria-haspopup="menu" aria-expanded={menuOpen}
                      onClick={() => setMenuOpen((o) => !o)}>
                <span className="avatar" aria-hidden="true">{ctx.user.email.slice(0, 1).toUpperCase()}</span>
                <span className="account-email" data-testid="user-email">{ctx.user.email}</span>
              </button>
              {menuOpen ? (
                <div className="menu" role="menu" aria-label="Account">
                  <p className="menu-id hint">Signed in as {ctx.user.email}</p>
                  <Link role="menuitem" href="/dashboard/settings" onClick={() => setMenuOpen(false)}>Account and profile</Link>
                  <Link role="menuitem" href="/dashboard/notifications" onClick={() => setMenuOpen(false)}>Notification settings</Link>
                  {ctx.user.is_admin ? <Link role="menuitem" href="/admin" onClick={() => setMenuOpen(false)}>Admin console</Link> : null}
                  <button role="menuitem" type="button" className="menu-btn" onClick={logout}>Log out</button>
                </div>
              ) : null}
            </div>
          </div>
        </header>
        <nav id="app-nav" className={`shell-nav${navOpen ? " open" : ""}`} aria-label="Main">
          <ul>
            {(area === "admin" ? ADMIN_NAV : CREATOR_NAV).map((n) => (
              <li key={n.href}>
                <Link href={n.href} aria-current={active(n) ? "page" : undefined} className={active(n) ? "active" : undefined}>{n.label}</Link>
              </li>
            ))}
          </ul>
        </nav>
        {navOpen ? <button type="button" className="nav-scrim" aria-label="Close menu" onClick={() => setNavFor(null)} /> : null}
        <div className="shell-content" id="main-content" tabIndex={-1}>
          {area === "admin" && !ctx.user.is_admin ? (
            <main className="dash-page">
              <h1>Administrator access required</h1>
              <p>Your account is not an administrator. Admin access is granted only by the operators of this deployment.</p>
              <p><Link href="/dashboard">Back to your dashboard</Link></p>
            </main>
          ) : children}
        </div>
      </div>
    </AppContext.Provider>
  );
}
