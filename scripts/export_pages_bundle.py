"""Sync static UI assets and export live API snapshot into docs/ for GitHub Pages."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "src" / "pocket_desk" / "static"
DOCS_DIR = ROOT / "docs"
API_BASE = os.environ.get("API_BASE", "http://127.0.0.1:8010")


def main() -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    (DOCS_DIR / "data").mkdir(parents=True, exist_ok=True)
    (DOCS_DIR / ".nojekyll").write_text("", encoding="utf-8")

    for fname in ("index.html", "styles.css", "app.js"):
        shutil.copy2(STATIC_DIR / fname, DOCS_DIR / fname)

    with httpx.Client(timeout=15.0) as client:
        overview = client.get(f"{API_BASE}/api/v1/overview").json()
        ledger = client.get(f"{API_BASE}/api/v1/audit/ledger?limit=50").json()
        ticker_details = {}
        for row in overview["watchlist"]:
            sym = row["ticker"]
            ticker_details[sym] = client.get(f"{API_BASE}/api/v1/ticker/{sym}").json()

    bundle = {
        "overview": overview,
        "ledger": ledger,
        "ticker_details": ticker_details,
    }
    out_path = DOCS_DIR / "data" / "live_snapshot.json"
    out_path.write_text(json.dumps(bundle, indent=2), encoding="utf-8")
    print(f"Exported {len(ticker_details)} ticker snapshots to {out_path}")


if __name__ == "__main__":
    main()
