-- schema.sql — SQLite schema for the Brown/George trade-impact project.
--
-- Design notes:
--   * Grain is stated on every table. Getting the grain wrong is the single
--     most common way a Power BI model starts double-counting.
--   * season is stored as the NBA's own '2025-26' string so it joins straight
--     to the API output; season_start_year is carried alongside as an integer
--     because Power BI cannot sort '2022-23' chronologically on its own.
--   * Booleans are INTEGER 0/1 (SQLite has no BOOLEAN type).

PRAGMA foreign_keys = ON;

DROP VIEW  IF EXISTS v_player_comparison;
DROP VIEW  IF EXISTS v_shot_profile_pct;
DROP VIEW  IF EXISTS v_celtics_vs_league;
DROP TABLE IF EXISTS cap_context;
DROP TABLE IF EXISTS league_player_advanced;
DROP TABLE IF EXISTS celtics_team_context;
DROP TABLE IF EXISTS team_season_context;
DROP TABLE IF EXISTS shot_zone_profile;
DROP TABLE IF EXISTS onoff_splits;
DROP TABLE IF EXISTS player_season_stats;
DROP TABLE IF EXISTS players;

-- Grain: one row per tracked player.
CREATE TABLE players (
    player_id        INTEGER PRIMARY KEY,
    player_name      TEXT    NOT NULL,
    seasons_covered  INTEGER,
    teams            TEXT,           -- pipe-delimited abbreviations, e.g. 'LAC|PHI'
    first_season     TEXT,
    last_season      TEXT
);

-- Grain: one row per player per season.
CREATE TABLE player_season_stats (
    player_id          INTEGER NOT NULL,
    season             TEXT    NOT NULL,
    season_start_year  INTEGER,
    team_id            INTEGER,
    team_abbreviation  TEXT,
    player_name        TEXT,
    age                INTEGER,
    gp                 INTEGER,
    minutes            REAL,
    min_per_game       REAL,
    usage_pct          REAL,
    ts_pct             REAL,
    efg_pct            REAL,
    ast_pct            REAL,
    reb_pct            REAL,
    off_rating         REAL,
    def_rating         REAL,
    net_rating         REAL,
    pie                REAL,
    poss               INTEGER,
    pts                INTEGER,
    pts_per_game       REAL,
    fga                INTEGER,
    fg3a               INTEGER,
    fta                INTEGER,
    fgm                INTEGER,
    ast                INTEGER,
    tov                INTEGER,
    PRIMARY KEY (player_id, season),
    FOREIGN KEY (player_id) REFERENCES players (player_id)
);

-- Grain: one row per player per team per season.
-- Contains every player on the pulled teams, not just the two targets, because
-- the within-team percentile columns need the full roster as their population.
CREATE TABLE onoff_splits (
    player_id                 INTEGER NOT NULL,
    player_name               TEXT,
    season                    TEXT    NOT NULL,
    season_start_year         INTEGER,
    team_id                   INTEGER NOT NULL,
    gp                        INTEGER,
    on_court_min              REAL,
    off_court_min             REAL,
    min_share                 REAL,   -- share of team minutes played
    on_court_net_rtg          REAL,
    off_court_net_rtg         REAL,
    net_rtg_swing             REAL,   -- on minus off; higher is better
    on_court_ortg             REAL,
    off_court_ortg            REAL,
    ortg_swing                REAL,
    on_court_drtg             REAL,
    off_court_drtg            REAL,
    drtg_swing                REAL,   -- sign flipped so higher is better
    above_min_floor           INTEGER,
    onoff_rank_within_team    INTEGER,
    onoff_pctile_within_team  REAL,
    qualified_teammates       INTEGER,
    is_target_player          INTEGER,
    PRIMARY KEY (player_id, team_id, season)
);

-- Grain: one row per player per season per shot zone.
CREATE TABLE shot_zone_profile (
    player_id     INTEGER NOT NULL,
    player_name   TEXT,
    season        TEXT    NOT NULL,
    zone          TEXT    NOT NULL,
    attempts      INTEGER,
    makes         INTEGER,
    fg_pct        REAL,
    efg_pct       REAL,
    freq_pct      REAL,   -- zone attempts / player's total attempts
    total_fga     INTEGER,
    is_paint      INTEGER,
    is_three      INTEGER,
    is_backcourt  INTEGER,
    PRIMARY KEY (player_id, season, zone),
    FOREIGN KEY (player_id) REFERENCES players (player_id)
);

