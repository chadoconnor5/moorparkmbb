# CLAUDE.md

Moorpark men's basketball analytics: a public leaderboard of every California community college team (KenPom /
Torvik / EvanMiya style), Moorpark's possession tracker and practice tracker (iPad), and opponent scouting reports.

## Read first
- docs/SECURITY.md: what must never happen (above all: never get the user blocked by the state stats site; no
  scraping from the cloud). docs/PRODUCT.md: how the user wants things done. docs/DESIGN.md: how things look.
- "Neural Network - Codex Optimized/PIPELINE_NOTES.md": the full reference (every script, format and past fix).
  Search it; add a dated entry when a format, rule or workflow changes. OPTIMIZATION_NOTES.md (same folder) before
  changing the leaderboard build.

## Where things are
- Site (GitHub Pages, repo root, public): index.html + season_data/ (leaderboard), hof.html, poss/ (possession
  tracker: index.html, ratings.json, teams/, rosters.json, reports/), tracker/ (practice tracker; two identical copies,
  see PIPELINE_NOTES "Practice Tracker").
- Pipeline: "Neural Network - Codex Optimized/" (run scripts from there; Python imports need PYTHONPATH=.).
- Schedules: "2026-27 Teams Schedules/<Conf>/<Team>/schedule.json" is what the stats, the tracker and the reports
  read; "2026-27 Schedule Screenshots/<Conf>/<Team>/schedule.json" is the typed-in copy. Change both.
- Box scores: "2026-27 Teams Schedules/<Conf>/<Team>/<YYYYMMDD_opp>/<same>.json", one copy per member team.
- Rosters: "2026-27 Rosters/<Conf>/<Team>/roster.json". Tournament opponents for the tracker: tracker_teams.txt.
- Scrape ledger: scrape_state/<season>/ledger.json (status per game: COMPLETE / PARTIAL / NO_BOX).

## Building and checking
- Rebuild from disk (no site requests): `python scrape.py rebuild` (stats, ratings, leaderboard, tracker files,
  reports; then commits and pushes). A merged PR is rebuilt by .github/workflows/rebuild.yml.
- Before any PR that changes the site, the tracker, the reports or the pipeline: the verify skill
  (.claude/skills/verify): build, `node tools/verify/smoke.js`, report check, /code-review.
- Generated outputs are never committed by hand: revert index.html, season_data/, poss/ratings.json, poss/teams/,
  poss/reports/, hof.html, daily_ranks/, internal_data/ build files and scouting_reports/ PDFs before committing
  (never delete season_data/splits_*.js). Commit source, docs and hand-entered data (schedules, rosters, box fixes).
- Every possession tracker change raises its VERSION.

## Merging
- A PR that passed verify may be merged without asking, then the user gets the result. Ask first for anything that
  touches scraping (scrape*.py fetching or pacing), stored game data edited by hand (box scores, the ledger), or how
  the tracker scores or saves a game. Schedules and rosters the user sent are fine to merge after verify.
