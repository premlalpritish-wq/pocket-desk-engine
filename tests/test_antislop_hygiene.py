"""Automated antislop hygiene & AWS manifest validation tests."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "src" / "pocket_desk" / "static"


def test_zero_em_dashes_in_ui_and_design_docs() -> None:
    targets = [
        STATIC_DIR / "index.html",
        STATIC_DIR / "styles.css",
        STATIC_DIR / "app.js",
        ROOT / "DESIGN.md",
        ROOT / "README.md",
    ]
    for path in targets:
        if path.exists():
            text = path.read_text(encoding="utf-8")
            assert "\u2014" not in text, f"Forbidden em dash found in {path.name}"


def test_html_semantic_landmarks_and_a11y_hooks() -> None:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert '<html lang="en"' in html
    assert "<header" in html
    assert "<main" in html
    assert "<footer" in html
    assert "<nav" in html
    assert len(re.findall(r"<h1\b", html)) == 1

    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    assert "prefers-reduced-motion: reduce" in css
    assert ":focus-visible" in css
    assert "cursor: pointer" in css
    assert "user-scalable=no" not in html


def test_ecs_task_definition_is_valid_json() -> None:
    task_def_path = ROOT / "infra" / "aws" / "ecs-task-def.json"
    doc = json.loads(task_def_path.read_text(encoding="utf-8"))
    assert doc["family"] == "pocket-desk-engine"
    names = {c["name"] for c in doc["containerDefinitions"]}
    assert {"pocket-desk-api", "pocket-desk-worker"} <= names
