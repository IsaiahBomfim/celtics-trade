# Brown / George Trade Impact

A data pipeline + dashboard I built to check whether Boston's July 2026 trade of
Jaylen Brown to Philadelphia (for Paul George and four draft picks) actually
makes sense, using real stats instead of takes.

Pulls four seasons (2022-23 through 2025-26) of real NBA stats via `nba_api`
into SQLite, then a 3-page Power BI report comparing the two players and
projecting how Boston's shot mix shifts with George replacing Brown.

## How it works

1. `scripts/pull_nba_data.py` pulls player, team, and shot-location data for
   both players plus league-wide context from stats.nba.com.
2. `scripts/load_sqlite.py` loads all of it into `data/nba_trade.db`, along
   with a hand-sourced `cap_context` table for the actual cap and trade
   numbers (picks, salaries, cap flexibility).
3. `powerbi/trade_project.pbix` is the dashboard: a player-impact page, a
   Boston-context page (including checking the "bottom-5 in paint attempts"
   claim against real data), and a projection page modeling Boston's shot mix
   if George's shooting tendencies replace Brown's — plus my actual take on
   whether the trade was good for Boston.

## Running it

```bash
pip install "nba_api>=1.11.4" pandas
python scripts/pull_nba_data.py
python scripts/load_sqlite.py
```

Run this on your own machine — stats.nba.com blocks cloud/datacenter IPs.
Re-running the pull is free (payloads are cached); use `--refresh` to force a
re-download.

## What I found

Boston's paint-attempt rank really does come back bottom-5 in the seasons I
pulled — the script checks this every run instead of just assuming the brief
is right. George's on/off net rating has been positive every season I have
data for; Brown's has been negative, though I'm treating that carefully since
on/off swing mostly measures team quality, not just the player (I track
percentile-within-team alongside the raw number for a fairer comparison). The
trade gets Boston real cap flexibility going forward ($69M-$126M depending on
scenario) but leans the roster further into perimeter shooting when its
actual weak spot has been getting to the rim.

The full case for the trade and the counter-case are both laid out on Page 3
of the dashboard.

---

Built with Python, SQLite, and Power BI. Verified against `nba_api 1.11.4`.
