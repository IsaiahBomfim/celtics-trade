#!/usr/bin/env python3
"""
pull_nba_data.py — Stage 1 of the Brown/George trade-impact pipeline.

Pulls every dataset the analysis needs from stats.nba.com via nba_api, writes
clean CSVs to data/csv/, and caches raw payloads to data/raw_cache/ so re-runs
are free.

Run:
    pip install "nba_api>=1.11.4" pandas
    python scripts/pull_nba_data.py            # uses cache where available
    python scripts/pull_nba_data.py --refresh  # force re-download

Outputs (data/csv/):
    players.csv                  one row per target player
    player_season_stats.csv      per-season usage%/TS%/minutes/points
    onoff_splits.csv             on-court vs off-court team ratings
    shot_zone_profile.csv        shot-zone attempts, efficiency, frequency
    team_season_context.csv      all 30 teams x season: pace, ratings, shot mix
    celtics_team_context.csv     Boston subset in the project's schema shape
    league_player_advanced.csv   all qualified players, for percentile context
    _pull_manifest.json          run metadata, call count, warnings

Endpoint signatures verified against nba_api 1.11.4 (released 2026-02-20).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json

import pandas as pd
from nba_api.stats.endpoints import (
    LeagueDashPlayerStats,
    LeagueDashTeamShotLocations,
    LeagueDashTeamStats,
    PlayerDashboardByShootingSplits,
    TeamPlayerOnOffDetails,
)
from nba_api.stats.static import players as static_players
from nba_api.stats.static import teams as static_teams

from nba_config import (
    CACHE_DIR,
    CSV_DIR,
    EXPECTED_PLAYER_IDS,
    EXPECTED_TEAM_IDS,
    SEASONS,
    THROTTLE,
    WARNINGS,
    fetch,
    log,
    require_columns,
    warn,
    write_csv,
)

# Canonical zone vocabulary. ShotAreaPlayerDashboard emits these exact strings in
# GROUP_VALUE, and LeagueDashTeamShotLocations uses them as its first header
# tier, so player and team tables join on the same words without a mapping step.
SHOT_ZONES = [
    "Restricted Area",
    "In The Paint (Non-RA)",
    "Mid-Range",
    "Left Corner 3",
    "Right Corner 3",
    "Above the Break 3",
    "Backcourt",
]
PAINT_ZONES = ["Restricted Area", "In The Paint (Non-RA)"]
THREE_ZONES = ["Left Corner 3", "Right Corner 3", "Above the Break 3"]

# Minutes floor for including a player in within-team on/off percentile ranking.
# Below roughly 300 team-minutes, on/off net rating is mostly noise.
ONOFF_MIN_FLOOR = 300

# Set by --allow-synthetic; gates the fixture tripwire in main().
SYNTHETIC_OK = False


# ---------------------------------------------------------------------------
# Step 0 — identity resolution
# ---------------------------------------------------------------------------
def resolve_ids() -> dict[str, int]:
    """
    Look up player IDs from the bundled static index and assert against the
    values verified at build time. The static index ships inside the package and
    is refreshed on release, so a mismatch means the package moved under you —
    better to fail here than to silently pull the wrong Paul George.
    """
    resolved: dict[str, int] = {}
    for name, expected in EXPECTED_PLAYER_IDS.items():
        matches = static_players.find_players_by_full_name(f"^{name}$")
        if not matches:
            matches = static_players.find_players_by_full_name(name)
        if not matches:
            raise RuntimeError(f"static player index has no entry for {name!r}")
        if len(matches) > 1:
            warn(f"{name}: {len(matches)} static matches, using exact-name match")
            exact = [m for m in matches if m["full_name"].lower() == name.lower()]
            matches = exact or matches
        pid = int(matches[0]["id"])
        if pid != expected:
            warn(f"{name}: static index returned id {pid}, expected {expected}")
        resolved[name] = pid
        log.info("resolved    %-14s -> player_id %d", name, pid)

    for tname, expected in EXPECTED_TEAM_IDS.items():
        found = static_teams.find_teams_by_full_name(tname)
        if found and int(found[0]["id"]) != expected:
            warn(f"{tname}: static index returned {found[0]['id']}, expected {expected}")

    return resolved


# ---------------------------------------------------------------------------
# Step 1 — per-season player stats (league-wide, then filtered)
# ---------------------------------------------------------------------------
def pull_player_seasons(player_ids: dict[str, int]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Build player_season_stats from LeagueDashPlayerStats.

    NOTE ON ENDPOINT CHOICE: the original plan called for PlayerCareerStats here.
    That endpoint cannot supply usage% or TS% — its only mode parameter is
    per_mode36 (Totals/PerGame/Per36) and it returns box-score totals only.
    LeagueDashPlayerStats with measure_type_detailed_defense="Advanced" does
    carry USG_PCT and TS_PCT, and because it returns every player in the league
    the same four calls double as the league-wide percentile baseline.
    """
    adv_frames, base_frames = [], []

    for season in SEASONS:
        adv = fetch(
            LeagueDashPlayerStats,
            f"leaguedashplayerstats_advanced_{season}",
            season=season,
            measure_type_detailed_defense="Advanced",
            per_mode_detailed="Totals",
            season_type_all_star="Regular Season",
        )["LeagueDashPlayerStats"]
        adv["SEASON"] = season
        adv_frames.append(adv)

        base = fetch(
            LeagueDashPlayerStats,
            f"leaguedashplayerstats_base_{season}",
            season=season,
            measure_type_detailed_defense="Base",
            per_mode_detailed="Totals",
            season_type_all_star="Regular Season",
        )["LeagueDashPlayerStats"]
        base["SEASON"] = season
        base_frames.append(base)

    adv_all = pd.concat(adv_frames, ignore_index=True)
    base_all = pd.concat(base_frames, ignore_index=True)

    adv_cols = require_columns(
        adv_all,
        ["PLAYER_ID", "PLAYER_NAME", "TEAM_ID", "TEAM_ABBREVIATION", "SEASON",
         "AGE", "GP", "MIN", "USG_PCT", "TS_PCT", "EFG_PCT", "AST_PCT",
         "REB_PCT", "OFF_RATING", "DEF_RATING", "NET_RATING", "PIE", "POSS"],
        "LeagueDashPlayerStats/Advanced",
    )
    base_cols = require_columns(
        base_all,
        ["PLAYER_ID", "SEASON", "PTS", "FGA", "FG3A", "FTA", "FGM", "AST", "TOV"],
        "LeagueDashPlayerStats/Base",
    )

    merged = adv_all[adv_cols].merge(
        base_all[base_cols], on=["PLAYER_ID", "SEASON"], how="left"
    )

    # BUG FIX (found during Stage 1 verification, 2026-09-11): this endpoint's
    # MIN column, under measure_type_detailed_defense="Advanced", comes back as
    # a per-game average regardless of per_mode_detailed -- it does NOT respect
    # "Totals" the way the Base measure type's MIN does. Confirmed against real
    # per-game minutes (e.g. Brown ~35.9 in 2022-23, matching public record).
    # The original code divided this already-per-game value by GP a second
    # time, producing nonsense like 0.54 "minutes per game". MIN here IS
    # per-game; "minutes" and "min_per_game" are therefore identical on
    # purpose, both kept only so downstream SQL/Power BI references to either
    # name keep working.
    if "MIN" in merged.columns:
        merged["MIN_PER_GAME"] = merged["MIN"].round(2)
    if {"PTS", "GP"}.issubset(merged.columns):
        merged["PTS_PER_GAME"] = (merged["PTS"] / merged["GP"]).round(2)

    # One rename map, applied to both outputs. Renaming only the target table
    # (as an earlier draft did) leaves the league table on raw API names, so
    # MIN/USG_PCT never line up with minutes/usage_pct and every percentile
    # calculation quietly reads NULL.
    rename_map = {
        "PLAYER_ID": "player_id",
        "PLAYER_NAME": "player_name",
        "TEAM_ID": "team_id",
        "TEAM_ABBREVIATION": "team_abbreviation",
        "SEASON": "season",
        "GP": "gp",
        "MIN": "minutes",
        "USG_PCT": "usage_pct",
        "TS_PCT": "ts_pct",
        "PTS": "pts",
    }

    league_wide = merged.rename(columns=rename_map).copy()
    league_wide.columns = [c.lower() for c in league_wide.columns]

    target_ids = list(player_ids.values())
    targets = merged[merged["PLAYER_ID"].isin(target_ids)].copy()

    for name, pid in player_ids.items():
        got = sorted(targets.loc[targets["PLAYER_ID"] == pid, "SEASON"].unique())
        missing = [s for s in SEASONS if s not in got]
        if missing:
            warn(f"{name}: no season row for {missing} (injury, or did not play)")
        log.info("            %-14s seasons found: %s", name, ", ".join(got) or "none")

    targets = targets.rename(columns=rename_map).sort_values(
        ["player_name", "season"]
    )

    # Normalise the columns the rename map did not touch (AGE, EFG_PCT,
    # OFF_RATING, MIN_PER_GAME, ...) so the table is uniformly snake_case and
    # the SQLite DDL does not need quoted mixed-case identifiers.
    targets.columns = [c.lower() for c in targets.columns]

    return targets, league_wide