-- Grain: one row per team per season (all 30 teams).
-- Column set is wide and mirrors the pull output; it is the source for every
-- league-average reference line and every rank in the dashboard.
CREATE TABLE team_season_context (
    team_id                   INTEGER NOT NULL,
    team_name                 TEXT,
    season                    TEXT    NOT NULL,
    season_start_year         INTEGER,
    gp                        INTEGER,
    w                         INTEGER,
    l                         INTEGER,
    pace                      REAL,
    off_rating                REAL,
    def_rating                REAL,
    net_rating                REAL,
    pace_rank                 INTEGER,
    off_rating_rank           INTEGER,
    def_rating_rank           INTEGER,
    net_rating_rank           INTEGER,
    ast_pct                   REAL,
    ast_ratio                 REAL,
    ast_per_fgm               REAL,
    ast_per_fgm_rank          INTEGER,
    efg_pct                   REAL,
    ts_pct                    REAL,
    fga                       INTEGER,
    fgm                       INTEGER,
    fg3a                      INTEGER,
    fg3m                      INTEGER,
    fta                       INTEGER,
    ast                       INTEGER,
    tm_tov_pct                REAL,
    pts                       INTEGER,
    -- Per-zone team shot mix, flattened from the two-tier header that
    -- LeagueDashTeamShotLocations returns. These are what Page 3's projected
    -- shot-distribution measure blends against, so they have to survive into
    -- the database rather than being collapsed to the paint/three summaries.
    restricted_area_fgm       INTEGER,
    restricted_area_fga       INTEGER,
    restricted_area_fg_pct    REAL,
    in_the_paint_non_ra_fgm   INTEGER,
    in_the_paint_non_ra_fga   INTEGER,
    in_the_paint_non_ra_fg_pct REAL,
    mid_range_fgm             INTEGER,
    mid_range_fga             INTEGER,
    mid_range_fg_pct          REAL,
    left_corner_3_fgm         INTEGER,
    left_corner_3_fga         INTEGER,
    left_corner_3_fg_pct      REAL,
    right_corner_3_fgm        INTEGER,
    right_corner_3_fga        INTEGER,
    right_corner_3_fg_pct     REAL,
    above_the_break_3_fgm     INTEGER,
    above_the_break_3_fga     INTEGER,
    above_the_break_3_fg_pct  REAL,
    backcourt_fgm             INTEGER,
    backcourt_fga             INTEGER,
    backcourt_fg_pct          REAL,
    paint_fga                 INTEGER,
    paint_attempt_rate        REAL,
    paint_fga_rank            INTEGER,
    paint_attempt_rate_rank   INTEGER,
    rim_attempt_rate          REAL,
    rim_attempt_rate_rank     INTEGER,
    midrange_attempt_rate     REAL,
    threepa_rate              REAL,
    threepa_rate_rank         INTEGER,
    league_teams              INTEGER,
    PRIMARY KEY (team_id, season)
);

-- Grain: one row per season. Boston's slice, in the shape the project spec
-- asked for, kept as its own table so the narrative pages can bind to it
-- without filtering the league table every time.
CREATE TABLE celtics_team_context (
    season                   TEXT PRIMARY KEY,
    season_start_year        INTEGER,
    team_id                  INTEGER,
    team_name                TEXT,
    pace                     REAL,
    off_rating               REAL,
    def_rating               REAL,
    net_rating               REAL,
    paint_fga                INTEGER,
    paint_attempt_rate       REAL,
    paint_fga_rank           INTEGER,
    paint_attempt_rate_rank  INTEGER,
    rim_attempt_rate         REAL,
    rim_attempt_rate_rank    INTEGER,
    midrange_attempt_rate    REAL,
    threepa_rate             REAL,
    threepa_rate_rank        INTEGER,
    ast_per_fgm              REAL,
    ast_per_fgm_rank         INTEGER,
    league_teams             INTEGER
);

