"""Operator check: is the Gemini key valid and is each configured model served to this project?
Usage (inside a worker container):  python -m app.agents.llm.gemini_check [--list]
Makes only GET models / models/{id} calls (no generation, no quota use for content). Never prints the key."""

from __future__ import annotations

import argparse
import json
import sys

import httpx

from app.agents.llm.factory import get_gemini_settings
from app.agents.llm.usage import PURPOSES


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="list models that support generateContent")
    args = parser.parse_args(argv)
    st = get_gemini_settings()
    if not st.configured:
        print("GEMINI_API_KEY is not set (put it in .env; see docs/phases/phase-15e-hosted-llm.md)")
        return 2
    headers = {"x-goog-api-key": st.gemini_api_key.get_secret_value()}
    with httpx.Client(timeout=15, trust_env=False) as client:
        if args.list:
            resp = client.get(f"{st.gemini_base_url}/models", headers=headers, params={"pageSize": 1000})
            if resp.status_code != 200:
                print(f"models.list failed: HTTP {resp.status_code}")
                return 1
            for m in resp.json().get("models", []):
                if "generateContent" in (m.get("supportedGenerationMethods") or []):
                    print(m.get("name", "").removeprefix("models/"), m.get("inputTokenLimit"),
                          m.get("outputTokenLimit"), "thinking" if m.get("thinking") else "")
        ok = True
        for purpose in PURPOSES:
            model = st.model_for(purpose)
            if not model:
                print(json.dumps({"purpose": purpose, "model": None, "status": "not configured"}))
                continue
            resp = client.get(f"{st.gemini_base_url}/models/{model}", headers=headers)
            status = "ok" if resp.status_code == 200 else f"HTTP {resp.status_code}"
            ok = ok and resp.status_code == 200
            print(json.dumps({"purpose": purpose, "model": model, "status": status}))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