# ---------------------------------------------------------------------------
# Step 2 — on/off splits with a comparability layer
# ---------------------------------------------------------------------------
def pull_onoff(season_stats: pd.DataFrame, player_ids: dict[str, int]) -> pd.DataFrame:
    """
    Pull TeamPlayerOnOffDetails for every (team, season) either player appeared
    in, and attach the context needed to compare the two fairly.

    NOTE ON PARAMETERS: this endpoint defaults to measure_type_detailed_defense
    ="Base", which returns points and rebounds and no ratings at all. "Advanced"
    is required to get OFF_RATING / DEF_RATING / NET_RATING.

    NOTE ON INTERPRETATION: raw on/off is a team-quality measurement wearing a
    player's name. Brown's number reflects a contender's supporting cast;
    George's reflects a 76ers team that spent long stretches injured. The extra
    columns below (minute share, within-team percentile, teammate count above
    the minutes floor) exist so the Power BI page can qualify the comparison
    instead of implying the two figures are interchangeable.
    """
    pairs = (
        season_stats[["team_id", "season"]]
        .dropna()
        .drop_duplicates()
        .astype({"team_id": int})
        .sort_values(["season", "team_id"])
    )
    log.info("on/off      %d team-season combinations to pull", len(pairs))

    rows: list[pd.DataFrame] = []
    for _, pair in pairs.iterrows():
        team_id, season = int(pair["team_id"]), pair["season"]
        sets = fetch(
            TeamPlayerOnOffDetails,
            f"onoff_{team_id}_{season}",
            team_id=team_id,
            season=season,
            measure_type_detailed_defense="Advanced",
            per_mode_detailed="Totals",
            season_type_all_star="Regular Season",
        )

        on_df = sets.get("PlayersOnCourtTeamPlayerOnOffDetails", pd.DataFrame())
        off_df = sets.get("PlayersOffCourtTeamPlayerOnOffDetails", pd.DataFrame())
        if on_df.empty or off_df.empty:
            warn(f"on/off {team_id} {season}: empty on-court or off-court result set")
            continue

        keep = require_columns(
            on_df,
            ["VS_PLAYER_ID", "VS_PLAYER_NAME", "GP", "MIN",
             "OFF_RATING", "DEF_RATING", "NET_RATING"],
            f"TeamPlayerOnOffDetails/{team_id}/{season}",
        )

        on_slim = on_df[keep].add_prefix("ON_")
        off_slim = off_df[keep].add_prefix("OFF_")
        merged = on_slim.merge(
            off_slim,
            left_on="ON_VS_PLAYER_ID",
            right_on="OFF_VS_PLAYER_ID",
            how="inner",
        )
        merged["team_id"] = team_id
        merged["season"] = season
        rows.append(merged)

    if not rows:
        warn("on/off: no data pulled at all")
        return pd.DataFrame()

    onoff = pd.concat(rows, ignore_index=True)

    onoff = onoff.rename(
        columns={
            "ON_VS_PLAYER_ID": "player_id",
            "ON_VS_PLAYER_NAME": "player_name",
            "ON_GP": "gp",
            "ON_MIN": "on_court_min",
            "OFF_MIN": "off_court_min",
            "ON_OFF_RATING": "on_court_ortg",
            "ON_DEF_RATING": "on_court_drtg",
            "ON_NET_RATING": "on_court_net_rtg",
            "OFF_OFF_RATING": "off_court_ortg",
            "OFF_DEF_RATING": "off_court_drtg",
            "OFF_NET_RATING": "off_court_net_rtg",
        }
    )

    # --- comparability layer -------------------------------------------------
    # Rounded because these are differences of values already published to one
    # decimal; leaving them unrounded writes float noise like 7.400000000000006
    # into the CSV and then into Power BI.
    onoff["net_rtg_swing"] = (
        onoff["on_court_net_rtg"] - onoff["off_court_net_rtg"]
    ).round(1)
    onoff["ortg_swing"] = (onoff["on_court_ortg"] - onoff["off_court_ortg"]).round(1)
    # Defence is inverted: a lower DRtg is better, so an improvement is negative.
    # Flipping the sign here means every *_swing column reads "higher is better".
    onoff["drtg_swing"] = (
        -(onoff["on_court_drtg"] - onoff["off_court_drtg"])
    ).round(1)

    total_min = onoff["on_court_min"] + onoff["off_court_min"]
    onoff["min_share"] = (onoff["on_court_min"] / total_min).round(4)

    onoff["above_min_floor"] = onoff["on_court_min"] >= ONOFF_MIN_FLOOR

    qualified = onoff[onoff["above_min_floor"]].copy()
    qualified["onoff_rank_within_team"] = (
        qualified.groupby(["team_id", "season"])["net_rtg_swing"]
        .rank(ascending=False, method="min")
        .astype(int)
    )
    qualified["onoff_pctile_within_team"] = (
        qualified.groupby(["team_id", "season"])["net_rtg_swing"]
        .rank(pct=True)
        .round(3)
    )
    qualified["qualified_teammates"] = qualified.groupby(
        ["team_id", "season"]
    )["player_id"].transform("size")

    onoff = onoff.merge(
        qualified[
            ["player_id", "team_id", "season", "onoff_rank_within_team",
             "onoff_pctile_within_team", "qualified_teammates"]
        ],
        on=["player_id", "team_id", "season"],
        how="left",
    )

    onoff["is_target_player"] = onoff["player_id"].isin(player_ids.values())

    # Players below the minutes floor get NaN from the left join, which would
    # otherwise coerce these count columns to float and write "5.0" into SQLite.
    for col in ("onoff_rank_within_team", "qualified_teammates"):
        if col in onoff.columns:
            onoff[col] = onoff[col].astype("Int64")

    ordered = [
        "player_id", "player_name", "season", "team_id", "gp",
        "on_court_min", "off_court_min", "min_share",
        "on_court_net_rtg", "off_court_net_rtg", "net_rtg_swing",
        "on_court_ortg", "off_court_ortg", "ortg_swing",
        "on_court_drtg", "off_court_drtg", "drtg_swing",
        "above_min_floor", "onoff_rank_within_team",
        "onoff_pctile_within_team", "qualified_teammates", "is_target_player",
    ]
    ordered = [c for c in ordered if c in onoff.columns]
    return onoff[ordered].sort_values(["season", "team_id", "player_name"])


