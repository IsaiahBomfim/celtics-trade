#!/usr/bin/env python3
"""
make_fixtures.py — generate synthetic raw_cache payloads for offline testing.

This writes files in exactly the shape nba_api caches them
({result_set_name: {"headers": [...], "data": [...]}}), including the two-tier
header that LeagueDashTeamShotLocations really returns, so the whole transform
path can be exercised without touching stats.nba.com.

The NUMBERS ARE FAKE. This validates plumbing, not findings. Delete
data/raw_cache/ before the real run, or the pull will happily reuse them.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

CACHE = Path(__file__).resolve().parent.parent / "data" / "raw_cache"
CACHE.mkdir(parents=True, exist_ok=True)

SEASONS = ["2022-23", "2023-24", "2024-25", "2025-26"]
BROWN, GEORGE = 1627759, 202331
BOS, LAC, PHI = 1610612738, 1610612746, 1610612755

# player_id -> {season: (team_id, abbrev)}
ROSTER = {
    BROWN: {s: (BOS, "BOS") for s in SEASONS},
    GEORGE: {
        "2022-23": (LAC, "LAC"),
        "2023-24": (LAC, "LAC"),
        "2024-25": (PHI, "PHI"),
        "2025-26": (PHI, "PHI"),
    },
}
NAMES = {BROWN: "Jaylen Brown", GEORGE: "Paul George"}

# Real NBA team ids are contiguous from 1610612737, so BOS/LAC/PHI are already
# in this range. Building the list directly avoids the duplicate ids that an
# overwrite would introduce (which would fan out the merges and silently
# produce a 42-team "league").
TEAM_IDS = [1610612737 + i for i in range(30)]
assert len(set(TEAM_IDS)) == 30
assert {BOS, LAC, PHI} <= set(TEAM_IDS)

ZONES = [
    "Restricted Area",
    "In The Paint (Non-RA)",
    "Mid-Range",
    "Left Corner 3",
    "Right Corner 3",
    "Above the Break 3",
    "Backcourt",
]

rng = random.Random(20260911)


def dump(key: str, payload: dict) -> None:
    (CACHE / f"{key}.json").write_text(json.dumps(payload))


# ---------------------------------------------------------------- player stats
ADV_HEADERS = [
    "PLAYER_ID", "PLAYER_NAME", "TEAM_ID", "TEAM_ABBREVIATION", "AGE", "GP",
    "W", "L", "MIN", "OFF_RATING", "DEF_RATING", "NET_RATING", "AST_PCT",
    "OREB_PCT", "DREB_PCT", "REB_PCT", "TM_TOV_PCT", "EFG_PCT", "TS_PCT",
    "USG_PCT", "PACE", "PIE", "POSS",
]
BASE_HEADERS = [
    "PLAYER_ID", "PLAYER_NAME", "TEAM_ID", "TEAM_ABBREVIATION", "AGE", "GP",
    "W", "L", "MIN", "FGM", "FGA", "FG_PCT", "FG3M", "FG3A", "FG3_PCT",
    "FTM", "FTA", "FT_PCT", "OREB", "DREB", "REB", "AST", "TOV", "STL",
    "BLK", "PTS", "PLUS_MINUS",
]


def filler_players(season: str, n: int = 40) -> list[tuple[int, str, int, str]]:
    out = []
    for i in range(n):
        pid = 900000 + i
        tid = TEAM_IDS[i % 30]
        out.append((pid, f"Filler Player {i}", tid, f"T{i % 30:02d}"))
    return out


for season in SEASONS:
    adv_rows, base_rows = [], []
    roster = [
        (pid, NAMES[pid], *ROSTER[pid][season]) for pid in (BROWN, GEORGE)
    ] + filler_players(season)

    for pid, name, tid, abbr in roster:
        gp = rng.randint(55, 78)
        minutes = gp * rng.uniform(24, 36)
        adv_rows.append([
            pid, name, tid, abbr, rng.randint(22, 36), gp,
            gp // 2, gp - gp // 2, round(minutes, 1),
            round(rng.uniform(108, 122), 1), round(rng.uniform(106, 120), 1),
            round(rng.uniform(-8, 12), 1), round(rng.uniform(0.10, 0.30), 3),
            round(rng.uniform(0.01, 0.08), 3), round(rng.uniform(0.08, 0.22), 3),
            round(rng.uniform(0.05, 0.15), 3), round(rng.uniform(0.08, 0.15), 3),
            round(rng.uniform(0.50, 0.60), 3), round(rng.uniform(0.54, 0.64), 3),
            round(rng.uniform(0.15, 0.34), 3), round(rng.uniform(96, 102), 1),
            round(rng.uniform(0.08, 0.18), 3), int(minutes * 2.1),
        ])
        fga = int(minutes * rng.uniform(0.35, 0.55))
        fgm = int(fga * rng.uniform(0.42, 0.52))
        fg3a = int(fga * rng.uniform(0.25, 0.50))
        base_rows.append([
            pid, name, tid, abbr, rng.randint(22, 36), gp,
            gp // 2, gp - gp // 2, round(minutes, 1),
            fgm, fga, round(fgm / fga, 3), int(fg3a * 0.36), fg3a, 0.36,
            int(fga * 0.2), int(fga * 0.25), 0.82,
            rng.randint(20, 90), rng.randint(150, 400), rng.randint(180, 480),
            rng.randint(100, 450), rng.randint(80, 220), rng.randint(40, 110),
            rng.randint(15, 90), int(fgm * 2.35), rng.randint(-300, 400),
        ])

    dump(f"leaguedashplayerstats_advanced_{season}",
         {"LeagueDashPlayerStats": {"headers": ADV_HEADERS, "data": adv_rows}})
    dump(f"leaguedashplayerstats_base_{season}",
         {"LeagueDashPlayerStats": {"headers": BASE_HEADERS, "data": base_rows}})

# ---------------------------------------------------------------------- on/off
ONOFF_HEADERS = [
    "GROUP_SET", "TEAM_ID", "TEAM_ABBREVIATION", "TEAM_NAME", "VS_PLAYER_ID",
    "VS_PLAYER_NAME", "COURT_STATUS", "GP", "MIN", "OFF_RATING", "DEF_RATING",
    "NET_RATING", "PACE", "POSS",
]

for pid in (BROWN, GEORGE):
    for season in SEASONS:
        tid, abbr = ROSTER[pid][season]
        key = f"onoff_{tid}_{season}"
        if (CACHE / f"{key}.json").exists():
            continue

        teammates = [(pid, NAMES[pid])] + [
            (950000 + i, f"Teammate {i}") for i in range(13)
        ]
        on_rows, off_rows = [], []
        for tpid, tname in teammates:
            gp = rng.randint(50, 80)
            on_min = rng.uniform(250, 2400)
            off_min = rng.uniform(600, 2600)
            on_o, on_d = rng.uniform(108, 124), rng.uniform(105, 120)
            off_o, off_d = rng.uniform(105, 120), rng.uniform(108, 122)
            on_rows.append([
                "Players On Court", tid, abbr, f"Team {abbr}", tpid, tname,
                "On", gp, round(on_min, 1), round(on_o, 1), round(on_d, 1),
                round(on_o - on_d, 1), round(rng.uniform(96, 102), 1),
                int(on_min * 2.1),
            ])
            off_rows.append([
                "Players Off Court", tid, abbr, f"Team {abbr}", tpid, tname,
                "Off", gp, round(off_min, 1), round(off_o, 1), round(off_d, 1),
                round(off_o - off_d, 1), round(rng.uniform(96, 102), 1),
                int(off_min * 2.1),
            ])

        dump(key, {
            "OverallTeamPlayerOnOffDetails": {
                "headers": ["GROUP_SET", "GROUP_VALUE", "TEAM_ID", "GP", "MIN",
                            "OFF_RATING", "DEF_RATING", "NET_RATING"],
                "data": [["Overall", f"Team {abbr}", tid, 82, 19800.0,
                          115.2, 112.8, 2.4]],
            },
            "PlayersOnCourtTeamPlayerOnOffDetails": {
                "headers": ONOFF_HEADERS, "data": on_rows},
            "PlayersOffCourtTeamPlayerOnOffDetails": {
                "headers": ONOFF_HEADERS, "data": off_rows},
        })

# --------------------------------------------------------------- shot splits
AREA_HEADERS = [
    "GROUP_SET", "GROUP_VALUE", "FGM", "FGA", "FG_PCT", "FG3M", "FG3A",
    "FG3_PCT", "EFG_PCT", "BLKA", "CFID", "CFPARAMS",
]

for pid in (BROWN, GEORGE):
    for season in SEASONS:
        rows = []
        for zone in ZONES:
            fga = {"Restricted Area": rng.randint(250, 420),
                   "In The Paint (Non-RA)": rng.randint(90, 180),
                   "Mid-Range": rng.randint(80, 260),
                   "Left Corner 3": rng.randint(15, 55),
                   "Right Corner 3": rng.randint(15, 55),
                   "Above the Break 3": rng.randint(240, 480),
                   "Backcourt": rng.randint(0, 4)}[zone]
            pct = {"Restricted Area": 0.66, "In The Paint (Non-RA)": 0.44,
                   "Mid-Range": 0.42, "Left Corner 3": 0.39,
                   "Right Corner 3": 0.38, "Above the Break 3": 0.35,
                   "Backcourt": 0.0}[zone]
            fgm = int(fga * pct)
            is3 = zone in ("Left Corner 3", "Right Corner 3",
                           "Above the Break 3", "Backcourt")
            rows.append([
                "Shot Area", zone, fgm, fga,
                round(fgm / fga, 3) if fga else 0.0,
                fgm if is3 else 0, fga if is3 else 0,
                round(fgm / fga, 3) if (is3 and fga) else 0.0,
                round((fgm + 0.5 * (fgm if is3 else 0)) / fga, 3) if fga else 0.0,
                rng.randint(0, 30), 1, "",
            ])
        dump(f"shootingsplits_{pid}_{season}", {
            "OverallPlayerDashboard": {
                "headers": ["GROUP_SET", "GROUP_VALUE", "FGM", "FGA", "FG_PCT"],
                "data": [["Overall", season, 600, 1300, 0.462]]},
            "ShotAreaPlayerDashboard": {"headers": AREA_HEADERS, "data": rows},
        })

# --------------------------------------------------------------- team context
TEAM_ADV_HEADERS = [
    "TEAM_ID", "TEAM_NAME", "GP", "W", "L", "W_PCT", "MIN", "OFF_RATING",
    "DEF_RATING", "NET_RATING", "AST_PCT", "AST_RATIO", "TM_TOV_PCT",
    "EFG_PCT", "TS_PCT", "PACE", "PIE",
]
TEAM_BASE_HEADERS = [
    "TEAM_ID", "TEAM_NAME", "GP", "FGM", "FGA", "FG_PCT", "FG3M", "FG3A",
    "FG3_PCT", "FTM", "FTA", "AST", "TOV", "PTS",
]

for season in SEASONS:
    adv_rows, base_rows, loc_rows = [], [], []
    for idx, tid in enumerate(TEAM_IDS):
        name = {BOS: "Boston Celtics", LAC: "LA Clippers",
                PHI: "Philadelphia 76ers"}.get(tid, f"Team {idx:02d}")
        adv_rows.append([
            tid, name, 82, 41, 41, 0.5, 19830.0,
            round(rng.uniform(108, 122), 1), round(rng.uniform(108, 120), 1),
            round(rng.uniform(-9, 11), 1), round(rng.uniform(0.55, 0.70), 3),
            round(rng.uniform(16, 22), 1), round(rng.uniform(11, 15), 1),
            round(rng.uniform(0.52, 0.58), 3), round(rng.uniform(0.55, 0.61), 3),
            round(rng.uniform(96, 103), 1), round(rng.uniform(0.45, 0.55), 3),
        ])

        # Boston is deliberately given a low paint / high three-point mix so the
        # bottom-5 claim check has something to bite on during the dry run.
        ra = rng.randint(1900, 2500) if tid != BOS else rng.randint(1500, 1750)
        paint = rng.randint(700, 1100) if tid != BOS else rng.randint(520, 640)
        mid = rng.randint(700, 1500)
        lc3 = rng.randint(180, 320)
        rc3 = rng.randint(180, 320)
        atb3 = rng.randint(1800, 2600) if tid != BOS else rng.randint(3000, 3400)
        bc = rng.randint(5, 25)
        fga = ra + paint + mid + lc3 + rc3 + atb3 + bc
        fg3a = lc3 + rc3 + atb3 + bc
        fgm = int(fga * rng.uniform(0.44, 0.49))
        base_rows.append([
            tid, name, 82, fgm, fga, round(fgm / fga, 3),
            int(fg3a * 0.36), fg3a, 0.36, int(fga * 0.22), int(fga * 0.28),
            int(fgm * rng.uniform(0.55, 0.70)), rng.randint(950, 1250),
            int(fgm * 2.4),
        ])

        row = [tid, name]
        for att in (ra, paint, mid, lc3, rc3, atb3, bc):
            made = int(att * rng.uniform(0.33, 0.66))
            row += [made, att, round(made / att, 3) if att else 0.0]
        loc_rows.append(row)

    dump(f"leaguedashteamstats_advanced_{season}",
         {"LeagueDashTeamStats": {"headers": TEAM_ADV_HEADERS, "data": adv_rows}})
    dump(f"leaguedashteamstats_base_{season}",
         {"LeagueDashTeamStats": {"headers": TEAM_BASE_HEADERS, "data": base_rows}})

    # The real two-tier header, reproduced exactly.
    dump(f"leaguedashteamshotlocations_{season}", {
        "ShotLocations": {
            "headers": [
                {"name": "SHOT_CATEGORY", "columnNames": ZONES,
                 "columnSpan": 3, "columnsToSkip": 2},
                {"name": "columns",
                 "columnNames": ["TEAM_ID", "TEAM_NAME"]
                 + ["FGM", "FGA", "FG_PCT"] * len(ZONES)},
            ],
            "data": loc_rows,
        }
    })

# Tripwire. The pull reads this same cache directory, so without a marker there
# is nothing stopping a fixture run from feeding synthetic numbers straight into
# the dashboard and the written takeaway.
(CACHE / "_SYNTHETIC_FIXTURES").write_text(
    "This cache contains FAKE data generated by make_fixtures.py.\n"
    "Delete the whole data/raw_cache/ directory before the real pull.\n"
)

print(f"wrote {len(list(CACHE.glob('*.json')))} fixture files to {CACHE}")
print("NOTE: this data is synthetic. Delete data/raw_cache/ before the real run.")
