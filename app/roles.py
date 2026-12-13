"""Map a user's ERP roles to assistant profiles (persona + starter questions)."""
from __future__ import annotations

from .config import load_json_config


def profiles_for(roles: list[str], is_admin: bool) -> dict:
    cfg = load_json_config("roles.json")
    matched = []
    for p in cfg.get("profiles", []):
        if (p["id"] == "admin" and is_admin) or set(p.get("roles", [])) & set(roles):
            matched.append(p)
    starters: list[str] = []
    for p in matched:
        for s in p.get("starters", []):
            if s not in starters:
                starters.append(s)
    if not starters:
        starters = list(cfg.get("default_starters", []))
    return {
        "labels": [p["label"] for p in matched],
        "focus": [p["focus"] for p in matched if p.get("focus")],
        "starters": starters[:8],
    }