# ---------------------------------------------------------------------------
# Step 3 — shot-zone profiles
# ---------------------------------------------------------------------------
def pull_shot_zones(player_ids: dict[str, int]) -> pd.DataFrame:
    """
    Pull PlayerDashboardByShootingSplits per player-season and reshape
    ShotAreaPlayerDashboard into the shot_zone_profile table.

    NOTE ON freq_pct: ShotAreaPlayerDashboard returns FGM / FGA / FG_PCT /
    FG3M / FG3A / FG3_PCT / EFG_PCT per zone but no frequency column, so shot
    share has to be computed as zone FGA divided by the player's total FGA
    across zones. Backcourt heaves are included in the denominator because they
    are real attempts, but they are flagged so you can exclude them if you'd
    rather the shares sum over half-court shots only.
    """
    frames: list[pd.DataFrame] = []

    for name, pid in player_ids.items():
        for season in SEASONS:
            sets = fetch(
                PlayerDashboardByShootingSplits,
                f"shootingsplits_{pid}_{season}",
                player_id=pid,
                season=season,
                measure_type_detailed="Base",
                per_mode_detailed="Totals",
                season_type_playoffs="Regular Season",
            )
            area = sets.get("ShotAreaPlayerDashboard", pd.DataFrame())
            if area.empty:
                warn(f"{name} {season}: ShotAreaPlayerDashboard empty (did not play?)")
                continue

            keep = require_columns(
                area,
                ["GROUP_VALUE", "FGM", "FGA", "FG_PCT", "FG3M", "FG3A",
                 "FG3_PCT", "EFG_PCT"],
                f"ShotAreaPlayerDashboard/{name}/{season}",
            )
            zones = area[keep].copy()
            zones = zones.rename(
                columns={
                    "GROUP_VALUE": "zone",
                    "FGM": "makes",
                    "FGA": "attempts",
                    "FG_PCT": "fg_pct",
                    "EFG_PCT": "efg_pct",
                }
            )
            zones["player_id"] = pid
            zones["player_name"] = name
            zones["season"] = season

            total_fga = zones["attempts"].sum()
            zones["freq_pct"] = (
                (zones["attempts"] / total_fga).round(4) if total_fga else 0.0
            )
            zones["total_fga"] = total_fga
            zones["is_paint"] = zones["zone"].isin(PAINT_ZONES)
            zones["is_three"] = zones["zone"].isin(THREE_ZONES)
            zones["is_backcourt"] = zones["zone"].eq("Backcourt")

            unknown = set(zones["zone"]) - set(SHOT_ZONES)
            if unknown:
                warn(f"{name} {season}: unrecognised shot zone label(s) {unknown}")

            frames.append(zones)

    if not frames:
        warn("shot zones: no data pulled at all")
        return pd.DataFrame()

    out = pd.concat(frames, ignore_index=True)
    ordered = [
        "player_id", "player_name", "season", "zone", "attempts", "makes",
        "fg_pct", "efg_pct", "freq_pct", "total_fga",
        "is_paint", "is_three", "is_backcourt",
    ]
    ordered = [c for c in ordered if c in out.columns]
    return out[ordered].sort_values(["player_name", "season", "zone"])


