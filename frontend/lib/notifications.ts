// Types and pure helpers for notification preferences, in-app notifications and digests (Phase 11).
// All text from the API is rendered as text by React (never as HTML).

export type Frequency = "daily" | "weekly" | "disabled";

export type Preferences = {
  digest_frequency: Frequency;
  email_opt_in: boolean;
  in_app_enabled: boolean;
  timezone: string;
  delivery_hour: number;
  delivery_weekday: number;
  next_digest_at: string | null;
  email_opted_in_at: string | null;
  email_opted_out_at: string | null;
  note: string;
};

export type AppNotification = {
  id: string;
  kind: "digest";
  title: string;
  body: string;
  digest_id: string;
  created_at: string;
  read_at: string | null;
};

export type ChannelStatus = {
  status: string;
  provider: string | null;
  attempts: number;
  error_code: string | null;
  delivered_at: string | null;
  counted_as_notification: boolean;
};

export type DigestSummary = {
  id: string;
  scheduled_for: string;
  created_at: string;
  frequency: "daily" | "weekly";
  timezone: string;
  trigger: "scheduled" | "manual";
  item_count: number;
  channels: { email?: ChannelStatus; in_app?: ChannelStatus };
};

export type DigestItem = {
  position: number;
  lead_id: string | null;
  score: number;
  notified_at: string | null;
  snapshot: {
    brand_name: string;
    event_title: string;
    reason: string | null;
    sponsorship_confirmed: boolean;
    score: number;
    tier: string;
    crm_stage: string;
    signal_type: string | null;
    expires_at: string | null;
  };
};

export type DigestDetail = DigestSummary & { items: DigestItem[]; note: string };
export type Page<T> = { items: T[]; total: number; page: number; page_size: number };

export const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
export const DEFAULT_TIMEZONE = "Asia/Kolkata";

export const DELIVERY_LABELS: Record<string, { label: string; detail: string }> = {
  pending: { label: "Queued", detail: "Waiting to be sent." },
  sending: { label: "Sending", detail: "Being handed to the email server." },
  sent: { label: "Sent", detail: "Accepted by the email server (this does not prove it reached your inbox)." },
  simulated: { label: "Simulated", detail: "Development mode: no email left the system." },
  delivered: { label: "Delivered in app", detail: "Saved to your notifications." },
  failed: { label: "Failed", detail: "The email could not be sent." },
  unknown: { label: "Unknown", detail: "The email server connection dropped mid-send; it may or may not have arrived." },
  cancelled: { label: "Cancelled", detail: "Not sent because email notifications were turned off." },
};

export function deliveryLabel(status: string | undefined): string {
  return status ? DELIVERY_LABELS[status]?.label ?? status : "Not requested";
}

export function hourLabel(hour: number): string {
  const h = ((hour % 24) + 24) % 24;
  return `${String(h).padStart(2, "0")}:00`;
}

export function scheduleSummary(p: Pick<Preferences, "digest_frequency" | "delivery_hour" | "delivery_weekday" | "timezone">): string {
  if (p.digest_frequency === "disabled") return "Digests are turned off.";
  const when = p.digest_frequency === "weekly" ? `every ${WEEKDAYS[p.delivery_weekday] ?? "week"}` : "every day";
  return `${when[0].toUpperCase()}${when.slice(1)} at ${hourLabel(p.delivery_hour)} (${p.timezone})`;
}

export function timezoneOptions(): string[] {
  let zones: string[] = [];
  try {
    zones = (Intl as unknown as { supportedValuesOf?: (k: string) => string[] }).supportedValuesOf?.("timeZone") ?? [];
  } catch {
    zones = [];
  }
  return Array.from(new Set([DEFAULT_TIMEZONE, "UTC", ...zones])).sort();
}

export function unreadLabel(n: number): string {
  if (n <= 0) return "Notifications";
  return `Notifications, ${n > 99 ? "99+" : n} unread`;
}

export function badgeCount(n: number): string | null {
  return n <= 0 ? null : n > 99 ? "99+" : String(n);
}

export const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function whenText(iso: string | null | undefined, timeZone?: string): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  try {
    return d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short", ...(timeZone ? { timeZone } : {}) });
  } catch {
    return d.toLocaleString();
  }
}
