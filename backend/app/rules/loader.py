import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

RULES_DIR = Path(__file__).resolve().parent


def load_irc_rule_pack(code_pack: str) -> Dict[str, Any]:
    cp = (code_pack or "IRC:SP:84-2019").upper()
    if "87" in cp:
        fname = "irc_sp87_2019.json"
    else:
        fname = "irc_sp84_2019.json"
    with open(RULES_DIR / fname, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    data["_hash"] = hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    return data


def load_sor_band_pack(state_code: str, sor_year: int) -> Tuple[Optional[Dict[str, Any]], str]:
    """Pinned regional & temporal SoR lookup (H8). Returns (pack, key)."""
    key = f"{(state_code or 'IN').upper().strip()}:{int(sor_year or 2025)}"
    with open(RULES_DIR / "morth_sor_bands.json", "r", encoding="utf-8") as fh:
        all_packs = json.load(fh).get("packs", {})
    if key in all_packs:
        pack = all_packs[key]
        pack["_hash"] = hashlib.sha256(json.dumps(pack, sort_keys=True).encode("utf-8")).hexdigest()[:12]
        return pack, key
    return None, key


def match_sor_band(description: str, unit: str, sor_pack: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not sor_pack:
        return None
    desc_l = (description or "").lower()
    unit_l = (unit or "").lower().strip()
    for band in sor_pack.get("bands", []):
        if unit_l in band.get("units", []) or any(u == unit_l for u in band.get("units", [])):
            if any(ex in desc_l for ex in band.get("exclude_keywords", [])):
                continue
            if any(kw in desc_l for kw in band.get("keywords", [])):
                return band
    return None