# ---------------------------------------------------------------------------
# Step 4 — team context, league-wide
# ---------------------------------------------------------------------------
def pull_team_context() -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Build the league-wide team table, then derive Boston's rows from it.

    The paint-attempt ranking is computed here across all 30 teams rather than
    taken on faith, which is what turns "the Celtics have been bottom-5 in paint
    attempts" from an assumption in the write-up into a claim the data either
    supports or refuses.
    """
    frames: list[pd.DataFrame] = []

    for season in SEASONS:
        adv = fetch(
            LeagueDashTeamStats,
            f"leaguedashteamstats_advanced_{season}",
            season=season,
            measure_type_detailed_defense="Advanced",
            per_mode_detailed="Totals",
            season_type_all_star="Regular Season",
        )["LeagueDashTeamStats"]

        base = fetch(
            LeagueDashTeamStats,
            f"leaguedashteamstats_base_{season}",
            season=season,
            measure_type_detailed_defense="Base",
            per_mode_detailed="Totals",
            season_type_all_star="Regular Season",
        )["LeagueDashTeamStats"]

        loc = fetch(
            LeagueDashTeamShotLocations,
            f"leaguedashteamshotlocations_{season}",
            season=season,
            distance_range="By Zone",
            measure_type_simple="Base",
            per_mode_detailed="Totals",
            season_type_all_star="Regular Season",
        )["ShotLocations"]

        adv_cols = require_columns(
            adv,
            ["TEAM_ID", "TEAM_NAME", "GP", "W", "L", "PACE", "OFF_RATING",
             "DEF_RATING", "NET_RATING", "AST_PCT", "AST_RATIO", "TM_TOV_PCT",
             "EFG_PCT", "TS_PCT"],
            "LeagueDashTeamStats/Advanced",
        )
        base_cols = require_columns(
            base,
            ["TEAM_ID", "FGA", "FGM", "FG3A", "FG3M", "FTA", "AST", "PTS"],
            "LeagueDashTeamStats/Base",
        )

        team = adv[adv_cols].merge(base[base_cols], on="TEAM_ID", how="left")

        # LeagueDashTeamShotLocations arrives with a two-tier header that
        # nba_config.flatten_columns has already collapsed into e.g.
        # RESTRICTED_AREA_FGA. Rebuild the zone columns from that vocabulary.
        def zone_col(zone: str, stat: str) -> str:
            name = zone.upper()
            for ch in (" ", "-", "."):
                name = name.replace(ch, "_")
            for ch in ("(", ")", "'"):
                name = name.replace(ch, "")
            while "__" in name:
                name = name.replace("__", "_")
            return f"{name}_{stat}"

        loc_keep = ["TEAM_ID"] + [
            zone_col(z, s) for z in SHOT_ZONES for s in ("FGM", "FGA", "FG_PCT")
        ]
        loc_present = require_columns(loc, loc_keep, "LeagueDashTeamShotLocations")
        team = team.merge(loc[loc_present], on="TEAM_ID", how="left")

        # Merge-integrity guard. Every league-wide rank below divides by the row
        # count, so a duplicated TEAM_ID silently inflates the denominator and
        # every "rank 27th of 30" claim in the write-up becomes wrong. Catch it
        # at the source rather than discovering it in Power BI.
        if len(team) != 30 or team["TEAM_ID"].duplicated().any():
            warn(
                f"team context {season}: expected 30 unique teams, got {len(team)} "
                f"rows / {team['TEAM_ID'].nunique()} unique ids - ranks unreliable"
            )

        paint_cols = [zone_col(z, "FGA") for z in PAINT_ZONES]
        paint_cols = [c for c in paint_cols if c in team.columns]
        if paint_cols:
            team["PAINT_FGA"] = team[paint_cols].sum(axis=1)
            team["PAINT_ATTEMPT_RATE"] = (team["PAINT_FGA"] / team["FGA"]).round(4)
            # Rank 1 = most paint attempts in the league that season.
            team["PAINT_FGA_RANK"] = team["PAINT_FGA"].rank(
                ascending=False, method="min"
            ).astype(int)
            team["PAINT_ATTEMPT_RATE_RANK"] = team["PAINT_ATTEMPT_RATE"].rank(
                ascending=False, method="min"
            ).astype(int)

        ra_col = zone_col("Restricted Area", "FGA")
        if ra_col in team.columns:
            team["RIM_ATTEMPT_RATE"] = (team[ra_col] / team["FGA"]).round(4)
            team["RIM_ATTEMPT_RATE_RANK"] = team["RIM_ATTEMPT_RATE"].rank(
                ascending=False, method="min"
            ).astype(int)

        mid_col = zone_col("Mid-Range", "FGA")
        if mid_col in team.columns:
            team["MIDRANGE_ATTEMPT_RATE"] = (team[mid_col] / team["FGA"]).round(4)

        if {"FG3A", "FGA"}.issubset(team.columns):
            team["THREEPA_RATE"] = (team["FG3A"] / team["FGA"]).round(4)
            team["THREEPA_RATE_RANK"] = team["THREEPA_RATE"].rank(
                ascending=False, method="min"
            ).astype(int)

        # Assist share of made field goals: a cheap, defensible proxy for ball
        # movement. Genuine passing volume would need LeagueDashPtStats with
        # pt_measure_type="Passing" — four more calls if you want it later.
        if {"AST", "FGM"}.issubset(team.columns):
            team["AST_PER_FGM"] = (team["AST"] / team["FGM"]).round(4)
            team["AST_PER_FGM_RANK"] = team["AST_PER_FGM"].rank(
                ascending=False, method="min"
            ).astype(int)

        for col in ("PACE", "OFF_RATING", "NET_RATING"):
            if col in team.columns:
                team[f"{col}_RANK"] = team[col].rank(
                    ascending=False, method="min"
                ).astype(int)
        if "DEF_RATING" in team.columns:
            team["DEF_RATING_RANK"] = team["DEF_RATING"].rank(
                ascending=True, method="min"
            ).astype(int)

        team["SEASON"] = season
        team["LEAGUE_TEAMS"] = len(team)
        frames.append(team)

    league = pd.concat(frames, ignore_index=True)
    league.columns = [c.lower() for c in league.columns]

    celtics_id = EXPECTED_TEAM_IDS["Boston Celtics"]
    celtics = league[league["team_id"] == celtics_id].copy()

    schema_cols = [
        "season", "team_id", "team_name", "pace", "off_rating", "def_rating",
        "net_rating", "paint_fga", "paint_attempt_rate", "paint_fga_rank",
        "paint_attempt_rate_rank", "rim_attempt_rate", "rim_attempt_rate_rank",
        "midrange_attempt_rate", "threepa_rate", "threepa_rate_rank",
        "ast_per_fgm", "ast_per_fgm_rank", "league_teams",
    ]
    schema_cols = [c for c in schema_cols if c in celtics.columns]
    celtics_out = celtics[schema_cols].sort_values("season")

    # Surface the bottom-5 paint claim in the log so it is checked on every run.
    if "paint_fga_rank" in celtics_out.columns:
        for _, row in celtics_out.iterrows():
            rank, n = int(row["paint_fga_rank"]), int(row.get("league_teams", 30))
            verdict = "bottom-5" if rank >= n - 4 else "NOT bottom-5"
            log.info(
                "claim check %s Celtics paint-FGA rank %d/%d -> %s",
                row["season"], rank, n, verdict,
            )

    return league, celtics_out


# ---------------------------------------------------------------------------
def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--refresh", action="store_true", help="ignore the cache and re-download"
    )
    parser.add_argument(
        "--allow-synthetic",
        action="store_true",
        help="permit running against make_fixtures.py output (offline test only)",
    )
    args = parser.parse_args()

    global SYNTHETIC_OK
    SYNTHETIC_OK = args.allow_synthetic

    if args.refresh:
        import nba_config

        _orig = nba_config.fetch

        def _forced(cls, key, **kw):  # noqa: ANN001
            return _orig(cls, key, refresh=True, **kw)

        nba_config.fetch = _forced
        globals()["fetch"] = _forced

    started = dt.datetime.now()
    log.info("=" * 70)
    log.info("Brown / George trade-impact pull  |  seasons: %s", ", ".join(SEASONS))
    log.info("=" * 70)

    # Refuse to run on top of the synthetic test fixtures. Every cache hit would
    # look identical in the log, and fake numbers would flow all the way into
    # the dashboard and the write-up without ever touching stats.nba.com.
    fixture_marker = CACHE_DIR / "_SYNTHETIC_FIXTURES"
    if fixture_marker.exists() and not SYNTHETIC_OK:
        raise SystemExit(
            f"\nRefusing to run: {CACHE_DIR} holds synthetic test fixtures.\n"
            f"Delete the directory for a real pull:\n"
            f"    rm -rf {CACHE_DIR}\n"
            f"Or pass --allow-synthetic to deliberately exercise the "
            f"transform logic offline.\n"
        )
    if fixture_marker.exists():
        warn("RUNNING ON SYNTHETIC FIXTURES - output numbers are fake")

    player_ids = resolve_ids()

    season_stats, league_players = pull_player_seasons(player_ids)
    onoff = pull_onoff(season_stats, player_ids)
    zones = pull_shot_zones(player_ids)
    team_league, celtics = pull_team_context()

    players_tbl = (
        season_stats.groupby(["player_id", "player_name"], as_index=False)
        .agg(
            seasons_covered=("season", "nunique"),
            teams=("team_abbreviation", lambda s: "|".join(sorted(set(s)))),
            first_season=("season", "min"),
            last_season=("season", "max"),
        )
    )

    write_csv(players_tbl, "players")
    write_csv(season_stats, "player_season_stats")
    write_csv(onoff, "onoff_splits")
    write_csv(zones, "shot_zone_profile")
    write_csv(team_league, "team_season_context")
    write_csv(celtics, "celtics_team_context")
    write_csv(league_players, "league_player_advanced")

    manifest = {
        "generated_at": started.isoformat(timespec="seconds"),
        "finished_at": dt.datetime.now().isoformat(timespec="seconds"),
        "elapsed_seconds": round((dt.datetime.now() - started).total_seconds(), 1),
        "seasons": SEASONS,
        "player_ids": player_ids,
        "api_calls_made": THROTTLE.calls,
        "row_counts": {
            "players": len(players_tbl),
            "player_season_stats": len(season_stats),
            "onoff_splits": len(onoff),
            "shot_zone_profile": len(zones),
            "team_season_context": len(team_league),
            "celtics_team_context": len(celtics),
            "league_player_advanced": len(league_players),
        },
        "warnings": WARNINGS,
    }
    (CSV_DIR / "_pull_manifest.json").write_text(json.dumps(manifest, indent=2))

    log.info("=" * 70)
    log.info("Done in %.1fs, %d API calls.", manifest["elapsed_seconds"], THROTTLE.calls)
    if WARNINGS:
        log.info("%d warning(s) recorded - see _pull_manifest.json", len(WARNINGS))
    log.info("CSVs written to %s", CSV_DIR)


if __name__ == "__main__":
    main()
