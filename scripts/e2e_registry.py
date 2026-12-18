#!/usr/bin/env python3
"""End-to-end checks for the brand & source registry against a running Compose stack.

- Admin calls go DIRECTLY to the backend (127.0.0.1:${BACKEND_HOST_PORT:-8000}) with
  X-Admin-API-Key from the environment (never printed).
- Creator calls go through the Next.js proxy, like the browser.
Expects the seed script to have been run. Standard library only.
Uses one signup and one login (well under the auth rate limit).
"""

import http.client
import json
import os
import secrets
import sys
from http.cookies import SimpleCookie

HOST = "127.0.0.1"
BACKEND_PORT = int(os.environ.get("BACKEND_HOST_PORT", "8000"))
FRONTEND_PORT = int(os.environ.get("FRONTEND_HOST_PORT", "3000"))
ORIGIN = f"http://localhost:{FRONTEND_PORT}"
ADMIN_KEY = os.environ.get("ADMIN_API_KEY", "")


def request(port, method, path, body=None, headers=None, cookies=None):
    conn = http.client.HTTPConnection(HOST, port, timeout=30)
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
    return resp.status, data, set_cookies


def check(label, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {label}")
    if not ok:
        print(f"      {detail}"[:500])
        sys.exit(1)


def admin(method, path, body=None, key=None):
    return request(BACKEND_PORT, method, path, body, {"X-Admin-API-Key": ADMIN_KEY if key is None else key})


def main() -> None:
    if len(ADMIN_KEY) < 32:
        sys.exit("ADMIN_API_KEY must be set in the environment (load .env first)")

    # --- admin: sources (backend directly) ---
    s, d, _ = request(BACKEND_PORT, "GET", "/sources")
    check("GET /sources without key -> 401", s == 401, d)
    s, d, _ = admin("GET", "/sources", key="wrong-" + secrets.token_hex(20))
    check("GET /sources with wrong key -> 401", s == 401, d)
    s, d, _ = admin("GET", "/sources?page_size=10")
    names = sorted(x["name"] for x in d["items"]) if s == 200 else []
    check("GET /sources lists the seed sources", s == 200 and d["total"] >= 3
          and {"Financial Express", "Social Samosa", "The Hindu: Business"} <= set(names), d)
    s, d, _ = admin("GET", "/sources?source_type=rss&is_active=true")
    check("GET /sources?source_type=rss -> RSS only", s == 200 and all(x["source_type"] == "rss" for x in d["items"]), d)
    fe = next(x for x in admin("GET", "/sources?source_type=sitemap")[1]["items"] if x["name"] == "Financial Express")
    s, d, _ = admin("GET", f"/sources/{fe['id']}")
    check("GET /sources/{id}", s == 200 and d["source_url"] == "https://www.financialexpress.com/news-sitemap.xml", d)

    # --- admin: create + duplicate + disable ---
    tag = secrets.token_hex(4)
    src = {"name": f"E2E feed {tag}", "homepage_url": f"https://e2e-{tag}.example.com/", "source_type": "rss",
           "source_url": f"https://e2e-{tag}.example.com/feed.xml", "priority": 10}
    s, d, _ = admin("POST", "/sources", src)
    check("POST /sources -> 201", s == 201, d)
    sid = d["id"]
    s, d, _ = admin("POST", "/sources", {**src, "source_url": f"http://www.e2e-{tag}.example.com/feed.xml/"})
    check("POST /sources duplicate (normalized URL) -> 409", s == 409, d)
    s, d, _ = admin("PATCH", f"/sources/{sid}", {"is_active": False})
    check("PATCH /sources/{id} disable -> 200, kept", s == 200 and d["is_active"] is False, d)

    brand = {"name": f"E2E Brand {tag}", "website": f"https://www.e2e-brand-{tag}.example.com",
             "industries": ["consumer_electronics"], "business_models": ["d2c"], "aliases": [f"E2E B {tag}"]}
    s, d, _ = admin("POST", "/brands", brand)
    check("POST /brands -> 201", s == 201 and d["canonical_domain"] == f"e2e-brand-{tag}.example.com", d)
    bid = d["id"]
    s, d, _ = admin("POST", "/brands", {**brand, "aliases": []})
    check("POST /brands exact duplicate -> 409", s == 409, d)
    s, d, _ = admin("POST", "/brands", {**brand, "industries": ["spaceflight"]})
    check("POST /brands unknown industry -> 422", s == 422, d)

    # --- the web proxy refuses the admin header ---
    s, d, _ = request(FRONTEND_PORT, "GET", "/api/sources", headers={"X-Admin-API-Key": ADMIN_KEY})
    check("GET /api/sources via web proxy with admin key -> 403 (not forwarded)", s == 403, d)

    # --- creator through the proxy ---
    email = f"registry-{tag}@example.com"
    password = "e2e " + secrets.token_urlsafe(24)
    s, d, _ = request(FRONTEND_PORT, "POST", "/api/auth/signup", {"email": email, "password": password},
                      {"Origin": ORIGIN})
    check("creator signup -> 201", s == 201, d)
    s, d, sc = request(FRONTEND_PORT, "POST", "/api/auth/login", {"email": email, "password": password},
                       {"Origin": ORIGIN})
    check("creator login -> 200", s == 200, d)
    jar = SimpleCookie()
    for c in sc:
        jar.load(c)
    cookies = {k: m.value for k, m in jar.items()}

    s, d, _ = request(FRONTEND_PORT, "GET", "/api/brand-taxonomy", cookies=cookies)
    check("creator GET /brand-taxonomy (14 industries, 7 models)",
          s == 200 and len(d["industries"]) == 14 and len(d["business_models"]) == 7, d)
    s, d, _ = request(FRONTEND_PORT, "GET", "/api/brands?q=boat&page_size=5", cookies=cookies)
    check("creator GET /brands?q=boat -> boAt", s == 200 and [b["name"] for b in d["items"]] == ["boAt"], d)
    s, d, _ = request(FRONTEND_PORT, "GET", "/api/brands?industry=beauty_personal_care&business_model=d2c",
                      cookies=cookies)
    check("creator GET /brands filtered by industry + business model",
          s == 200 and "Mamaearth" in [b["name"] for b in d["items"]], d)
    s, d, _ = request(FRONTEND_PORT, "GET", f"/api/brands/{bid}", cookies=cookies)
    check("creator GET /brands/{id}", s == 200 and d["id"] == bid, d)
    s, d, _ = request(FRONTEND_PORT, "GET", "/api/sources", cookies=cookies)
    check("creator GET /sources -> 401 (admin only)", s == 401, d)
    csrf = cookies.get("si_csrf", "")
    s, d, _ = request(FRONTEND_PORT, "POST", "/api/brands", brand, {"Origin": ORIGIN, "X-CSRF-Token": csrf}, cookies)
    check("creator POST /brands -> 401 (admin only)", s == 401, d)

    # Admin disables the test brand: hidden from creators, still retrievable by admins.
    s, d, _ = admin("PATCH", f"/brands/{bid}", {"is_active": False})
    check("PATCH /brands/{id} disable", s == 200 and d["is_active"] is False, d)
    s, d, _ = request(FRONTEND_PORT, "GET", f"/api/brands/{bid}", cookies=cookies)
    check("disabled brand hidden from creators -> 404", s == 404, d)
    s, d, _ = admin("GET", f"/brands/{bid}")
    check("disabled brand still exists for admins", s == 200, d)

    # Phase 8: search (keyword mode needs no model, so this also works in CI) and the niche taxonomy.
    s, d, _ = request(FRONTEND_PORT, "GET", "/api/search?q=Mamaearth&mode=keyword&type=brands", cookies=cookies)
    check("creator GET /search exact brand name -> Mamaearth first",
          s == 200 and d["brands"] and d["brands"][0]["name"] == "Mamaearth" and d["brands"][0]["scores"]["exact_match"], d)
    s, d, _ = request(FRONTEND_PORT, "GET", "/api/search?q=mobile%20gaming&mode=keyword&type=niches", cookies=cookies)
    check("creator GET /search niches -> mobile-gaming with parent",
          s == 200 and d["niches"][0]["slug"] == "mobile-gaming" and d["niches"][0]["parent"]["slug"] == "gaming", d)
    s, d, _ = request(FRONTEND_PORT, "GET", "/api/search?q=x&limit=500", cookies=cookies)
    check("creator GET /search limit above maximum -> 422", s == 422, d)
    s, d, _ = request(FRONTEND_PORT, "GET", "/api/search?q=skincare")
    check("anonymous GET /search -> 401", s == 401, d)
    s, d, _ = request(FRONTEND_PORT, "GET", "/api/niches", cookies=cookies)
    check("creator GET /niches lists the seeded taxonomy", s == 200 and len(d["items"]) >= 28, d)
    # Phase 10: brand contacts (seeded real contacts, verified sources). Admin reads directly from the backend;
    # creators may only read contacts of brands in their own leads (this creator has none) -> 404.
    s, d, _ = request(FRONTEND_PORT, "GET", "/api/search?q=Mamaearth&mode=keyword&type=brands", cookies=cookies)
    mama = d["brands"][0]["id"]
    s, d, _ = admin("GET", f"/brands/{mama}/contacts")
    check("admin GET /brands/{id}/contacts lists seeded, source-verified contacts",
          s == 200 and len(d["items"]) >= 1 and all(c["source_url"] and c["verification_status"] == "source_verified"
                                                    for c in d["items"]), d)
    s, d, _ = request(FRONTEND_PORT, "GET", f"/api/brands/{mama}/contacts", cookies=cookies)
    check("creator GET contacts of a brand outside their leads -> 404 (anti-harvesting)", s == 404, d)
    s, d, _ = request(FRONTEND_PORT, "POST", f"/api/brands/{mama}/contacts", cookies=cookies,
                      headers={"X-Admin-API-Key": "x" * 40}, body={})
    check("admin contact write through the web proxy -> 403", s == 403, d)
    print("All registry end-to-end checks passed.")


if __name__ == "__main__":
    main()
