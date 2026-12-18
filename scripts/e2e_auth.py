#!/usr/bin/env python3
"""End-to-end auth checks through the Next.js proxy (browser-equivalent path).

Runs against a running Compose stack: http://127.0.0.1:${FRONTEND_HOST_PORT:-3000}.
Uses only the Python standard library. Exits non-zero on the first failure.
Note: the final step deliberately trips the login rate limit for this client IP.
"""

import http.client
import json
import os
import secrets
import sys
from http.cookies import SimpleCookie

HOST = "127.0.0.1"
PORT = int(os.environ.get("FRONTEND_HOST_PORT", "3000"))
ORIGIN = os.environ.get("E2E_ORIGIN", f"http://localhost:{PORT}")
PASSWORD = "e2e " + secrets.token_urlsafe(24)  # random per run


def request(method, path, body=None, cookies=None, headers=None):
    conn = http.client.HTTPConnection(HOST, PORT, timeout=30)
    hdrs = {"Accept": "application/json", **(headers or {})}
    if body is not None:
        hdrs["Content-Type"] = "application/json"
    if cookies:
        hdrs["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=hdrs)
    resp = conn.getresponse()
    raw = resp.read()
    set_cookies = resp.headers.get_all("Set-Cookie") or []
    conn.close()
    try:
        data = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        data = raw.decode(errors="replace")[:200]
    return resp.status, data, set_cookies, resp.headers


def check(cond, label):
    if not cond:
        print(f"FAIL: {label}", file=sys.stderr)
        sys.exit(1)
    print(f"PASS: {label}")


def apply_set_cookies(jar, set_cookies):
    for header in set_cookies:
        c = SimpleCookie()
        c.load(header)
        for name, morsel in c.items():
            if morsel["max-age"] == "0" or morsel.value == "":
                jar.pop(name, None)
            else:
                jar[name] = morsel.value


def signup_and_login(email):
    status, data, _, _ = request("POST", "/api/auth/signup", {"email": email, "password": PASSWORD}, headers={"Origin": ORIGIN})
    check(status == 201 and data["email"] == email, f"signup via proxy -> 201 ({email})")
    status, data, set_cookies, headers = request("POST", "/api/auth/login", {"email": email, "password": PASSWORD}, headers={"Origin": ORIGIN})
    check(status == 200 and data["email"] == email, "login via proxy -> 200")
    return set_cookies, headers


suffix = secrets.token_hex(4)
alice, bob = f"alice-{suffix}@example.com", f"bob-{suffix}@example.com"

# --- signup / login and Set-Cookie through the proxy ---------------------------------
set_cookies, headers = signup_and_login(alice)
status, _, _, _ = request("POST", "/api/auth/signup", {"email": alice.upper(), "password": PASSWORD}, headers={"Origin": ORIGIN})
check(status == 409, "duplicate signup (different case) via proxy -> 409")

by_name = {h.split("=", 1)[0]: h for h in set_cookies}
check({"si_access", "si_csrf"} <= set(by_name), "proxy forwards both Set-Cookie headers")
access, csrf_c = by_name["si_access"], by_name["si_csrf"]
check("HttpOnly" in access and "HttpOnly" not in csrf_c, "access cookie HttpOnly; CSRF cookie readable by JS")
check(all("SameSite=lax" in c and "Path=/" in c for c in (access, csrf_c)), "cookies are SameSite=Lax, Path=/")
check(all("Domain=" not in c for c in (access, csrf_c)), "cookies are host-only (bound to the frontend origin)")
check(headers.get("Cache-Control") == "no-store", "login response is not cacheable")

jar = {}
apply_set_cookies(jar, set_cookies)
csrf = jar["si_csrf"]

# --- protected endpoint ------------------------------------------------------------
status, data, _, _ = request("GET", "/api/users/me", cookies=jar)
check(status == 200 and data["email"] == alice and set(data) == {"id", "email", "onboarding_completed", "is_admin"},
      "/api/users/me with cookie -> 200 {id, email, onboarding_completed, is_admin}")
check(data["onboarding_completed"] is False, "new user has incomplete onboarding")
status, _, _, _ = request("GET", "/api/users/me")
check(status == 401, "/api/users/me without cookie -> 401")
status, _, _, _ = request("GET", "/api/users/me", cookies={"si_access": "tampered.jwt.value"})
check(status == 401, "/api/users/me with invalid token -> 401")

# --- page gating (Next.js proxy.ts) ----------------------------------------------------
status, _, _, hdrs = request("GET", "/dashboard", headers={"Accept": "text/html"})
check(status in (307, 308) and hdrs.get("Location", "").endswith("/login"), "/dashboard without cookie redirects to /login")
status, _, _, _ = request("GET", "/dashboard", cookies=jar, headers={"Accept": "text/html"})
check(status == 200, "/dashboard with cookie -> 200")

# --- CSRF through the proxy ------------------------------------------------------------
status, _, _, _ = request("POST", "/api/notes", {"content": "x"}, cookies=jar, headers={"Origin": ORIGIN})
check(status == 403, "POST /api/notes without CSRF token -> 403")
status, _, _, _ = request("POST", "/api/notes", {"content": "x"}, cookies=jar, headers={"Origin": "https://evil.example", "X-CSRF-Token": csrf})
check(status == 403, "POST /api/notes from untrusted Origin -> 403")
status, note, _, _ = request("POST", "/api/notes", {"content": "alice secret"}, cookies=jar, headers={"Origin": ORIGIN, "X-CSRF-Token": csrf})
check(status == 201, "POST /api/notes with CSRF token + trusted Origin -> 201")

# --- tenant isolation through the proxy -------------------------------------------------
bob_cookies, _ = signup_and_login(bob)
bob_jar = {}
apply_set_cookies(bob_jar, bob_cookies)
bob_hdrs = {"Origin": ORIGIN, "X-CSRF-Token": bob_jar["si_csrf"]}
status, data, _, _ = request("GET", "/api/notes", cookies=bob_jar)
check(status == 200 and data == [], "other tenant's note list is empty")
status, _, _, _ = request("GET", f"/api/notes/{note['id']}", cookies=bob_jar)
check(status == 404, "other tenant cannot read the note (404)")
status, _, _, _ = request("PATCH", f"/api/notes/{note['id']}", {"content": "pwned"}, cookies=bob_jar, headers=bob_hdrs)
check(status == 404, "other tenant cannot update the note (404)")
status, _, _, _ = request("DELETE", f"/api/notes/{note['id']}", cookies=bob_jar, headers=bob_hdrs)
check(status == 404, "other tenant cannot delete the note (404)")
status, _, _, _ = request("POST", "/api/notes", {"content": "planted", "user_id": note["id"]}, cookies=bob_jar, headers=bob_hdrs)
check(status == 422, "client-supplied user_id is rejected (422)")
status, data, _, _ = request("GET", f"/api/notes/{note['id']}", cookies=jar)
check(status == 200 and data["content"] == "alice secret", "owner's note is unchanged")

# --- creator profile / onboarding through the proxy ------------------------------------------
status, legal, _, _ = request("GET", "/api/legal/current")
check(status == 200 and legal["placeholder"] is True, "terms version is served and marked as placeholder")
profile_body = {"display_name": "Alice", "categories": ["technology"], "audience_size": 1200,
                "ig_handle": "@Alice.E2E", "terms_version": legal["terms_version"]}
alice_hdrs = {"Origin": ORIGIN, "X-CSRF-Token": csrf}
status, _, _, _ = request("GET", "/api/users/profile", cookies=jar)
check(status == 404, "GET /api/users/profile before onboarding -> 404")
status, _, _, _ = request("POST", "/api/users/profile", profile_body, cookies=jar, headers=alice_hdrs)
check(status == 400, "POST /api/users/profile without terms acceptance -> 400")
status, _, _, _ = request("POST", "/api/users/profile", {**profile_body, "accept_terms": True}, cookies=jar, headers={"Origin": ORIGIN})
check(status == 403, "POST /api/users/profile without CSRF token -> 403")
status, created, _, _ = request("POST", "/api/users/profile", {**profile_body, "accept_terms": True}, cookies=jar, headers=alice_hdrs)
check(status == 201 and created["ig_handle"] == "alice.e2e" and created["data_source"] == "self_reported",
      "POST /api/users/profile with terms -> 201, handle normalized, marked self-reported")
status, updated, _, _ = request("POST", "/api/users/profile", {**profile_body, "display_name": "Alice B"}, cookies=jar, headers=alice_hdrs)
check(status == 200 and updated["onboarding_completed_at"] == created["onboarding_completed_at"],
      "repeat POST updates (200) and keeps onboarding_completed_at")
status, data, _, _ = request("GET", "/api/users/me", cookies=jar)
check(data["onboarding_completed"] is True, "/api/users/me reports onboarding_completed after onboarding")
status, _, _, _ = request("GET", "/api/users/profile", cookies=bob_jar)
check(status == 404, "other tenant does not see this profile")
status, _, _, _ = request("POST", "/api/users/profile", {**profile_body, "accept_terms": True, "user_id": data["id"]},
                          cookies=bob_jar, headers=bob_hdrs)
check(status == 422, "ownership fields in the profile body are rejected (422)")

# --- logout ----------------------------------------------------------------------------
status, _, set_cookies, _ = request("POST", "/api/auth/logout", cookies=jar, headers={"Origin": ORIGIN})
check(status == 403, "logout without CSRF token -> 403")
status, _, set_cookies, _ = request("POST", "/api/auth/logout", cookies=jar, headers={"Origin": ORIGIN, "X-CSRF-Token": csrf})
check(status == 204, "logout with CSRF token -> 204")
check(any(h.startswith("si_access=") and "Max-Age=0" in h for h in set_cookies), "logout clears the access cookie via proxy")
apply_set_cookies(jar, set_cookies)
status, _, _, _ = request("GET", "/api/users/me", cookies=jar)
check(status == 401, "/api/users/me after logout -> 401")

# --- rate limiting (keep last) ------------------------------------------------------------
limit = int(os.environ.get("AUTH_RATE_LIMIT_MAX", "10"))
if limit > 0:
    statuses = []
    for i in range(limit + 1):
        # A spoofed X-Forwarded-For must not create a fresh bucket.
        s, _, _, _ = request("POST", "/api/auth/login", {"email": alice, "password": "wrong password, long enough"},
                             headers={"Origin": ORIGIN, "X-Forwarded-For": f"203.0.113.{i}"})
        statuses.append(s)
        if s == 429:
            break
    check(statuses[-1] == 429 and len(statuses) <= limit + 1,
          f"login rate limit returns 429 within {limit + 1} attempts despite spoofed X-Forwarded-For ({statuses})")

print("All end-to-end auth checks passed.")
