// Client-side mirror of the backend rules for fast feedback. The backend stays authoritative.

export const DISPLAY_NAME_MAX_LENGTH = 100;
export const AUDIENCE_SIZE_MAX = 2_147_483_647; // PostgreSQL INTEGER
export const IG_HANDLE_MAX_LENGTH = 30;
const IG_HANDLE_RE = /^(?!\.)(?!.*\.\.)(?!.*\.$)[a-z0-9._]{1,30}$/;

/** Trim, drop one optional leading "@", lowercase (same as the backend). */
export function normalizeIgHandle(value: string): string {
  const trimmed = value.trim();
  return (trimmed.startsWith("@") ? trimmed.slice(1) : trimmed).toLowerCase();
}

/** Accepts digits with optional thousands separators ("12,500"). Returns null if invalid. */
export function parseAudienceSize(value: string): number | null {
  const cleaned = value.trim().replace(/[,_\s]/g, "");
  if (!/^\d+$/.test(cleaned)) return null;
  const n = Number(cleaned);
  return Number.isSafeInteger(n) && n <= AUDIENCE_SIZE_MAX ? n : null;
}

export type ProfileFormValues = {
  displayName: string;
  categories: string[];
  audienceSize: string;
  igHandle: string;
  acceptTerms: boolean;
};

export type ProfileFormErrors = Partial<Record<"display_name" | "categories" | "audience_size" | "ig_handle" | "accept_terms", string>>;

export function validateProfileForm(
  v: ProfileFormValues,
  allowedCategories: ReadonlySet<string>,
  { requireTerms }: { requireTerms: boolean },
): ProfileFormErrors {
  const e: ProfileFormErrors = {};
  const name = v.displayName.trim();
  if (!name) e.display_name = "Display name is required.";
  else if (name.length > DISPLAY_NAME_MAX_LENGTH) e.display_name = `Use at most ${DISPLAY_NAME_MAX_LENGTH} characters.`;

  if (v.categories.length === 0) e.categories = "Choose at least one category.";
  else if (new Set(v.categories).size !== v.categories.length) e.categories = "Each category can be chosen once.";
  else if (v.categories.some((c) => !allowedCategories.has(c))) e.categories = "Choose categories from the list.";

  if (parseAudienceSize(v.audienceSize) === null)
    e.audience_size = "Enter your follower count as a whole number (0 or more).";

  const handle = normalizeIgHandle(v.igHandle);
  if (!handle) e.ig_handle = "Instagram username is required.";
  else if (!IG_HANDLE_RE.test(handle))
    e.ig_handle =
      "Use 1–30 letters, numbers, periods or underscores. It can't start or end with a period or contain two periods in a row.";

  if (requireTerms && !v.acceptTerms) e.accept_terms = "You must accept the terms and privacy notice to continue.";
  return e;
}