-- Grain: one row per player per season, all players.
-- Population table for percentile context (e.g. "George's usage sits in the
-- 78th percentile of rotation wings").
CREATE TABLE league_player_advanced (
    player_id          INTEGER NOT NULL,
    player_name        TEXT,
    season             TEXT    NOT NULL,
    season_start_year  INTEGER,
    team_id            INTEGER,
    team_abbreviation  TEXT,
    age                INTEGER,
    gp                 INTEGER,
    minutes            REAL,
    min_per_game       REAL,
    usage_pct          REAL,
    ts_pct             REAL,
    efg_pct            REAL,
    ast_pct            REAL,
    reb_pct            REAL,
    off_rating         REAL,
    def_rating         REAL,
    net_rating         REAL,
    pie                REAL,
    poss               INTEGER,
    pts                INTEGER,
    pts_per_game       REAL,
    fga                INTEGER,
    fg3a               INTEGER,
    fta                INTEGER,
    fgm                INTEGER,
    ast                INTEGER,
    tov                INTEGER,
    PRIMARY KEY (player_id, season)
);

-- Grain: one row per fact. Hand-sourced, because none of this exists in
-- nba_api. Every row carries its own source URL so the written takeaway can
-- cite it and a reviewer can check it.
CREATE TABLE cap_context (
    fact_key     TEXT PRIMARY KEY,
    fact_label   TEXT NOT NULL,
    value_text   TEXT,
    value_num    REAL,
    unit         TEXT,
    season       TEXT,
    confidence   TEXT,   -- 'reported' | 'estimated'
    source_name  TEXT,
    source_url   TEXT,
    notes        TEXT
);

CREATE INDEX idx_pss_season      ON player_season_stats (season);
CREATE INDEX idx_onoff_target    ON onoff_splits (is_target_player, season);
CREATE INDEX idx_onoff_team      ON onoff_splits (team_id, season);
CREATE INDEX idx_zone_player     ON shot_zone_profile (player_id, season);
CREATE INDEX idx_team_season     ON team_season_context (season);
CREATE INDEX idx_league_season   ON league_player_advanced (season, minutes);

-- ---------------------------------------------------------------------------
-- Convenience views
-- ---------------------------------------------------------------------------

-- Page 1 backing view: the two players side by side, with their on/off already
-- joined and qualified.
CREATE VIEW v_player_comparison AS
SELECT
    p.player_name,
    p.season,
    p.season_start_year,
    p.team_abbreviation,
    p.gp,
    p.minutes,
    p.min_per_game,
    p.usage_pct,
    p.ts_pct,
    p.pts_per_game,
    o.on_court_net_rtg,
    o.off_court_net_rtg,
    o.net_rtg_swing,
    o.ortg_swing,
    o.drtg_swing,
    o.min_share,
    o.onoff_pctile_within_team,
    o.qualified_teammates
FROM player_season_stats p
LEFT JOIN onoff_splits o
       ON o.player_id = p.player_id
      AND o.season    = p.season
      AND o.team_id   = p.team_id;

-- Shot profile as clean percentages, half-court only (backcourt heaves
-- excluded and shares renormalised) for the shot-mix visuals.
CREATE VIEW v_shot_profile_pct AS
SELECT
    z.player_name,
    z.season,
    z.zone,
    z.attempts,
    z.fg_pct,
    z.efg_pct,
    CAST(z.attempts AS REAL) / NULLIF(SUM(z.attempts) OVER (
        PARTITION BY z.player_id, z.season
    ), 0) AS halfcourt_freq_pct
FROM shot_zone_profile z
WHERE z.is_backcourt = 0;

-- Page 2 backing view: Boston against the league average for the same season.
CREATE VIEW v_celtics_vs_league AS
SELECT
    c.season,
    c.season_start_year,
    c.pace,                 lg.avg_pace,
    c.off_rating,           lg.avg_off_rating,
    c.def_rating,           lg.avg_def_rating,
    c.paint_attempt_rate,   lg.avg_paint_attempt_rate,
    c.threepa_rate,         lg.avg_threepa_rate,
    c.ast_per_fgm,          lg.avg_ast_per_fgm,
    c.paint_fga_rank,
    c.league_teams
FROM celtics_team_context c
JOIN (
    SELECT
        season,
        AVG(pace)               AS avg_pace,
        AVG(off_rating)         AS avg_off_rating,
        AVG(def_rating)         AS avg_def_rating,
        AVG(paint_attempt_rate) AS avg_paint_attempt_rate,
        AVG(threepa_rate)       AS avg_threepa_rate,
        AVG(ast_per_fgm)        AS avg_ast_per_fgm
    FROM team_season_context
    GROUP BY season
) lg ON lg.season = c.season;
