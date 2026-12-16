#!/usr/bin/env python3
"""Extract per-rank champion ability cooldowns from Riot Data Dragon and audit them against CommunityDragon.

This is an offline/static-data audit. It does not log into League of Legends, use a game client,
or interact with a Riot account. Data Dragon is the primary source; CommunityDragon is a cross-check.

Outputs:
  data/champion_cooldowns.json
  data/champion_cooldowns_audit.json
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DD_VERSIONS = "https://ddragon.leagueoflegends.com/api/versions.json"
DD_CHAMPION_FULL = "https://ddragon.leagueoflegends.com/cdn/{version}/data/zh_CN/championFull.json"
CD_CHAMPION = "https://raw.communitydragon.org/{version}/plugins/rcp-be-lol-game-data/global/default/v1/champions/{key}.json"
SLOTS = ["Q", "W", "E", "R"]


def fetch_json(url: str, attempts: int = 4, timeout: int = 40):
    last = None
    for n in range(attempts):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "hextech-aram-cooldown-audit/1.0 (static data validation)",
                    "Accept": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as res:
                return json.loads(res.read().decode("utf-8"))
        except Exception as exc:  # network/HTTP errors
            last = exc
            if n + 1 < attempts:
                time.sleep(0.8 * (n + 1))
    raise RuntimeError(f"failed to fetch {url}: {last}")


def number_list(values):
    result = []
    for value in values or []:
        try:
            result.append(float(value))
        except (TypeError, ValueError):
            result.append(None)
    return result


def same_values(a, b, tolerance=1e-9):
    if len(a) != len(b):
        return False
    for x, y in zip(a, b):
        if x is None or y is None:
            if x is not y:
                return False
        elif abs(x - y) > tolerance:
            return False
    return True


def main() -> int:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    versions = fetch_json(DD_VERSIONS)
    dd_version = str(versions[0])
    cd_version = ".".join(dd_version.split(".")[:2])
    print(f"Data Dragon: {dd_version}; CommunityDragon: {cd_version}")

    dd_full = fetch_json(DD_CHAMPION_FULL.format(version=dd_version))
    raw_champions = dd_full.get("data", {})
    champions_out = []
    mismatches = []
    missing_cdragon = []
    rank6 = []
    zero_cd = []
    compared = 0
    matched = 0

    ordered = sorted(raw_champions.items(), key=lambda item: str(item[1].get("key", "")))

    def fetch_cd(item):
        _champ_id, _champ = item
        _key = str(_champ.get("key", ""))
        try:
            return _key, fetch_json(CD_CHAMPION.format(version=cd_version, key=_key)), None
        except Exception as exc:
            return _key, {}, exc

    cd_by_key = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for _key, _cd, _err in pool.map(fetch_cd, ordered):
            cd_by_key[_key] = (_cd, _err)

    for champ_id, champ in ordered:
        key = str(champ.get("key", ""))
        cd, cd_err = cd_by_key.get(key, ({}, None))
        if cd_err:
            missing_cdragon.append({"id": champ_id, "key": key, "name": champ.get("name"), "error": str(cd_err)})
        cd_spells = {str(spell.get("spellKey", "")).lower(): spell for spell in cd.get("spells", [])}
        abilities = []
        for index, spell in enumerate(champ.get("spells", [])):
            slot = SLOTS[index] if index < len(SLOTS) else f"X{index + 1}"
            maxrank = int(spell.get("maxrank") or 0)
            dd_cd = number_list(spell.get("cooldown"))
            dd_cost = number_list(spell.get("cost"))
            cd_spell = cd_spells.get(slot.lower())
            cd_cd_full = number_list(cd_spell.get("cooldownCoefficients")) if cd_spell else []
            # CommunityDragon often carries one extra trailing rank; compare only the
            # ranks that Data Dragon says the ability actually has.
            cd_cd = cd_cd_full[:maxrank] if maxrank else []
            if len(dd_cd) != maxrank:
                mismatch = "ddragon-length-vs-maxrank"
                match = False
            elif not cd_spell:
                mismatch = "missing-communitydragon-spell"
                match = False
            elif len(cd_cd) != maxrank:
                mismatch = "communitydragon-short"
                match = False
            elif not same_values(dd_cd, cd_cd):
                mismatch = "cooldown-values-differ"
                match = False
            else:
                mismatch = None
                match = True
            compared += 1
            if match:
                matched += 1
            else:
                mismatches.append({
                    "champion": champ.get("name"),
                    "championId": champ_id,
                    "key": key,
                    "slot": slot,
                    "ability": spell.get("name"),
                    "maxrank": maxrank,
                    "ddragon": dd_cd,
                    "communityDragon": cd_cd,
                    "communityDragonFull": cd_cd_full,
                    "reason": mismatch,
                })
            if maxrank > 5:
                rank6.append({"champion": champ.get("name"), "ability": spell.get("name"), "slot": slot, "maxrank": maxrank, "cooldowns": dd_cd})
            if any(value == 0 for value in dd_cd if value is not None):
                zero_cd.append({"champion": champ.get("name"), "ability": spell.get("name"), "slot": slot, "cooldowns": dd_cd})
            abilities.append({
                "slot": slot,
                "name": spell.get("name"),
                "maxrank": maxrank,
                "cooldowns": dd_cd,
                "costs": dd_cost,
                "communityDragonCooldowns": cd_cd_full,
                "auditMatch": match,
                "auditReason": mismatch,
            })
        champions_out.append({
            "id": champ_id,
            "key": key,
            "name": champ.get("name"),
            "title": champ.get("title"),
            "abilities": abilities,
        })

    summary = {
        "champions": len(champions_out),
        "spells": compared,
        "compared": compared,
        "matched": matched,
        "mismatched": len(mismatches),
        "missingCommunityDragon": len(missing_cdragon),
        "rankAboveFive": len(rank6),
        "spellsWithZeroCooldown": len(zero_cd),
    }
    out = {
        "meta": {
            "generatedAt": datetime.now(timezone.utc).isoformat(),
            "ddragonVersion": dd_version,
            "communityDragonVersion": cd_version,
            "ddragonLocale": "zh_CN",
            "sources": {
                "primary": "Riot Data Dragon championFull.json: spells[].cooldown (per ability rank)",
                "crossCheck": "CommunityDragon champion JSON: spells[].cooldownCoefficients",
                "wiki": "League of Legends Wiki is not used as a primary cooldown source",
            },
            "inGameVerification": False,
            "note": "Static-data extraction and automated comparison only. No game client login, no gameplay automation, and no Riot account was used.",
            "summary": summary,
        },
        "champions": champions_out,
    }
    audit = {
        "meta": out["meta"],
        "summary": summary,
        "mismatches": mismatches,
        "missingCommunityDragon": missing_cdragon,
        "rankAboveFive": rank6,
        "spellsWithZeroCooldown": zero_cd,
    }
    (DATA_DIR / "champion_cooldowns.json").write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (DATA_DIR / "champion_cooldowns_audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if mismatches:
        print("first mismatches:")
        for row in mismatches[:10]:
            print(" -", row["champion"], row["slot"], row["ability"], row["reason"], row["ddragon"], row["communityDragon"])
    return 0 if not mismatches and not missing_cdragon else 2


if __name__ == "__main__":
    sys.exit(main())
