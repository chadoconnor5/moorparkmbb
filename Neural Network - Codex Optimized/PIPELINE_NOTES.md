# Pipeline notes (the full reference; was CLAUDE.md until 12/24/2026)

Search it (grep) for the script, file or feature you're changing; it isn't loaded into every session. Add a dated
entry here when a format, rule or workflow changes.

## MANDATORY: Read OPTIMIZATION_NOTES.md First

**Before implementing ANY change in this repository, you (any AI model, agent,
or assistant) MUST read `OPTIMIZATION_NOTES.md` in full and abide by it.**
It records how the leaderboard build pipeline is optimized (columnar data
packing, lazy-loaded season files, derived fields) and the build/caching
workflow. Changes that ignore it can silently regress page size, break the
season lazy-loader, or corrupt the packed data format. If your change alters
the build pipeline, data formats, or workflows, update OPTIMIZATION_NOTES.md
in the same change.

## Project Overview
This repository contains a pipeline for scraping, aggregating, and analyzing California Community College men's basketball statistics. The workflow is:

1. Scrape schedules and box scores from CCCMBCA
2. Aggregate season and player stats
3. Compute advanced analytics

## Setup Instructions
- Requires Python 3.8+
- Recommended: Create a virtual environment
- Install dependencies (if any requirements.txt or pip install needed)

## Main Scripts & Commands
- In-season daily scraping: `scrape.py` (master schedule, nightly composite
  scrape, missing-box-score ledger in `scrape_state/<season>/`). Full command
  list in "Terminal Commands README.md". Keep it low-traffic: one request at a
  time, never fetch a box score that's already COMPLETE.
  python3 scrape.py master      # once, when schedules post
  python3 scrape.py master --from-typed   # instead: from the typed-in schedules (no requests; the site blocks team pages)
  python3 scrape.py nightly     # every night, that night's games only; then rebuilds stats, the leaderboard (ratings + team files)
                                # and the tracker's scouting reports for the teams that played (--no-rebuild skips),
                                # then commits and pushes it all (--no-push skips; a pull conflict stops before the push)
  python3 scrape.py status      # what's missing (no network)
  python3 scrape.py rebuild     # stats, ratings, lineups, WAB/BPM, leaderboard, reports from disk, then push (no site requests)
  python3 scrape.py missing     # re-check older games missing stats (only when asked; --team/--conference/--date/--to)
                                # games from the last 10 days first (teams post recent games late), then least recently
                                # checked; an older game checked 10+ times waits 3 days between checks (--date/--team runs check it)
- Opponent-adjust the trackers' lineups (game tracker Season page, or possession tracker
  Lineups -> Season -> Lineup file); ratings AND four factors, the four factors against
  each opponent's opponent-adjusted factors (adj_ff, from update_advanced_analytics.py):
  python3 adjust_lineups.py <lineup file>   # -> internal_data/moorpark_lineups_adj.json
- Publish the team ratings the possession tracker re-adjusts every game against (runs automatically at the
  end of generate_leaderboard.py and in run_pipeline.py). The tracker only carries ccc_config.TRACKER_SEASON (2026-27):
  until that season has ratings, everything it publishes is empty (no last-season numbers, Moorpark included):
  python3 export_ratings.py                 # -> ../poss/ratings.json + ../poss/teams/<team>.json (season and player
                                            #    stats for Moorpark's schedule + tracker_teams.txt, potential opponents
                                            #    like a tournament field: one team per line, short names ok)
                                            #    Team files also carry composite role-label scores (COMPOSITES),
                                            #    blending Synergy shot data from internal_data/synergy_players_*.json
- Opponent scouting report, the standard (the Ventura report's layout and detail) for any team; never overwrites a
  report (an existing name gets _v2, _v3...). Built from a team's first game: what there isn't data for yet shows "—"
  (the game / key / rotation counts are printed as notes, never a reason to skip); it refuses only a missing section or
  coaching / film / hedge language:
  python3 generate_opponent_report.py "Irvine Valley"   # -> scouting_reports/irvine_valley_scouting_report_2025_26_pre_synergy.pdf
                                                        #    (_synergy.pdf once internal_data/synergy_team_irvine_valley_2025_26.json
                                                        #    and synergy_players_irvine_valley_2025_26.json are added)
  python3 generate_opponent_report.py --all --out-dir <dir>   # every team (a check that the standard holds statewide)
  python3 generate_opponent_report.py --latest                # the tracker's copies: every team it has files for, one
                                                              #    current PDF each in ../poss/reports/ (replaced each time)
                                                              #    + index.json; scrape.py runs it with --only <teams that played>
- Schedules typed in from CCCMBCA screenshots (while cccmbca.org can't be scraped): one folder per team,
  `2026-27 Schedule Screenshots/<Conference>/<Team>/` (month PNGs + schedule.json in scrape_team.py's game format).
  Partial schedules for every other team from those (mirrored games), plus cross-checks between typed-in teams:
  python3 assemble_schedules.py            # -> <Team>/schedule_from_opponents.json + assembled_schedules_report.txt
  python3 build_preseason.py               # new season: every team starts at last season's ORtg/DRtg/net (+ tempo);
                                           #   SOS/NCSOS/Opp ORtg/DRtg 0.0 until it plays. Teams
                                           #   with games are left to update_advanced_analytics.py (prior fades in)
- Rosters typed in from the teams' roster pages: `2026-27 Rosters/<Conference>/<Team>/roster.json` (+ screenshot;
  height_adjustments.json for teams that list heights high). season_rosters.py loads them for the leaderboard (Team
  Stats shows a team's roster until its first game) and export_ratings.py (-> ../poss/rosters.json; the tracker fills
  opponent rosters from it, never replacing what was typed on the iPad). ccc_config.NO_TEAM lists members with no
  team in a season (Alameda 2026-27): no preseason rating, off that season's leaderboard.
- Team pages list each team's whole season schedule from the typed-in schedule.json files (load_season_schedules,
  embedded as SEASON_SCHEDULES); played games take their results from game_ratings.
- FanMatch shows a neutral-site game's location as "Host (N)" (neutral_host() reads the host from the schedule
  note's "@ ..."); team schedules keep Home / Away / Neutral.
- Bracket tournaments: `2026-27 Schedule Screenshots/brackets.json` (brackets.py). Opening-round games name the teams;
  later games reference them (W:G1 / L:G1). FanMatch lists each later game once ("Winner A/B vs Winner C/D",
  filled in as results come in). TBA games of tournaments
  without a bracket entered show once per game (the TBA teams at a site paired up), not once per team.
- The site refuses Python/curl requests (403) but not a browser: after a 403 scrape.py reads pages through the
  installed Chrome (Playwright, `pip install playwright`, no browser download; `--browser` from the start). A Chrome
  window opens minimized during the run. Gentle by design: 25-45s between pages, 40 pages a run at most, text only
  (no images/fonts/video), and the run stops at the first refusal, rate limit or bot check (never retries).
- Players' class, every season: python3 scrape_old_season.py --season 2017-18 --max 110 (one season's team pages in one
  run, same pacing; then push internal_data/old_seasons). hall_of_fame.is_fr takes the site's class (Freshman / Sophomore)
  from those pages (parse_old_season.players "yr") and guesses from earlier seasons only for players not listed.
- Old seasons (before 2017-18), one page per team: python3 scrape_old_season.py --season 2016-17 (the team list page once,
  then each team's stats page -> internal_data/old_seasons/<season>/<slug>.html + .json; 30 a run, Fetcher pacing, stops at
  the first refusal / rate-limit page, resumes). Each page: every player's season line with his class (Fr/So), the
  conference split and the team's game-by-game team stats (both sides); no individual box scores. scrape_old_team.py
  reads one team page (--view gamelog etc.) as a test. parse_old_season.py turns the team pages into players (with
  class), team game logs and ratings (work in progress). scrape_old_boxes.py reads the box scores the team pages link
  (30 a run, resumes, stops at the first refusal / 3 unreadable pages) -> boxes/<id>.json in parse_boxscore's format.
  A team page the site doesn't have that season (404) is skipped, not a stop: <slug>.nopage marks it, never asked for
  again (2015-16 Compton: no page that season; its games come from its opponents' pages).
  EC-Compton Center (El Camino College Compton Center, slug eccomptoncenter) is Compton (parse_old_season.SLUG_NAME,
  generate_team_stats.TEAM_ALIASES).
  --conf <batch> (CONF_SLUGS: wsc-north, wsc-south, wsc-east (2016-19), orange-empire, pcac, south-coast-south, south-coast-north,
  inland-empire, coast-north, big-eight, coast-south, bay-valley, central-valley, golden-valley; today's conferences by
  the 2016-17 team pages, a batch to scrape; plus foothill = 2015-16's Foothill Conference (SBVC, Chaffey, Rio Hondo,
  Victor Valley, Barstow, Desert) and Mt. San Jacinto in pcac (2015-16 PCAC North)) fetches that batch's missing team pages first, up to --max 220 a run.
  A box score page that comes back as the site's empty shell is read again on the same page after 4 s and 8 s (the
  nightly's handling, no new request); still empty: kept in boxes/unreadable/ and tried again next run; empty a second
  time: boxes/<id>.json = {"empty": true} (no stats posted, never fetched again; readers skip it). One side posted, the
  other never: saved as posted with "partial" (decade-old games: move on). As a last
  resort: open the game on the site, select all, copy, paste into a .txt file,
  then python3 import_pasted_box.py <id> <file.txt> (checks each side's points against the score; 11/30: 20161125_a119
  Cuesta vs Barstow).
- 2016-17 on the site (12/2/2026): every conference scraped (1,319 box scores, 92 team pages), then
  python3 parse_old_season.py --season 2016-17 (season.json) and python3 build_old_season_folders.py --season 2016-17
  -> `2016-17 Teams Schedules/<conference>/<Team>/` (schedule.json from each team page's game log + its box scores, the
  team's 2017-18 folder; conference games = same 2017-18 conference, home / away, Dec 18 - Feb, at most two a pair:
  checked against each team page's conference split, 76 of 92 exact, the rest one off). Then the usual
  generate_team_stats / update_advanced_analytics / calculate_wab / compute_wab_sim / compute_ccc_bpm /
  compute_positions_from_boxscore with --season 2016-17. 2016-17's conferences = 2017-18's (SEASON_CONF_MOVES). The
  leaderboard has a "17" season (key '1617'); 2017-18 is now rated with 2016-17 as its prior (PRIOR_CHAIN), Coach of
  the Year / Freshman / Most Improved for 2017-18 use 2016-17, records and the Hall count 2016-17 on.
- Box score screenshots read on the PC (no site, no AI): `2026-27 Box Score Screenshots/<Month>/<MMDD>/<Team MMDD>.png`,
  one per team box (images stay out of git; the folders are kept). python3 read_screenshots.py [--date 1031] reads them
  with the tracker's Tesseract in Chrome, checks points/rebounds/TOTALS/minutes, writes a CSV beside each (edit it to
  correct; it is used over the image), saves a game once its member sides pass, CHECK.txt lists saved / to fix. Folders
  are never renamed: screenshots come in through the night or days later; each run reads only what's new (any date). scrape.py nightly/day/missing runs it first. SCRAPE COMMANDS.txt: the copy-paste list.
- Play-by-play: on the box score page scrape.py already fetches (no extra request). play_by_play.py reads it and
  scrape.save_box writes it once per game to `2026-27 Play by Play/<YYYYMMDD>_<visitor>_at_<home>.json` (each play:
  period, clock, team, player LAST,FIRST, action, score after; points by half). Kept out of the team folders (the box
  score readers take every .json there). Games from screenshots have no play-by-play.
- Positions (compute_positions_from_boxscore.py, the hoop-explorer LDA trained on 2025-26 heights): every season
  in SEASONS, or --season S. The height touch-up uses the article's lower-half D1 heights with PF and C 1" lower
  (JUCO_SHIFT, 11/16: CCC bigs are shorter; 22 2026-27 players moved, e.g. 6'4" Elliot Conley WG -> PF/C). The rebuild (scrape.py) runs it for the current season every night before the
  leaderboard, so a player gets his position once he has MIN_GAMES (5) games and MIN_FGA (5) shots; 2026-27 heights
  for the touch-up come from the typed-in rosters (generate_leaderboard._load_player_heights). Needs scikit-learn
  (the rebuild carries on without it).
- Moorpark's possession tracker matched to the state play-by-play (film review): python3 match_tracker_pbp.py
  internal_data/tracker/<season export>.json (tracker Games -> Export season) -> internal_data/tracker_pbp/<date>_<opp>.json
  (each tracker play with the play-by-play's player, clock, score, assist / steal and the tracker's five) and CHECK.md:
  plays only one side has, same moment logged differently, a credited Moorpark player not in the tracker's five, half
  points. Lined up half by half on shots, FTs, rebounds and turnovers (a tracker steal = the other side's turnover).
  Film decides: internal_data/tracker_pbp/fixes/<date>_<opp>.json {"fix": [{"id": ..., "player": ..., "k": ...}]}.
  11/30: 91-97% of tracker plays matched over the 6 games.
- Every team's lineups from the play-by-play: python3 compute_pbp_lineups.py [--season S] (the nightly runs it) ->
  internal_data/pbp_lineups/<season>/<team>.json: five-man units per game from the substitutions (each later period's
  five from who shows up first; half-logged subs repaired from what players do next), possessions FGA-OREB+TO+.475FTA,
  leverage High/Med/Low/Clutch and garbage time as the possession tracker grades them, then adjust_lineups.adjust (the
  tracker lineups' opponent adjustment). Scorekeepers log subs loosely, so the five is repaired from what players do;
  only stretches that needed no repair count (a stretch between two of a team's logged subs with a repair in it is
  left out of that team's units; each game records its "clean" share). A game is dropped only if names don't match
  the box score or over 25% of plays lack five on the floor. Box-score minutes (whole game, each half) are notes, not
  a reason to drop: box scores are sometimes wrong (10/29 Marin: two players' minutes swapped). The site writes some
  names out of order ("SILVA,CAIO DA", "JR,KEIAN WILLIAMS"): play_by_play splits at the play, fix_plays repairs saved
  files as they are read, and names match the box score by all their words. The leaderboard puts each
  team's in season_data/lineups_2627_<team>.js (lazy) with PBP_LU in the page; the team page shows Lineups -> for every
  team that has them (leaderboard_tracker_lineups.js: renderPbpLineups, shared table __luTable, leverage buttons).
  Moorpark's lineups stay off the leaderboard (generate_leaderboard.LINEUPS_HIDDEN, 11/18): no play-by-play lineup file,
  no MOORPARK_LINEUPS data (2025-26 tracker lineups), no Lineups link; they live in the trackers only.
- Game attributes (Misc tabs, build_storylines): 2026-27 only, from the play-by-play (KenPom's, the teams assumed
  equal; _sl_wp): Excitement (win probability's total movement), Tension (how close it stayed to 50%), Dominance
  (the winner's time-weighted lead), Min WP, Max Deficit, Window (largest lead + deficit); games without
  play-by-play aren't in those lists. Upsets count from game one (both teams rated from last season). Past seasons
  keep their tabs and formulas as they were (no new tabs).
- Misc -> Kills (2026-27, pbp_runs.py, RUNS_DATA in the page, slRenderRuns): per team over its games with play-by-play,
  kill shots (10-0 runs, one per run, across halftime) for / allowed and kills (three straight defensive stops: opponent
  possessions without a point; restarts after each kill and each half) for / allowed, per game, and Stop%. A possession
  is a stretch of the same team's shots / free throws / turnovers / offensive rebounds. python3 pbp_runs.py prints it.
  Games with no play-by-play can use a Synergy play log pasted in by hand: internal_data/synergy_logs/<season>/
  <YYYYMMDD>_<visitor>_at_<home>.json ({"date", "left", "right", "log", "aliases"}; "left" = the team whose score the log
  lists first; aliases name Synergy's "Unknown Player" when the log doesn't). pbp_runs.synergy_plays reads it (players
  placed by the game's box score: word prefixes, else last name + first initial, else the side whose box is empty).
  The log has no clock, so it feeds only this table (not the win-probability chart, ranks or lineups). 11/17: 10/31
  Santa Monica-Victor Valley, 11/7 Columbia-Las Positas, 11/13 Orange Coast-San Diego Miramar, 11/13 Citrus-Allan Hancock. 12/8: 12/4 San Francisco at Santa Rosa (76-64; Santa Rosa's points match its box player by player). 11/18: 11/10 Saddleback at San Diego Miramar
  (Synergy's running score drops Dorn's and-one three; the log went to OT, 65-65: both box copies got "game_minutes": 45
  and "ot_source", 75-73 in one overtime). 11/4 Bakersfield at Reedley (Synergy's log ends 65-62: Chambers made both
  free throws for Reedley 60-59, by film, and Clark's box-score free throw was placed by hand just before them). 11/7 LA Trade Tech at San Jose (two makes
  missing their Shot line added by hand; aliases: Kalei Yoakunan = Patrick Ramos, Unknown Player = Amadou Barry). 11/9 Redwoods at Cuesta. 11/5 Cosumnes River at Columbia (checked on film:
  two unlogged layups added, a free throw corrected). 11/5 Feather River at San Jose (log and film stop at 78-76, film-checked;
  Sandy's layup added; the last 10 points aren't available). Logs that don't add up yet wait in internal_data/synergy_logs/pending/
  (not read) until settled.
- Individual Stats DD / TD columns (attach_doubles): double-doubles / triple-doubles per player-season, 10+ in two /
  three of points, rebounds, assists, steals, blocks, counted from the season's box scores (name + team). Full-season
  scope only (other scopes show —).
- Misc -> Records (record_book.py, rbInit / rbRender): Statewide or one team, All-time (2017-18 on) or one season,
  eight groups: Individual single game / season / season per game / career / career per game (career: all-time only),
  Team single game / season / season per game. Every basic box-score stat (PTS, FGM, FGA, 3PM, 3PA, FTM, FTA, OREB, DREB,
  REB, AST, STL, BLK, TO, PF) and minutes (fouls: no single-game or team lists (SKIP_CATS), a player's season / career fouls kept; turnovers and fouls are listed,
  never a record tag or a "New records" entry: their lists carry a red DUBIOUS label (Misc -> Records and the Hall's
  Records), and a school / state turnover-record game shows as a red ROUGH NIGHT line on plaques, Best Seasons and jersey
  cards (hall_of_fame BAD, RAW.bad); single game: minutes 41+ only
  (IG_MIN_FLOOR: a full 40 is standard)) (individual only, from sides whose minutes were kept: 150-300 in all, not all 1s,
  not an even split; a line never past the game's length; season / career minutes and per game over those games, G =
  how many), FG% / 3P% / FT% for seasons and careers, team wins, win %, points allowed, margin. Columns: stat, player, team (statewide), opponent and date (games) or season / games. Top 10,
  every tie at the cut listed (to 25); this season's entries highlighted in the all-time view. Season = summed box-score
  games; per game needs half the team's games and 10+ (all-time) or a pro-rated bar in the season's own list; career
  per game 20+; percentages FG% 150 / 3P% 60 / FT% 60 a season (pro-rated), 250 / 100 / 100 a career. Players match by
  team + exact name (Dayvon Gates, Mt. SAC, and Dayvion Gates, Canyons, are two players); a player spelt two ways is merged
  by NAME_FIX (Jamaal Unuakalu / Jamal Unuakhalu -> Jamaal Unuakhalu, Moorpark); a career
  past 108 games or 3 seasons is a shared name (left out; 72 until 12/3/2026, which cut real 3-season careers). Team folders under two conferences count once; old names follow
  the school (TEAM_RENAME); box lines past SANE / SANE_TEAM are typos, and so is more assists than his teammates' made shots (1/6/2017 Eliot
  Harris, 20 of Chabot's 15 makes); a side with a typo line sets no team record that game (1/20/2017 Chabot's 60 defensive
  rebounds counted Harris's 40); a side's 220+ minutes in a game won by 16+ (OT_MAX_MARGIN) aren't kept (1/6/2017
  Southwestern 52-54 minutes in a 24-point loss). Files: season_data/records_state.js and
  records_<team slug>.js (all-time + past seasons, change only when a record falls) + records_*_cur.js (the current
  season, rewritten nightly); ~40 MB in all, ~400 KB a team, loaded when picked. Team turnovers / fouls in a season are the FEWEST per game (LOW_TEAM; no season totals), over games whose box
  recorded them, 90%+ of the team's games. Only games against CCCAA teams count (resolve_opponent; a non-member game, e.g. 11/12/2022 Moorpark 142 Cal
  Miramar 60, is out of every list and sum). Rebuilt every build (~25 s).
  New records (record_book.recent -> RECENT_RECORDS in the page, ~10 KB): this season's single games that set or tied a
  school record or made the state's all-time top 10 (individual and team; turnovers / fouls left out). Shown as a "New
  records · last 14 days" box at the top of the Records tab, a Records box under Line o' the Night on FanMatch (only on a
  night with one) and a box under the two teams' tables in the box score.
  Possession tracker RECORD WATCH (recordBanner): a banner at the top of the Live screen when either team is within
  REC_NEAR of, ties or breaks its school's or the state's single-game team record (points, FGM, 3PM, FTM, OREB, DREB, REB,
  AST, STL, BLK, margin); the records ride in each team file's "records" (export_ratings.team_records, from the
  Records files).
  A mark shared with another game says so (12/12/2026, RECENT row's 9th field "tied"): "Tied Moorpark record", "TIED STATE
  RECORD", "tied state #4 all-time" (12/10 Eric Kubel's 8 threes tie Andreolli, Nawabi and Cotton).

- Hall of Fame (its own sidebar entry under Miscellaneous, btn-hof / openHof: the Misc view's hidden 'hof' tab, not in
  the Misc tab list; hall_of_fame.py -> ../season_data/hof.js; the page is ../hof.html, edited by hand, shown in a
  frame that sizes itself, hofInit). It takes the whole page but the sidebar (body.hof-on hides the season row, the
  Misc tab list and the title; the sidebar's Miscellaneous goes back to Dominance). In: first-team All-State,
  career over (not on a 2026-27 roster / box at that school), resume score RESUME_CUT (43.2: the top 2% through
  2025-26) or better and a top-25% scoring season (FLOOR_PPG 10.4) unless a role-player Hall of Famer (defensive / sixth-man /
  Player of the Year award, Gold+ Glue Guy or Rim Protector, Defensive Anchor, state title / Final Four); automatically as a
  Region Player of the Year, a two-time first-team All-State or a top-1% scorer (SCORER_PPG 19.8+); badges don't decide it. Unlocked 12/2/2026 (LOCKED = False: the rule alone decides each build, so a player who no longer qualifies is
  removed; hall_of_fame.json lists the current inductees with their first date; it still keeps a two-school career joined).
  12/2 with 2016-17 in: 150 (12 out with no first-team All-State any more, 2 in: Amound Anderson II, Elishja Duplechan). Impact for players without real minutes: predicted from per-game box
  numbers, TS% and team strength, fitted each season on the real-minutes players (same scale; capped at EST_CAP 0.90 for the order and shown
  score only, never for who gets in); his place on his team
  ranks by impact (not points + rebounds + assists, which favored bigs). Ordered by a resume score: winning 35% (team win %, net rank, state run; scaled by his place on his
  team), impact 30% (PRPG! + BPM percentile), honors 20% (awards, All-State / All-Conference; not badges), big games
  15% (quad results Q1A-Q4 + Game Score vs Q1A-Q2). Plaques: all honors by season, team titles (conference = best
  conference record; Elite Eight / Final Four / title game from the box scores; 2019-20 canceled), State Tournament MVP
  (champion's last 3 games, a blend), height and box-score position (the season with the most games) under the school
  (hall_of_fame_heights.json typed in by hand, else the 2025-26 roster pages); career tiles: points / rebounds / assists a game, BPM, the career record (his teams' records summed over his seasons; each All Honors season shows that season's record and conference record; the Retired Jerseys card shows the career record and, with 2+ seasons, each season's); By Resume / By Class views (class = his last season: 2022-23 -> Class of 2023); Awards view (hall_of_fame awards: Past Champions table + Region POYs across seasons, then each season's state tournament, Region POYs, All-State 1st / HM and every conference's champion, awards and All-Conference teams; our picks; ★ Hall of Famer); Records view (the leaderboard's Misc -> Records lists, statewide or a team, all-time or a season, every group;
  season_data/records_*.js loaded when picked, versioned through the parent page's __sdv; ★ Hall of Famers); Program pages (a "Programs ▾" school picker under the search box, not a tab; school names on plaques open them;
  hall_of_fame programs: every season's record / conference / net + rank / coach / team honors / its players' awards, the
  school's best careers by the All-Time Teams score; the page adds its retired jerseys, Hall of Famers, Best Seasons / Teams
  entries and its school records, loaded from records_<school>.js when opened); All-Time Teams view (finished careers since 2017-18, every All-State / All-Conference 1st Team career, by a
  production-first score: impact 45% (IMPZ season z-scores, est capped at ALLTIME_EST_CAP 95th pct; career = max(.45 best +
  .55 second (missing / below average = 0), .65 best): two strong > okay + elite > one elite, one historic season beats two
  strong), points / rebounds / assists 15%, honors 15%, winning 15%, big games 10% (his own Game Score vs Q1A-Q2: bigi_p): All-Time All-State ALLTIME_STATE = 24 1st Team + 14 honorable mention (a season's All-State size), each
  conference (the one he played the most games in) ALLTIME_CONF = 15 + 10; no positions); Best Teams view (every team-season since 2017-18 graded against every other: dominance 35% (net rating), winning
  25% (.7 win % + .3 conference win %), postseason 20% (state run + conference title), schedule 20% (SOS and Q1A-Q2 results,
  TGAMES); BEST_TEAMS = 50; plaque: record / conference / net / ORtg / DRtg / SOS tiles, net rank, run, quads, best player,
  award winners, Hall of Famers, All-State, coach, best wins); Best Seasons view (one season of a career graded against every season since 2017-18: impact 35% (PRPG! + BPM
  within his season, an estimate capped at EST_CAP), winning 25%, that season's honors 20%, big games 20% (his own Game Score vs Q1A-Q2, not the team's record); pool = seasons with
  an honor or top-10% impact, BEST_N = 100 listed, season filter; each a plaque: stat tiles, full line, team record /
  conference / net rank / postseason, honors, statewide ranks that season, badges, records, his 3 best games); Retired Jerseys view (school picker, jerseys in school colors with only last name + number; a tap opens his resume card: every Hall of Famer plus every finished career with All-State (any), a Player of the Year award, two All-Conference 1st Teams or a state title at that school, no cap, ordered by resume; number = the one worn in the most games, a tie the later season's), State All-Tournament Team (the 5 best of the tournament, Elite Eight on, MVP aside;
  same blend, no spreading across teams), Conference Freshman of the Year (inferred: name not seen before; FRESHMAN_NOT
  for confirmed sophomores, 2022-23 Javohn Garcia), Region awards (North / South, REG_AW; the Region POY left out of them, but he can be Freshman): Offensive POY (points a game), Defensive POY (the conference award's rating over the season), Sixth Man (35% or fewer starts, not a conference POY; .5 IMPZ + .5 team net z), Freshman (same rating), Most Improved; honors 3 / 3 / 2 / 2 / 2 (Offensive, Defensive, Sixth Man, Freshman, Most Improved); 2017-18 Freshman / Most Improved wait on the 2016-17 scrape; 2021-22 Most Improved against 2019-20. Most Improved Player (per region and per conference: the biggest jump in the resume's impact
  percentile from the season before at the same school, both seasons qualified; tie: points a game jump; FOY and conference
  MIP count 1 in honors like Sixth Man, statewide MIP 2), Coach of the Year (2021-22 on; each conference's from conference games only: 60% conference net
  over what the roster projected, 30% conference win %, 10% the title; North / South and, before, each
  conference: COY_W 60% over-achievement = net rating above what the roster projected (last season's net and the share of
  its points back, fitted on every team-season), 15% WAB, 15% conference win % lifted by conference strength, 10% the run;
  needs .600 overall and .600 in conference or the title; names from coaches.json, else the Keys tenures (KEYS_TEAMS,
  a 5yr coach with no seasons = 2021-22 on); none = "<school> head coach (name TBD)": type it into coaches.json), signature games (CCCAA opponents only, toughest first; top-1%
  Game Score / BPM, records, triple-doubles, career highs), quad records, career averages (CCCAA games). ~7 s a build;
  --fast reads the past seasons from season_data.
- FanMatch Ratings archive (KenPom's; "(Ratings archive)" beside the date, slRenderArchive): the ratings the morning of
  the date (rank, net, ORtg, DRtg, AdjT, each with its rank) next to the current ones, and the change in rank, net and
  AdjT. Every column sorts (slArchSortBy; ranks and DRtg start lowest first). The morning of D is what the leaderboard
  showed then (generate_leaderboard.ratings_archive): the latest daily_ranks save before D (net; ORtg / DRtg / AdjT saved
  from 11/17/2026 on: rank_history "o" / "d" / "t"); older days' ORtg / DRtg are estimated (FanMatch's as-of-date
  adjustment, _adj_solve, measured back from today's leaderboard, shifted to add up to the saved net), AdjT is the
  adjustment's opponent-adjusted tempo as of D. A team whose game came in after a save (rank_history "recomputed") takes
  the as-of-date rating for those mornings, so a day changes only when a game before it comes in late. Ranks by net.
  The current column is the leaderboard. RATINGS_ARCHIVE in the page (lazy JSON tag, ~3 KB a date). 11/17: the first
  version rebuilt every morning from the adjustment alone and its ranks ran up to 9 places off what the leaderboard showed.
- Overtimes (game lists, FanMatch) are inferred from the box score's minutes (5 a period), never for a win by more than
  OT_MAX_MARGIN (15): scorekeepers' minutes run high (11/3/2016 Riverside 102, Moorpark 58 read as 4OT).
- FanMatch daily table: FanMatch / Upset / Dom. / Tension headers sort (slFmSortBy; games without a value last); Dom.
  and Tension show the Misc tab's own value (2026-27: play-by-play Dominance / Tension) and, under it in dark blue, the
  game's rank on that tab when it made the list (Upsets / Dominance / Tension; slFmTabRanks).
- FanMatch Lines o' the Night (KenPom's): the night's two best Hollinger game scores (different players) then #3-4 at
  LOTN_CUT = 26+ and #5 on at LOTN_CUT_5 = 28+ (storylines lines_of_night = #1, lines_of_night_2 = the list after it). 2023-24 to 2026-27, 313
  nights: 2 lines 68%, 3-4 28%, 5+ 4% (a plain cutoff left a quarter of nights with none).
- FanMatch game MVP (KenPom's, slMvpLine): under each played game, the best Hollinger game score on the winning team
  (_sl_load_line_of_night fills it per game; any player if the winner's box isn't found; none for a forfeit),
  "MVP: Name (13p/1r/3b/1s)": points, then rebounds / assists / blocks / steals when not 0. FanMatch only; the box
  score marks him with a gold "MVP" after his name (__bxMvp, same game score, whole game; tracker copy too).
- Box score win-probability chart runs (KenPom's, __bxWpChart; copied into the tracker): a team scores 10+ while the
  other scores at most a quarter as many and no more than 4 (10-0, 12-3, 17-4), from its first to its last basket of
  the run; the biggest non-overlapping ones drawn as a line labelled "17-3 run" close to the 50% line (the winner's just
  above, the loser's just below; label above its line, white outline), all in dark blue.
  Under the chart, KenPom's game attributes with each one's rank among the season's play-by-play games ("#21 of 115"):
  Minimum win probability (teams even, as the Min WP tab; lowest #1), Excitement, Dominance, Tension (highest #1);
  storylines "pbp_ranks" (_sl_pbp_ranks, keyed like the box scores). The tracker gets only each game's 8 numbers:
  team files' schedule rows "at" (that list) and "an" (games ranked), from export_ratings.box_ctx.
- Player labels (export_ratings.auto_labels, a port of the tracker's autoLabels, checked label-for-label and why-line
  for-line against it on every 2026-27 player): written into each team file's Team Stats rows (row["labels"]); the
  tracker shows them (its own JS rules stay for older files and players known only from our tracked games), and the
  scouting report's player profiles list them ("Labels: Scorer, Elite shooter; weak spots: Foul-prone"). Change a
  label rule in both places.
  The report's player card header shows a label line under the name (generate_opponent_report.header_labels): up to 3
  strengths in green (Lockdown always among them) and up to 2 weak spots in red (Attackable first; WEAK_LABELS).
- Synergy leaderboard exports (any situation: At Rim, Long 3, Catch and Shoot, All Poss + Assists, Overall Player
  Defensive, Transition Team Defensive...): Synergy needs a login, so they come in by hand when we scout.
  python3 import_synergy_leaderboard.py <file.xlsx> [...] [--as-of YYYY-MM-DD] -> internal_data/synergy_leaderboards/
  <season>/<situation>.json (internal only; counts as season totals, rates as they are; team names mapped to ours,
  Synergy's name kept as "Synergy Team"; player names through fix_player_name; the newest export of a situation
  replaces the last). Labels lean on Synergy (very accurate) over the play-by-play, whatever its age.
  Moorpark Synergy.bat (double-click on the PC): loads every Downloads\Leaderboards*.xlsx (--delete removes each one
  once loaded; one it can't read stays and is listed), then commits and pushes internal_data/synergy_leaderboards.
  SYNERGY CHECKLIST.txt: what to grab each scout.
- Scouting report player profiles end with one sentence on what he does most by the Synergy leaderboards
  (generate_opponent_report.syn_board_sentence): his two offensive boards with the most possessions (At Rim, Around
  Basket, Post Ups, Short, Mid, Long 3, Catch & Shoot, Off-Dribble Jumpers; Around Basket dropped when At Rim is one),
  each with possessions, PPP and rank on the board, as of the exports' date. Every edition; a board lists only the
  players it qualified, so a player on none gets no sentence.
- Synergy edition's key numbers (generate_opponent_report.syn_key_numbers, its own page right before the player profiles): highlighted boxes
  for the team's offense (most-used play type, best / worst rated, little P&R, three-point %, share of jumpers that are
  threes, at-rim / catch-and-shoot / off-dribble PPS, turnovers, after timeouts), defense (half court, transition and
  press-to-transition, after timeouts, at-rim allowed, best / worst defended) and each player with a Synergy page
  (archetype, top play type, overall PPP, threes, spot-up drives, at-rim, defense PPP and his weakest defensive play
  type: the most points per possession allowed, 2+ possessions). Numbers only; ratings marked
  green (Excellent / Very Good) or red (Below Average / Poor). Needs the team export's overall situations and shot types.
- All-players profiles (generate_opponent_report.build_full, written by --latest beside each team's report): just the
  player profile cards for every player who has played this season, whatever his minutes (the main report, for the
  coaches, profiles the rotation only), sorted by minutes (else points). ../poss/reports/<slug>_all_players.pdf, listed
  as "full" in index.json; the tracker's fetchReports keeps it on the iPad as "<team> all players" in Scout's list.
- Matchup Suggestions (generate_opponent_report.page_matchups): ON HOLD (11/12) until more games and Moorpark's Synergy
  defense pages; not in the report. Rebuild with hard size / position eligibility and box-score archetypes before using.
  Design so far:
  Moorpark's rotation defenders against their top 9 by minutes. What each player runs: his Synergy play types (spot-up /
  off screen / handoff = spot; P&R handler / iso = pnr; post-up = post; cut / roll / putback = rim), else his labels.
  Each defender's PPP allowed on those actions from the Synergy player-defense boards (Spot Up, P&R Ball Handler, Post-Up,
  else Overall), blended toward the board's average by MATCH_K = 10 possessions; size: +0.06 per inch beyond 2 he gives up,
  weighted by post / rim share (small guards off post scorers), small penalty for a much bigger defender on a perimeter
  player. One assignment per player, each defender used at most twice (_assign: exact lowest total, a second use costs
  0.05); three options each (the assigned one, then the next two), each with + why / − why not in numbers: PPP
  allowed on his actions vs the state, sample size, missing data, size gap, fouls per 40, steal rate. Suggestions by design (Keys-like); defenders without Synergy defense get
  the state average (listed under the table). Send Moorpark players' Synergy defense pages to sharpen it.
- Finisher (both label copies): Synergy decides when it has 10+ of his shots at the rim (At Rim leaderboard, else a
  player page's shot types): half his shots at the rim, made at the state's at-rim FG% or better (the leaderboard's
  pool; 58.0% on 11/11). Otherwise the play-by-play (export_ratings.rim_shots: layups, dunks, tip-ins of his FGA, 40%+:
  scorekeepers log some layups as jump shots, 11/11: Elijah Wade 88% at the rim by Synergy, 42% by the play-by-play)
  with threes under 20% and TS 58%+; with neither, the box score (threes under 20%, TS 58%+). Shots: 10+, 40 by game
  28 (scaled like Non-shooter's threes). Rows carry rim {src syn/pbp, m, a, share, lg, asof}.
- More Synergy in the labels (both copies; export_ratings.syn_boards loads every leaderboard once, each player's
  percentile among the board's qualified players, SYN_MIN):
  Attackable / Lockdown: Overall Player Defensive (else his Defense tab's ppp_rank), 15+ possessions, points allowed
  per possession bottom / top 25% (row sd). Drives left / Drives right: player pages' drive direction, 10+ drives left
  or right (straight ones not counted), 65%+ one way (row drv). A player page's drive_direction "label": "left" / "right" (set by
  hand) gives the label whatever the sample (drv[2]; 12/10: Cerro Coso's Marc Vincent, 7 of 9 left). The composites' Synergy factors (syn_rim / syn_three /
  syn_cs / syn_pull) come from the At Rim / Long 3 / Catch and Shoot / Dribble Jumpers leaderboards' PPP percentiles
  when a player page has none, and the why lines' "Synergy:" shooting from them (row syn). All Poss + Assists (row
  sa, 20+): its Ast/TO is Floor general's ball security (not bottom 30%) and its numbers go in the why line; the assist
  rate still decides Passer / Floor general (Synergy's assist share of his own possessions + assists rewards
  low-usage players: 11/11 a 3.3 ARate player topped it).
- A box score side whose players all have 0 in every stat (minutes aside) didn't post: the game stays PARTIAL / NO_BOX
  and on the missing list (scrape.classify_box). So does a side whose players' points add up to under half its score line (a
  stuck live-stats feed: 11/6 Monterey Peninsula, 6 player points against 73, put its offense at 7.7 per 100 and its net
  at -16.2; blanked, the game falls back to the final score). A game with one side posted still shows its box score on the
  leaderboard: that side's table, "hasn't posted" for the other, and the rates that need the other side (DRtg, OR%,
  DR%, Stl%, Blk%) blank (build_game_boxes "miss").
- Conference table (Misc -> Conferences, slRenderConf): besides the scope's combined Net, Top 3 (the average current
  net rating of the conference's three best teams, whichever they are) and Avg Net (every member's current net),
  each with its rank among the conferences.
- Opponent schedules in the possession tracker (Rosters -> Schedule): export_ratings.team_schedule puts each team file's
  "schedule": every game on the typed-in schedule (date, opponent, H/A/N, time, event, conference), played ones with the
  result, plus played TBA games. Each played game carries the leaderboard's own box score record (build_game_boxes:
  rows packed in BX_COLS order, halves, win-probability data) and its FanMatch line; ratings.json "box" has the color
  scales (box_ctx: the page's __bxScales, set by generate_leaderboard before export) and school colors. The tracker lists
  the games (schedTable; the next one highlighted) and a tap opens the leaderboard's box score itself: its CSS, popup and
  JS (__bxTeamTable, __bxWpChart, renderBoxScore...) copied from the built page, only the data hooks pointed at the
  tracker (BX_CTX). Change the box score's design in generate_leaderboard.py, then copy the block again.
- Team Stats (leaderboard and tracker) for teams without reliable minutes: eFG%, TS%, TO rate and FT rate need no
  minutes, so they show exact (no "est"); FT rate from FTA / FGA when the analytics have none.
- FT rate leaderboard: 4+ shots a game (FTR_FGA_PG_MIN) and the season's games minimum, on both qualifying paths (1
  FGA and 7 FTA made a 700 leader).
- Moorpark roster changes that reach every device: game tracker REMOVED / JERSEY (lockRoster adds a locked player a
  device lacks); possession tracker OFF_ROSTER / ADD_ROSTER (rosterFix). 11/11/2026: Jack Johnson off (redshirt),
  Jeremiah White on (6'0" G); 12/6/2026: Jeremiah White off (no longer active: REMOVED / OFF_ROSTER).
- Possession tracker saved opponent rosters are found under any of a team's names (oppFind: exact name first, else
  the same leaderboard team): the Rosters picker shows the leaderboard's name ("East Los Angeles") while a tournament
  field saves the roster under its short one ("East LA"); 11/11 ELAC showed an empty roster on the iPad.
  A team picked with no saved players gets its published roster then (pubRosters also re-applies to an empty one).
  Fill from leaderboard takes the published roster (number, name, position, height, year) plus anyone in the box scores
  it lacks, fills blanks only (typed labels kept) and saves at once, so the labels from stats show.
- Who gets stat labels (both label copies): a player who plays 30%+ of the minutes (reliable minutes) or scores 4+ /
  rebounds 3+ a game over half the team's games, on any team (11/11: Saddleback's Dylan Gomez, 6.4 pts/g, 50% from three
  at 29.0% of the minutes, had none). Go-to (usage over 28%) still needs 30%+ of the minutes where minutes are reliable: a
  bench stint's usage isn't go-to.
- Three-point calls (both label copies, SH3; 11/20): Shooter / Avg 3PT / Poor 3PT read his threes blended with 300 more at a
  prior of the state's 32.4%, moved 0.3 points per point his FT% (pulled toward the state's 68.8% by 30 FTA) sits above or
  below the state's (FT% is the steadier sign of touch: year to year it carries over at 0.65, 3P% at 0.23). Fitted on
  2021-22..2025-26 (751 players): 5.7 points off next season's 3P% (the old 25-attempt pull: 6.6, worse than calling
  everyone 32.4%). Shooter = 33.5%+ (top quarter of 10+ attempt players), Poor 3PT = under 30.9% (bottom quarter); 10+
  threes (MIN_CALL). Non-shooter is unchanged.
- Tracker roster positions: rosters.json "pos" is our box-score position (player_positions_<season>.csv pos_class, once
  a player has 5+ games), blank until then; the roster pages' positions aren't published (season_rosters keeps them for
  the leaderboard's height groups). The tracker's pubRosters and Fill from leaderboard always take the published pos.
- Star label (export_ratings.tiers, both label copies): the top 20 by PORPAGATU!; a fake-minutes player is placed by
  his PORPAGATU! (est) (porp_est, rank pest / eqr; Game Score a game only without an estimate).
- A team with no opponent box score yet (only its own side posted) has no opponent defensive rebounds: its offensive
  rebound rate read 100%, so no missed shot ended a possession (11/11 De Anza ORtg (est) 179-373, four De Anza Stars).
  update_advanced_analytics assumes ASSUMED_ORB = 30% for the players' possessions then (De Anza, Hartnell on 11/11).
- Synergy Archetype (scouting reports' player cards, synergy edition; synergy_roles.role, used by generate_opponent_report,
  generate_moorpark_scouting_report and generate_scouting_report): one role per player from his player page's play-type
  mix, modeled on a published NBA role framework: guards / wings Primary Ball Handler, Secondary Ball Handler, Shot
  Creator, Slasher, Athletic Finisher, Off Screen Shooter, Movement Shooter, Stationary Shooter; bigs Versatile Big, Post
  Scorer, Stretch Big, Roll & Cut Big. Each role is a typical mix (PROFILES) plus hard gates (Primary: P&R 22%+ and assist
  rate 18+, and it beats Secondary; Shot Creator: isolation over P&R; Post Scorer: post-ups his top half-court play;
  Versatile Big needs some spot-ups...); the closest allowed mix wins. Big or not: box-score position, else the roster's
  listed one, else the mix. It replaced the old Synergy Archetype rules (11/11: guards called Secondary Ball Handler for
  being combo guards). The bball-index Archetype line stays as it was (bball_index_archetype, its own rules) under it.
  Shoot or drive (Slasher vs shooters, synergy_roles.page_inputs): 3PA rate (box score, 10+ FGA), drive rate (player
  page drives / its total possessions; 2026-27 pages) and the spot-up split (player page "spot_up": {"drive_pct": share
  of his spot-ups that are drives}; record it when a player page comes in). 3PA rate 25% or less with 45%+ of shots at
  the rim or 30%+ drives, or spot-ups 50%+ drives, make him a Slasher candidate and rule out the three shooter roles;
  the shooter roles also need a 3PA rate of 30%+ when known.
  Who creates the shot (pbp_creation.py, 2026-27 play-by-play: each made shot assisted or not, by zone; putbacks 3 s
  after an offensive rebound; transition 8 s after a defensive rebound / steal / turnover): Primary Ball Handler and
  Shot Creator need 55%+ of his makes unassisted (10+ makes), the shooter roles and Stretch Big 70%+ of his made threes
  assisted (5+); the state: 48.5% of makes assisted, 83% of threes, 39% at the rim. Not used for finishers (their
  putbacks are unassisted rim makes and the play-by-play misses most putbacks: 4% of shots). A role a check rules out
  stays out even when no gate passes (_vetoed). The report's Synergy box shows the counts (creation_line).
- Tournament TBD games in the tracker: export_ratings.team_schedule fills a TBA row with the bracket's resolved opponent
  and tip time (brackets.json + the played FanMatch results; row "bk" = the round, e.g. Semifinal), and the tracker's
  bracketPicks fills a TBD row on its own schedule (gt_schedule) on the same date from Moorpark's team file (a row picked
  by hand is left alone). 11/14: the leaderboard showed Moorpark vs San Bernardino Valley, the tracker still TBD.
- Possession tracker VERSION (poss/index.html): raise it with every tracker change. The iPad offers Update only when
  the site's VERSION is newer than its own (checkUpdate).
- Possession tracker Sub screen (subSide): on the floor, the five who were on when it opened stay green; players just
  put on from the bench are yellow with "↑ COMING IN" (.sub-p.in.new), so after adding two (seven on) it's clear who
  is new and which of the original five are still on.
- Possession tracker technicals (techModal): on a player (his foul + team foul), the team / bench (team foul only,
  e.bench) or the coach (no foul); 2, 1 (Class B) or no free throws; Double technical logs one on each team, linked
  by e.dbl, no free throws (the Moorpark player required, the opponent's optional).
- Possession tracker stat sheet photo (readSheetPhoto / parseSheet, Tesseract on the iPad): the photo is scaled to
  2600px wide, its light evened out (shFlatten, not-paper blanked), deskewed, the paper's bend straightened
  (shDewarp: text rows traced and fitted), the table rules erased (shUnrule); a first pass reads the page, then
  (shGrid) each number column is cut out and read on its own, digits and dashes only, and each table's name column is
  levelled and read on its own (a photo at an angle tilts it most). Rows are traced across the columns; names are
  chained left to right and matched to rows with a per-table shift; confident first-pass numbers fill gaps. The three
  made-attempted columns are the most-dashed (two numbers in one = a pair that lost its dash); a column under two
  header names is split (PF / PTS run together at a bent corner). A header read in full is the layout; columns are
  placed by position (shAssignX) when a row's count is off; 3PA never above FGA; a nameless row of numbers after the
  players is the totals line; minutes add up within 2 (the printout rounds). Tested on the 11/2 Antelope Valley
  photos: halftime (curved) 7 of 323 cells wrong, final (at an angle) 19 of 336, every miss caught by an add-up
  check (old reader: 278 of 323); a flat printout 0. ~12 s in desktop Chrome.
  Check screen: ✎ on each row (and the totals; also "Retype the whole row" in Clarify) retypes a row as one line in the
  sheet's order, REB optional ("4 0-4 0-2 0-0 0 1 1 0 0 0 0 1 0"): for numbers put in the wrong boxes (a dash added
  or lost shifts the whole row). Checked as typed (count, dashes only in made-attempted, REB = OREB + DREB, points).
  Screenshots of the box score page (with Wi-Fi) work too: pick several at once (both teams, scrolled, overlaps fine);
  they're read in order and put together (sheetRead: a screenshot starting mid-box carries on the box before it; a
  team's box shown again is merged, a row shown twice counts once; Clarify crops each row from its own screenshot).
  Tested on a 11/2 iPad screenshot: Moorpark's 12 players and TOTALS all right, also split in two overlapping shots.
  The website's live stats view works too (# PLAYER MIN FG FG% 3PT 3PT% FT FT% R OR DR A TO BLK STL F PTS, "2 - 6"
  spaced, header in light text on a dark bar, team name in big type above each table, no TOTALS): a screenshot (a
  quarter pure white and its other colours mostly flat: a photo under bright lights is pure white too, but grainy) skips deskew / straightening / evening out, gets its dark header bars flipped (shUnbar; never on a
  photo: shadowed paper is dark too), and keeps the whole-page read or the column pass, whichever has more rows that add
  up; the % columns are skipped; a big-type heading after a table's players starts the next team; jersey numbers come
  from the game's rosters by name ("11" read "1"). A row on the other team's roster and not its own table's team's moves there
  (sheetTeams; two teams read as one table: 11/3 San Bernardino Valley's players all landed in Moorpark's). Names
  match by last name (5+ letters may be one letter off) and first initial.
  Buttons: "📷 Printout photo (both teams)", "📱 Moorpark screenshots", "📱 <opponent> screenshots" (pick screen), and
  "📱 Add / Replace with screenshots" on each team on the check screen: a team's button makes every table read that
  team's (sheetRead(files, team) / sheetTeams(g, secs, only)), keeping the other team's numbers; Clarify crops each
  team's rows from its own screenshots (T.canvases). The site's menu / cookie banner aren't team names. Tested on the
  11/2 Antelope Valley-San Diego Miramar halftime screenshots: 0 of 286 cells wrong.
  A sheet photographed on a wood floor (11/4 Palomar halftime: 246 of 271 cells wrong -> 3): the grain beside the sheet
  reads as junk before the jersey number ("pe 3 3 Eric Kubel"), so a line that doesn't start "number Name" starts at the
  number before its first capitalised name word (parseSheet and shGrid); a rebuilt row takes one name chain plus any
  scraps; a title may start with a stray mark ("~ Moorpark 43 + 0-2").
- Conference awards and All-Conference (attach_badges, conference-only stats: conf_players / conf_teams; none for a
  conference until it plays conference games): per conference a Player of the Year (the best player by conference PRPG! on the
  conference champion: best conference win %, a tie broken by head-to-head (_h2h_break; co-champions only when they split it) share it; before conference play, 1st place), Offensive POY (conference points a game), Defensive POY (steals, blocks, half
  defensive rebounds a game, minus individual DRtg, minus 1.5 x team DRtg z) and Sixth Man (35% or fewer of his games
  started, by the POY rating), the POY left out of the other three; named with CONF_ABBR (WSC North, PCAC, OEC, ...),
  badge [code, 3, est, abbr]. All-Conference first team (Gold) / second team (Silver, honorable mention rolled in) by
  conference place: 4/3/3/2/2/1 and 3/2/2/1/1/1/0 (five real 2025-26 conferences: 136 picks for 132, 49 of 67
  first-teamers right). Tested on the real 2025-26 awards: POY right in 3 of 4, OPOY 1 of
  2, DPOY 0 of 3 (the real winners rank 4th-8th).
- Player badges (every season, each ranked within its own season; generate_leaderboard.attach_badges / _badge_values / _hof_bars, page: BADGES /
  __bdgIcons / __ppBadges / ppBadgeGuide): what a player does best this season, statewide. Four levels: Bronze, Silver
  and Gold rank this season (skills: top 15% / 7% / 3% of qualified players; rank badges: top 50 / 25 / 10); Hall of
  Fame is the all-time top HOF_SHARE = 3% for that badge, every season since 2017-18 pooled as one pool
  (real-minutes, qualified, HOF_MIN_GP = 20+ games); any season that clears that pooled bar earns it, whatever its rank
  within its own season. Indispensable needs 4+ players on the team with positive
  win shares. Skills: Volume
  Scorer (PPG), Sniper (3P%, 2+ 3PA/g, pulled toward the state 3P% by 25 attempts), Finisher (2P%, 3+ 2PA/g, 25), Ice
  Water (FT%, 2+ FTA/g, 20), Floor General (z ARate - half z TO%), Glass Cleaner (OR% and DR%), Pickpocket (Stl%), Rim
  Protector (Blk%), Green Light (%Shots: his share of the team's shots while on the floor; fake-minutes
  stand-in FGA a game). Ratings (the PRPG! + BPM blend: z-scores among the season's real-minutes qualified players, half each; PRPG!
  alone without a BPM; a fake-minutes player's Game Score placed on PRPG!): All-State in the CCCMBCA's shape (2025-26:
  24 first team, 14 honorable mention) = Gold 24 (each conference's Player of the Year, then the best of the rest; fixed
  24 + 14 every season: Hall of Fame level only raises a first-teamer, never adds or promotes a pick), Silver the next
  14, no Bronze; Player of the Year North / South (the best in each region); All-Conference by the conference
  standings (_conf_places: overall win % then net until every team has 3 conference games, then conference win %),
  first team Gold 4 / 3 / 3 / 2 / 2 / 1 by place, second team Silver 2 / 2 / 1 / 1 / 1 / 1 / 0, honorable mention Bronze
  2 / 1 / 1 / 1 / 1 / 0 (fitted on the real 2025-26 WSC North, PCAC, Orange Empire and Inland Empire teams: 111 picks
  for their 109, 78 real honorees, 36 of 50 first-teamers right; a Gold All-State fills the spot but shows All-State); Offensive Engine / Defensive Anchor by OBPM / DBPM (not a Gold All-State). The All-State / All-Conference rating also
  counts the team's net rating (ALL_STATE_TEAM_W = 0.4), and a fake-minutes player gets the PRPG! at his Game Score
  percentile among fake-minutes players: tested on the real 2025-26 team, 20 of our 38 were real selections (11 of our
  24 Gold on the real first team), 13 of ours from fake-minutes teams against the real 12. Roles: Indispensable (share of the team's win shares), Glue Guy (the Glue guy label: three of the five
  Bronze, four Silver, five Gold; HoF the all-time top 3% of glue seasons: average pooled
  percentile of the five rates, among under-17%-usage seasons). Fake-minutes teams: box-score stand-ins placed
  on the real scales by percentile, marked est., no Hall of Fame; their players qualify with half the team's games
  and 4+ ppg or 3+ rpg. Tables show Gold and HoF emoji after the name (playerLink); player pages every level as
  hexagons, with the guide. The badge block sits before the first table render (var, not const).
- Box score colors: the rate and analytics columns (ORtg, eFG, TS%, OR%, DR%, A%, TO%, Stl%, Blk%, BPM, OBPM,
  DBPM) color their text only (not the cell) against the season's qualified players: average in the normal text
  color, 2 standard deviations better full green, worse full red (TO% reversed); the totals row against the teams.
  Usage and the counting stats stay plain, and so do short stints (9 minutes or fewer when minutes are tracked).
- Player nicknames in parentheses ("#2 Roderick (Quick) Johnson", "JOHNSON,RODERICK (QUICK)") are dropped when a
  box score is saved (scrape.drop_nicknames: the box, its period boxes and its plays).
- Names the stats site spells wrong are fixed at the same step: ccc_config.PLAYER_NAME_FIXES (Matthew Wilson ->
  Mathew Wilson, WILSON,MATTHEW -> WILSON,MATHEW). Add a pair there for any other; the possession tracker has its own
  NAME_FIX (poss/index.html) that renames its stored games, roster and incoming files. The practice tracker and game
  tracker keep their own spelling (their data on the iPad is keyed by name).
- Starters-at-40 / bench-at-0 box scores (the minutes add up to 200 but bench players with stats show 0: 11/6 Santa Ana
  at Los Angeles City): box_minutes.py rebuilds the minutes from the game's play-by-play (compute_pbp_lineups.game_units'
  stints, each player's share of the 40 minutes, whole minutes adding up to 200 / +25 an OT). scrape.save_box runs it
  as each box score is saved; the box keeps the scorekeeper's number as "min_box" and minutes_quality says PBP
  (counted as real). Only the starters-at-40 kind (starters average 36+, box_minutes.STARTERS_AT_40): a box with real minutes
  that leaves a bench player or two at 0 keeps its own minutes (12/4/2026 Citrus, Beau Rudometkin 0 with a shot; 24 such
  sides had been replaced, restored by box_minutes.py). Only when the play-by-play places 75%+ of the game and every player with a stat was on the floor;
  otherwise the side stays BENCH_ZERO (minutes_report: wrong total). Saved box scores: python3 box_minutes.py
  [--dry-run], then python3 scrape.py rebuild (no site requests). 2026-27 through 11/7: 6 such sides, 5 fixed (10/31
  Bakersfield has no play-by-play).
- ORtg (est) for teams without reliable minutes (placeholder / no minutes in their box scores): minutes enter Dean
  Oliver's individual ORtg only through qAST, so update_advanced_analytics writes ind_ortg_est / pprod_est / scposs_est
  for every player with his minutes estimated as his share of the team's activity (FGA, .44 FTA, TO, AST, OREB, DREB,
  PF, STL, BLK) of the team's player-minutes. 2025-26 real-minutes teams (254 players, 100+ FGA): 0.1 ORtg points off
  on average, 0.3 for 90%, 1.1 at most. Shown marked "est" where the real ORtg isn't (adv 0 teams): the leaderboard's
  Team Stats (ortg_est on roster rows, a note above the table) and player pages, the tracker's Team Stats table,
  the scouting report's player cards (BOX_ONLY). Usage, rebound / assist / steal / block % and per-40 stay blank
  (they really are per-minute). Not in the individual ORtg leaderboard's KenPom view (it ranks within %Poss bands);
  its "3 tiers (all teams)" toggle (ortgView) ranks everyone in Primary / Rotation / Limited (over 24 / 16-24 / under
  16% usage): real-minutes players by ORtg and usage, the others by ORtg (est) and role (est), marked est, qualifying
  with half their team's games and 4+ ppg or 3+ rpg.
  Box scores too (build_game_boxes, _box_ortg_est): a side with placeholder minutes and its turnovers recorded gets
  ORtg (est) per game (row ortg_e, shown marked "est", a note under the box): the same activity share of the game's
  player-minutes (the other side's real minutes, so an overtime counts, else 40); halves as well. TO% needs no minutes
  and always shows. A side whose box has no turnovers (0 for everyone) shows no ORtg / usage / TO%, real or est.
- A side filled in from Synergy's box score while the site's is missing: box["provisional"] = {team: note}. The stats use
  it, but classify_box still counts that side missing (the game stays PARTIAL and is re-checked), and save_box keeps the
  Synergy rows while the site's side is empty, replacing them once the site posts (scrape.keep_provisional). 11/13:
  11/7 Feather River at Compton, Compton's side.
  12/9: 11/29 Southwestern at Cerro Coso, Southwestern's side (the site posted names only); its steal / block / foul
  columns were identified on the game's Synergy play-by-play. Its minutes added up to 225 a side (both teams; no overtime),
  so both sides' were scaled to 200 (largest remainder) and count as real (the user's call: Synergy's minutes match the state's).
  Cerro Coso's side is the site's with Synergy's minutes (the site posted 1 each): box["min_source"] = {team: note}
  keeps hand-entered minutes through a re-scrape until the site's minutes for that side add up to 150+ (keep_provisional).
  12/12: 12/11 Citrus at Riverside (79-101), typed in from the 3C2A page's screenshots, then the site posted the same
  box score (every player's line identical); the site's copy kept.
  12/9: 12/3 Sierra at Irvine Valley, Irvine Valley's side from Synergy's box (no minutes in it; 61 of the official 63 points).
  12/4 Irvine Valley vs Solano, Irvine's side: Synergy's box is regulation only (73-73; the official 87-77 went to
  overtime), so its stats are 73 of 87. 12/5 Irvine Valley at Monterey Peninsula: the site posted nothing, not even a
  score; both sides and the 73-46 score from Synergy's box (both provisional). Synergy box columns (tab-separated row
  after the name): 1 PTS, 3 FGA, 4 FGM, 7 AST, 8 TO, 11 STL, 13 BLK, 17 REB, 18 OREB, 19 DREB, 21 PF, 30/31 2PA/2PM,
  34/35 3PA/3PM, 39/40 FTA/FTM (0 = MIN, '-' when Synergy has none); STL / BLK / PF confirmed on a play-by-play.
  Also from a pasted Synergy play log when Synergy's box is blank (10/31 Santa Monica vs Victor Valley, Santa Monica's
  side): counting stats per player from each play's header player (the detail lines sometimes name the wrong player),
  checked against the other side's posted box (the log matched Victor Valley's shooting within a few shots); no minutes;
  Synergy's unidentified #2 was Mekhi Polk (#3, merged); checked on film: Justin Morris's
  2nd-half "three" was a two (98, the official final); Victor Valley's official 87 includes 2 phantom scoreboard points.
  11/13 Citrus at Allan Hancock, Citrus's side (the site posted only Hancock's) from its Synergy log the same way: the log
  matched Hancock's posted box point for point; 95 against the official 98 (3 points not found yet).
- Even-split minutes (box_minutes.even_split: 9+ players all within 2 minutes, e.g. 11/18 Santa Barbara's 13 players at
  15-16, 11/4 Barstow's 11 at 20) add up but nobody played them: minutes_quality PLACEHOLDER (box "EVEN_SPLIT"), left out
  of the minute-based rates (generate_team_stats min_totals) and the box score's usage / ORtg (ORtg est instead).
- Minute-based rates (assist rate, usage, shot %, rebound / steal / block %, fouls per 40, ORtg / DRtg) use only the
  games where the team's minutes were kept (the side's player-minutes 150+): generate_team_stats writes min_totals per
  player and the team / opponent totals over those games (team_summary min_totals / min_opponent_totals) when a game
  lacks minutes; update_advanced_analytics recomputes those keys from them. Counting stats, shooting % and per-game
  numbers keep every game. 11/13: Compton's Synergy box (no minutes) gave Markus Sykes a 40% assist rate on 1.3 a game;
  24 teams had such games (usage up to 714%).
- A box in a team's folder whose two sides are both other known teams is never that team's game, even when its score
  matches the team's schedule row (generate_team_stats._own_boxscores): 12/4/2026 Columbia's "Cabrillo Tournament" link
  held Folsom Lake vs Cabrillo (79-55) and Columbia's site schedule carried Cabrillo's scores, so Folsom Lake's line was
  renamed Columbia. Old seasons' score matches are unchanged (2018-19, 2019-20, 2022-23 checked).
- Box score fixes typed in by hand keep where they came from in the box ("to_source"): 11/9 Redwoods at Cuesta,
  Cuesta's turnovers (the site posted 0) from Synergy's player box. 12/6 De Anza vs Moorpark: Brovelli (wore #2) and
  Karamoldoev lines swapped back (the site credited by roster number). Rebuild the two teams after such a fix:
  python3 generate_team_stats.py --season 2026-27 --teams A B, then update_advanced_analytics.py --teams A B.
  Alongside it for the same players: TORate (est) (the TO% itself, needs no minutes: tov_est), a 3-tier role (est)
  in place of %Poss (role_est: Primary over 24% usage, Rotation 16-24, Limited under 16; KenPom's 6 bands are not
  shown for estimates) and PRPG! (est) (porp_est). The role and PRPG! use a minutes estimate inside the sums only,
  never shown: update_advanced_analytics.MIN_EST_W, a regression of %Min on starts a game (generate_team_stats now
  counts GS), possession share (TotPoss / team possessions in his games, exactly minute-free), per-game box stats
  and activity share, fitted on 2022-23 to 2025-26 real-minutes players (%Min 4.6 off; the right tier 79-83%). usage_est
  = season possession share / %Min est (%Min is of the whole season: the share in his games alone inflated anyone who
  missed games). attach_porpagatu runs the real formula on ORtg (est), usage_est and min_pct_est for players
  without a real PRPG!: 0.07 off on 2022-23 to 2025-26, 23-24 of the top 24 the same each season. All-State / All-Conference use porp_est for
  fake-minutes players (the Game Score stand-in stays for seasons without it). Shown on the leaderboard's Team Stats
  and player pages, the tracker's Team Stats table and the scouting report's player cards (role and TO% est).
- Box score win-probability chart (2026-27 games with play-by-play, Final view), Torvik-style: the winner's chance
  from the lead, time left and the pregame expected margin (the game's FanMatch row: pregame nets + 3 home court),
  the score margin dotted on the right axis, a dot per play (shots, free throws, turnovers) in the team's color
  (filled made, open missed / turnover) with time, player and play on hover, a ring where it reached 99% for good.
  build_game_boxes stores "wp" [visitor, periods, plays string, visitor players, home players] (_wp_events); the
  page rebuilds the curve (__bxWpChart). The Min WP / Excitement / Tension tabs stay KenPom's (teams equal). The box
  score's tables are unchanged. Past seasons: no chart.
- Stints: compute_pbp_lineups.py also writes internal_data/pbp_stints/<season>.json, every usable game's stretches
  with the same ten on the floor (both fives, seconds, each side's possessions and points, garbage-time flag,
  leverage). compute_bpr.py reads them (the rebuild runs it after compute_ccc_bpm.py).
- BPR (compute_bpr.py -> internal_data/ccc_bpr_<season>.json / .csv; EvanMiya's Bayesian Performance Rating fitted to
  CCC data): Box BPR = each player's box stats per 100 possessions (strict box games, shrunk toward the league by 150
  possessions) weighted by box weights fitted to the stints (offense five's and defense five's stats + home court ->
  points per 100); OBPR / DBPR = a ridge regression on the stints (garbage time and repaired stretches out) shrunk
  toward Box BPR (PBP_RIDGE 2000); BPR = OBPR + DBPR, CCC average 0, DBPR + = fewer allowed. Also on-court
  possessions, adjusted team efficiency margin and +/-. Tested 12/11/2026 on 2026-27 (5 folds of held-out games, box
  stats rebuilt without them): the fitted box weights beat BPM at any scale (BPM, measured fairly, is ~2-4x too wide
  as a predictor) and the stints on top helped again (4 of 5 folds, the 5th even). Leaderboard: Individual Stats ->
  Advanced -> BPR (renderBpr; BPM's qualified players), player rows obpr / dbpr / bpr / box_bpr / bpr_poss / bpr_aem /
  bpr_pm, plus Pos and Role (bpm_pos / bpm_role: BPM 2.0's position, 1 PG - 5 C, and offensive role, 1 creator - 5 receiver, from
  ccc_bpm position_scale / creation_role). Letting
  the box weights slide by BPM position / role (BPM 2.0's PG-C and creator-receiver interpolation) was tested 12/11 and
  didn't help (5229.3 vs 5230.8 held-out error): not in the rating. Scouting reports' Synergy box shows "BPM Position" then "BPM Role" under
  the Synergy Archetype (generate_opponent_report._bpm_role); a player without a Synergy page gets it in its own strip under
  his card header (every edition). Seasons without stints (before 2026-27) have none.
- Box scores typed in from screenshots: saved where scrape.py saves them (`2026-27 Teams Schedules/<Conf>/<Team>/
  YYYYMMDD_<opponent slug>/<same>.json`, scrape_team.parse_boxscore's format, one copy per member team). The nightly
  takes a box score on disk first: the game is COMPLETE with no request, its teams rebuild, and a night with every game
  in (and no TBA games) never touches the site. A refused composite page (403) marks that night's games missing; the
  run still rebuilds and pushes.
- TBA games (tournaments) aren't in the master schedule: the nightly reads its night's composite page every time, so
  their box scores turn up there and are added; the TBA row takes the opponent's name. A tournament game against
  the host is the host's Home game and the visitor's Away game (generate_team_stats.py, neutral_host() in
  assemble_schedules.py); other tournament games stay Neutral. A played TBA game replaces its TBA row (team pages,
  FanMatch).
- One team's box score only (the other side posted nothing, or fake minutes): update_advanced_analytics takes the
  posted side's possessions for both teams and the final score for each, so both get that game's ORtg / DRtg / net
  (four factors need both sides: those skip it). Fake (placeholder) minutes don't affect possessions; the game
  counts as 40 minutes.
- Box-score rate stats (Databallr's glossary; boxRate in the page, from each player's season totals, every season):
  rTS% (TS% minus the league's), TSAdd/100 (points above a league-average shooter on the same shots per 100
  possessions on the floor), 3P rTS% (1.5 x 3P% minus the league's), 3PR (3PA/FGA), SHOTS/100, STL/100, BLK/100.
  Possessions on the floor = team possessions a game x his minutes / 40 x games (needs real minutes). Shown as
  Individual Stats -> Advanced buttons (qualifying like their base stat: TS%, 3P%, Stl%/Blk%), chart axes, and a
  Shooting & Defense Rates card on player pages (value + statewide rank).
- Forfeits: ccc_config.FORFEITS lists (date, winner, loser). The game's stats stay (players, team totals, PPG, and
  ORtg / DRtg / net from the score on the court); its result is a 2-0 forfeit everywhere a result shows (record, game
  log, team schedules, FanMatch, WAB, quads). generate_team_stats.py writes team_score / opponent_score 2-0 and
  court_score (the real one) into the game log; the ratings and points read court_score. A forfeit is left out of the
  ranked game lists (Upsets, Busts, Dominance, Tension, the play-by-play tabs). 10/29: LA Southwest (won 85-82) forfeited
  to Desert.
- Early-season minimums (2026-27; past seasons keep the full-season numbers): a full season's bar is pro-rated to
  the games so far (of a 28-game season). Charts and the individual leaderboard's rate stats: 20 GP -> 20/28 of
  the player's team's games (seasonGpMin). Players' minutes-based stats (ORtg, usage, rebound %, PER, WS...): a
  team needs 18 clean games -> 18/28 of its games (_adv_clean_needed). BPM (compute_ccc_bpm.py): 18 team / 5
  player games -> 18/28 and 5/28 of the most games any team has played. Records always show a Conference line
  (0-0 before conference play).
- Records (2026-27): typed-in schedules have none (or a preseason 0-0), so generate_team_stats.py counts them from
  the games played ("Overall (.500)": "1-1", "Conference ..."); past seasons keep the site's.
- A box score page with no teams / players (stats not up yet, or the site sent something else) is not filed as a
  game; its link is read again next run, and the page is kept as served in scrape_state/<season>/unreadable/ (local,
  gitignored) to diagnose. 10/29: Riverside-West LA and Canyons-Cuyamaca came back empty at 10:02 / 10:07 PM and were
  filed as one "Visitor vs Home" game, which hid both links (fixed: State drops such games when it loads).
- Night log: every scrape run writes scrape_state/<season>/logs/<date>_<time>_<command>.md (pushed with the run):
  the composite pages read, every game it looked at and its outcome, and for each failure why: when and how the page
  was read (browser / script, HTTP status) and what it held (bytes, title, teams, final score, stats-box tables,
  player rows, any "live stats" / "not available" text), plus where the page was kept on the PC (unreadable/). A box
  score page with no stats is read again on the same browser page after 4s and 8s more (no new request), then fetched
  once more at the end of the run (a minute or more later); both show in the log. 10/30 El Camino-Santa Barbara and
  10/29 Riverside-West LA / Canyons-Cuyamaca came back without stats though they were posted.
- The nightly also re-reads the night before's composite page when that night left games without a box score (late
  games post after the run): one more page, only then.
- Python on the PC runs in UTF-8 (PYTHONUTF8 in the .bat files and for every script scrape.py starts); the site has
  a .nojekyll (GitHub Pages serves the files as they are, no Jekyll build to break on a file's encoding).
- Playoff dates (after the regular season, late Feb on) stay off the typed-in schedules during the regular season.
- No conference games before mid-December, and never at a neutral site / tournament: typed-in schedules must not
  flag them (is_conference).
- Daily ranks (2026-27) are saved, not rebuilt: every leaderboard build writes each team's rank and the date to
  daily_ranks/<season>.json (rank_history.py; the nightly commits and pushes it). A played game shows the rank saved before
  its date (locked at tip-off); of the games to come only a team's next one shows a rank (today's). A saved day is
  recomputed only when a game dated on/before it arrives late. Past seasons keep their reconstructed daily ranks.
- WAB from 2026-27 on (calculate_wab.py / compute_wab_sim.py, ADJUSTED_FROM): every game is graded against the
  opponent's current leaderboard rating (update_advanced_analytics: opponent-adjusted, last season fading out), the
  bubble is the 48th (split: 24th) team on those ratings, and a team is listed from its first game - sensible from
  night one. Home court in a game's odds matches the ratings (3.0 per 100 in all, a quarter on each side's ORtg
  and DRtg; calculate_wab.wab_hca); earlier seasons keep the old 2.2 on each of the four (8.8 in all) so their published
  WAB holds. WAB is recomputed from scratch every night, so every game is re-graded as the ratings move off last season. Earlier seasons keep the raw per-game method (published WAB unchanged). Scouting reports read the
  season's own wab_results_<season>.json.
- SOS / NCSOS (2026-27 on): KenPom's - the plain average of the opponents' current net ratings over the games played
  (NCSOS: non-conference games). Last season enters only through the opponents' own ratings (their prior); a team
  with no games is 0.0 (SOS, NCSOS, Opp ORtg / DRtg build up as games are played). Earlier seasons keep WIN50 (compute_sos kenpom=False).
- Last season's weight (2026-27 on, KenPom's schedule from his blog; update_advanced_analytics.prior_weight /
  KENPOM_FADE): the preseason rating (last season's) counts as 5 games until the Monday after opening week (11/9/2026),
  then drops a little each day to zero on the morning of January 23 (1/23/2027): by date, the same for every team, and
  the same formula for the leaderboard, FanMatch's pregame ratings, the daily ranks and the Ratings archive (each as of
  its own morning). Earlier seasons keep the games-played decay (8 x e^(-games/10)) their published ratings used.
- Nightly opponent adjustment: scrape.py runs update_advanced_analytics.py --all, so every team's past games are
  re-graded against each opponent's current rating (ORtg/DRtg/net, adjusted four factors, SOS, Opp/Pace Adjust);
  the current season regresses to last season's rating with prior_weight(games) (fades out), past seasons unchanged.
- Conferences by season (generate_leaderboard SEASON_CONF_MOVES / _season_confs; CONFERENCES is today's): every
  load (teams, players, conference splits, RPI, four factors) groups a past season by its own conferences, checked
  against who each team played as conference games (CCCMBCA standings): 2017-18 / 2018-19 WSC East (Antelope Valley,
  Barstow, Citrus, Glendale, LA Valley, Victor Valley), LA Pierce in WSC South, Desert / MSJC / SBVC / MiraCosta /
  Palomar / Miramar together (OLD_DESERT_CONF), Cerro Coso Central Valley, Chaffey South Coast-North, Copper Mountain
  Orange Empire; De Anza Coast-South and Foothill Coast-North through 2022-23. Team folders keep today's conference.
  2018-19 schedules have no month in the date ("Sat. 16"): generate_team_stats matches them by the box score link.
  2018-19: Canada, San Mateo, Golden West, Palo Verde, West Hills Lemoore / Coalinga and Fresno had stats folders that
  were copies of their 2019-20 seasons (removed 11/29/2026); the real Cañada, Coalinga, Fresno City and Lemoore box
  scores are under 2018-19 Teams Schedules/Other (aliases in _TEAM_DIR_ALIASES_1819). San Mateo, Golden West and Palo
  Verde have no 2018-19 data (no 2017-18 / 2018-19 team played them: no program those years; LA City none before
  2023-24, Lemoore none in 2017-18). Lemoore / Coalinga folders were "West Hills Lemoore / Coalinga" (2017-18, 2019-20
  to 2023-24) until 11/30/2026: renamed to plain Lemoore / Coalinga (duplicate Other copies removed); box scores and
  schedules still say "West Hills ..." (generate_team_stats.TEAM_ALIASES, record_book.TEAM_RENAME). 2017-18 / 2018-19 PCAC was Pacific Coast-North / -South (CCCMBCA standings).
- Keys tab (KEYS_TEAMS in generate_leaderboard.py): a team with a head coach analyzes the last 5 seasons (2022-23 to
  2026-27) or the coach's tenure if shorter ("seasons"); "cur" is 2026-27 from its 5th game (last season until then).
  A team without a coach (windows ["cur"]) gets 2026-27 only, from its first game. Rebuilt every run.
- Charts: player bubbles show one letter per name and hyphen piece (John Paul Ozumba JPO, Jaxon Rous-Smith JRS),
  suffixes dropped, at most 3.
- Last 5 / Last 10 (leaderboard scopes, charts, player pages, Moorpark lineups, the possession tracker's splits) are
  empty until a team has played 5 / 10 games that season: never fewer games, never last season's.
- FanMatch's played games (2026-27 on): the pregame nets, expected margin and win probability come from
  opponent-adjusted ratings as of each game's date (_sl_adjusted_pregame: KenPom-style, last season's final ratings
  regressed 30%, weighted exactly as the leaderboard's prior, update_advanced_analytics.prior_weight; it was a fixed 3
  games), not the running ratings the older seasons keep. Backtest (2024-25, 2025-26): 78-79% of
  winners, 9.7-9.8 pts off the margin vs 76-78% / 10.8-11.3; Torvik-style recency / blowout weighting didn't help.
  Feeds Upsets, Busts and the box score chart's pregame odds.
- FanMatch lists every scheduled game; it projects one only when both teams have played MIN_PROJ_GAMES (5) games
  that season (generate_leaderboard.py).
  python3 build_master_schedule.py         # -> master_schedule.csv/.xlsx/.html (every game once; rows colored:
                                           #    Moorpark gold, Moorpark opponents vs each other blue, other opponent games red)
- List all teams:
  python3 scrape_team.py --list-teams
- Scrape a single team:
  python3 scrape_team.py --teams <TeamName>
- Scrape multiple teams:
  python3 scrape_team.py --teams Team1 Team2 ...
- Scrape all WSC North teams:
  python3 scrape_team.py --teams Moorpark Ventura "Allan Hancock" Cuesta Oxnard "Santa Barbara" "LA Pierce"
- Scrape all teams:
  python3 scrape_team.py --all
- Generate stats for all teams:
  python3 generate_team_stats.py --all
- Update advanced analytics for all teams:
  python3 update_advanced_analytics.py --all

## Folder Structure
- ../index.html: the published leaderboard (generate_leaderboard.py writes it to the repo root, which GitHub Pages
  iPhone / iPad portrait (up to 1024 px wide): the sidebar is a slide-out drawer behind a top bar (☰, toggleNav; the bar
  names the section showing), the main tables pin the name column while the stats scroll, and wide tables / panels
  scroll inside the page (no sideways page scroll on any section at 320-1280 px). iPad landscape and PC keep the
  fixed sidebar. The mobile CSS is the last block of the page's first <style>.
  serves; ../wsc_north_leaderboard.html only redirects there). The page is the redesign (light theme, left sidebar).
- ../season_data/*.js (lazy-loaded per-season data) and ../team_logos/: written next to it; must stay beside it
- 2025-26 Teams Schedules/<Team>/
  - schedule.json
  - YYYYMMDD_opponent/ (box scores)
- 2025-26 Team Statistics/<Team>/
  - season_stats.json
  - player_stats.json
  - team_summary.json
  - game_log.json
  - advanced_analytics.json

## Key Conventions
- Eligibility (12/3/2026, the user's rule): a player can show up in THREE seasons, at one school or split across
  schools, not just two. Anyone who
  played in 2021-22 got that year back (COVID), and some players take a medical redshirt: commonly a season in which
  he played under 30% of his team's games doesn't count against him (so he can be a freshman again the next season). A third season is a real
  career, never a shared name or a data error (record_book.MAX_CAREER_G 108 / 3 seasons; Hall careers and Freshman /
  Most Improved checks must allow it too). Never assume a 2-year career limit.
- Team and player names are case-sensitive and must match CCCMBCA listings.
- All scripts are run from the project root.
- Output files are overwritten on each run.

## Practice Tracker (two copies, kept identical)

The practice tracker ships as two byte-identical files:

- `tracker/index.html` — what GitHub Pages serves, with `tracker/pt_data.json` beside it
- `Neural Network - Codex Optimized/practice_tracker.html` — the local editor copy

They are the same app. The only difference is that `pt_data.json` sits next to the
published one, and `loadPublishedData()` treats that file's presence as "this is the
published site": it sets `_publishedMode` and hides Live Tracker, Publish and Backup.
**Never put a `pt_data.json` next to the editor copy** — it would turn it view-only.
The editor copy's data comes from `localStorage`.

Edit either file; a `pre-commit` hook runs `tools/sync_tracker.py` and copies your
change to the other one automatically. It infers the direction from which side you
changed, and refuses the commit only if both were edited to different content. Run
`python tools/sync_tracker.py --check` to test for drift without writing anything.
(The hook lives in `.git/hooks/` and is not cloned — reinstall it after a fresh clone.)

Publishing data is separate: the ↑ Publish button downloads `pt_data.json`, which you
commit next to `tracker/index.html`. GitHub Pages serves it with `max-age=600` behind
a CDN, so the fetch carries a `?v=` timestamp to force a fresh copy; `index.html`
itself cannot bust its own cache and will trail a push by a few minutes.

## Agent/LLM Guidance
- Always run the full pipeline (scrape → stats → analytics) for up-to-date results.
- Validate output files after each step.
- When adding new teams or seasons, update folder structure accordingly.
- If you encounter errors, check for missing or malformed JSON files in the schedules/statistics folders.

## Checking, publishing and weekly checks (12/24/2026)
- **Verify skill** (`.claude/skills/verify/SKILL.md`), run before every PR that changes the site, tracker, reports or
  pipeline: `generate_leaderboard.py --fast` (about 2 min), `node tools/verify/smoke.js` (leaderboard + tracker in
  Chromium: every season's conference list, every view and Misc tab, each Team Stats mode's team click, a play, Set
  score, every tracker tab; fails on any JavaScript error), `python3 tools/verify/report_check.py` (builds reports, checks
  the Advanced tables sit on one page), then `/code-review`.
- **Rebuild after merge**: `.github/workflows/rebuild.yml` runs `python scrape.py rebuild` on GitHub when a PR merges
  to main (and by hand from the Actions tab). It reads only the repo: no request to the state site. It pushes the
  built site like the PC does.
- **Two builders (the PC and GitHub)**: on the PC, `rebuild` first pulls GitHub's changes (git refuses without harm
  if they'd touch tonight's unsaved files), so it builds on top of GitHub's last build and the push merges cleanly;
  any conflict still stops the push as before. On GitHub, publish() doesn't push if main moved during the build (a
  scrape or another merge pushes or queues its own build), and the job fails if a build step failed or the push or
  fetch failed. `rebuild` exits 1 when nothing could be pushed. Build caches and __pycache__ are in .gitignore.
- **Weekly checks** (tools/weekly/, read the repo only): `data_health.py` (next opponents without a report, games
  missing a box, schedule copies that conflict, roster gaps, .bak files) and `south_resume.py` (the South
  non-conference resume check-in: 8 measures ranked within the South, average rank, adjacent head-to-head tiebreak).
- Rules and principles moved out of this file: root CLAUDE.md (index), docs/SECURITY.md, docs/PRODUCT.md,
  docs/DESIGN.md.

## Player skill projections (12/24/2026)
- `compute_player_projections.py` (in `scrape.py rebuild` before the leaderboard; `--all-seasons` writes every
  season, `--refit` refits): each player's 12 skills projected from his career (this season plus last season with
  the same team), EvanMiya-style. Per possession or per chance; each game divided by (what that opponent allows /
  league)^beta; game weight 0.5^(games since / half-life); a prior at his position group's average worth k chances
  (3P% moved by FT%); last season's games carry returners' typical one-year change. Half-life, k, beta and b are fitted
  per skill (internal_data/player_projection_params.json) by predicting the last 40% of each player-season in the
  three previous seasons from the first 60%: every skill beats the season-so-far rate (25-55% less error). 3P% and FT%
  don't weigh recent games more (infinite half-life); 3PT volume, assists and rebounding react fastest.
- Output internal_data/player_projections_<season>.json: "Team|Name" -> g (G/W/B from player_positions), gp, s
  (skill -> [projected vs average opponent, vs a top-25 defense, this season raw, weight]), c (earlier seasons' raw
  rates, current season only).
- generate_leaderboard.attach_projections (after the cached loads) puts sp / s25 / sr / sg / sc on each player.
  The player page's Skill Grades card becomes Skill Projections (lollipop chart sorted by percentile, grade tiles,
  Expand: vs average opponent, vs top-25 defense, this season, last season, career line; vs position group or vs
  all). Individual Stats -> Mode -> Skills: every player's grades / percentiles / projected values, strengths (75th+)
  orange, weaknesses (25th-) blue, sortable, follows the region / conference / team filters.

## Schedule sync keeps played games the site drops (12/24/2026)
- The state site's San Diego Miramar page stopped listing its 12/21 game with Moorpark, and the 12/22 nightly
  rewrote Miramar's schedule.json from that page, so the row vanished (stats kept it: they come from box scores, but
  the team page, the tracker and the game's Neutral location read the schedule; the ratings counted it as a Miramar
  home game). The row is back, and `sync_team` now keeps a row the page leaves out when it has a result and its box
  score is saved for that team, unless the page lists any game that day (then the page wins). It prints
  "kept <date> vs <opp>". No change to what is fetched or how often.

## Typed-in games reach the live schedules; three schedule fixes (12/24/2026)
- The live schedules ("Teams Schedules") are made once from the typed-in ones (seed_from_typed), so a game typed in
  later never reached them. `sync_typed_rows` (scrape.py; runs before rebuild, nightly, day, missing and game; no
  requests; in rebuild it runs after the pull) adds a typed game on a day the live copy has nothing, but only when the
  game's box score is saved for that team: the row gets the box's result and link, so sync_team keeps it. A typed game
  with no box is left to the site's page (a cancelled game doesn't come back). A day where the live copy has another name (a
  different team, or a placeholder such as "Cabrillo Tournament") is only listed as "check: ...": renaming it would
  split it from its box folder and ledger entry, which use the old name.
- LA Southwest: 11/27 vs Ventura (W 87-72, Condor Classic @ Oxnard) added; Ventura's box was already saved for both.
- Santa Monica / Cerritos: they played 12/5 (Cerritos 82-75), not 12/4. Santa Monica's page had listed the game as
  "Citrus College Classic", plus two 12/4 placeholders. The 12/4 rows are gone (schedules, ledger, master); the 12/5
  game is keyed 20261205|cerritos|santa_monica|1, Santa Monica's box folder is 20261205_cerritos, and Cerritos now
  has its own copy (20261205_santa_monica) and the win. Santa Monica's page still says "Citrus College Classic", so
  scrape.py's PAGE_OPPONENT_FIXES maps that label on that date to Cerritos (add an entry there for any such game).
- Still placeholders, listed by the check: Columbia 12/4-12/6 and Foothill 12/4-12/5 (Cabrillo tournament).
- Fresno 12/15 vs Moorpark (both box copies): starters #1, #5, #11, #24, #25 marked; #25 Harveer Singh added with
  1 minute and no other stats (the user: checked out after a minute, never returned).

## BPM 2.0 table lists every player with a BPM (12/25/2026)
- The BPM 2.0 category showed only players over the strict minutes bar (`qualifies_minutes` in
  internal_data/ccc_bpm_<season>.csv, about 285 of 844 this season). `_load_bpm_rows` now also reads the rest as
  `bpm_x` = [games, OBPM, DBPM, BPM, VORP] (null for qualifiers, so rows stay packed); only the BPM 2.0 table uses
  it, listed after the qualifiers with games marked * obpm / dbpm / bpm / vorp
  stay qualifiers-only, so awards (Engine / Anchor), charts and grades don't change.
- Still no BPM: fake-minutes players (no real minutes) and teams with no strict box scores in compute_ccc_bpm.py
  (2026-27: Cuesta, Sacramento City, Diablo Valley, Marin).

## True Shot Battle (12/25/2026)
- Murray State's locker-room board: true shot attempts TSA = FGA + FTA (whoever gets more won the battle); goals
  opponent PPP <= 1.00, forced TO% >= 20, DReb% >= 73, fouls under 16; kill shot = a 10-0 run (counted once when a
  run reaches 10 unanswered points).
- Leaderboard team page: a True Shot Battle card under Form (All / Last 10 / Conf): TSA edge bars, record when the
  battle is won / lost / tied, each goal's hit count and records, and a game-by-game table. Data: game_ratings "tsb" =
  [FGA, FTA, OREB, DREB, TO, PF] for the team, the same for the opponent, then 10-0 runs for / against (null without
  play-by-play), built in generate_leaderboard (every row has the key). Possessions FGA - OREB + TO + 0.475 FTA.
- Kill shots: generate_leaderboard._kill_shots(season) from "<season> Play by Play/" (score columns; names matched on
  the file name, since the play-by-play writes "MTSANANT", "College of Marin"); a Moorpark game without one from the
  newest tracker season export internal_data/tracker/mbb_season_*.json (team "a" = Moorpark; 12/25 export: Fresno
  12/15). 2026-27 only (no play-by-play saved before); about half of 2026-27's games (the other files hold only
  half-by-half boxes). Tracker and state play-by-play agreed on all 14 Moorpark games they share.
- Possession tracker (v2026.12.25.1): Report -> True Shot Battle card (this game from the tracked plays, the stat
  sheet's numbers where it has them; the tracker's own possessions; killshotCounts for 10-0 runs). Rosters -> TSA
  battle tab (the team's season from its leaderboard file: export_ratings.team_schedule adds "tsb" to each game).
- Rosters picker: a tournament's field shows only while that tournament has a game today or later on our schedule,
  and "Other saved rosters" only lists the team open, so teams we can't meet anymore (CCSF from the San Bernardino
  Tournament) are gone from the list. Saved rosters stay on the iPad.

## Player Overall Grades (12/26/2026)
- Player page, above Skill Projections: Overall / Offense / Defense (BPR / OBPR / DBPR), then Scoring Volume (projected
  pts/100), Rebounding (projected OR% and DR% averaged), Playmaking (projected AST% minus TO%) and Court Impact
  (adjusted team efficiency margin on the floor, bpr_aem). Grade, percentile and rank in the state among every player
  with 5+ games that has the number (BPR only exists where play-by-play does, so its pool is smaller). Seasons without
  BPR show no card. __ppOverallGrades in generate_leaderboard.py.

## Resume Quality split on the WAB table (12/26/2026)
- WAB = Resume Quality (wins above a team on the at-large cutline, #24 in the region, against the schedule). The WAB
  table adds Record, Win Quality (sum over wins of 1 - the bubble team's chance), Loss Quality (sum over losses of -
  its chance) and Expected Bubble Wins (sum of its chances; wins - this = WAB), divided from WAB by a rule; hovering
  Win / Loss Quality lists each game's value.
- calculate_wab.calculate_wab_for_team(detail=list) fills one row per rated game; compute_wab_sim.py saves wq, lq, ebw,
  w, l and gd ([date, opponent, H/A/N, W/L, value]) in wab_sim_split24_<season>.json (nightly for the season).
- Past seasons: filled only where a fresh run gives the saved WAB exactly (2016-17, 2017-18). 2023-24, 2024-25 and
  2025-26's saved WAB no longer matches a fresh run, so they stay as they were and show "—" for the split.

## VORP per a 28-game season (12/26/2026)
- compute_ccc_bpm.py: VORP = (BPM + 2.0) x share of team possessions x team games / 28 (SEASON_GAMES, our regular
  season; was the NBA's 82). A full regular season = 1, playoff games add to it (34 games at most without a bye).
- Every season's saved vorp_style (internal_data/ccc_bpm_<season>.json / .csv) rescaled by 82/28; nothing else in the
  files changed, and a fresh 2026-27 run matches. 2025-26's #1 is 11.45 (NBA 2025-26 #1: Jokic 9.19).

## Stat explainers on Individual Stats > Advanced (12/26/2026)
- Each stat's view has a header (full name, short label) and an i button that opens a pop-up: What it is / Where it
  comes from / What it measures. Text lives in ADV_INFO (generate_leaderboard.py, next to ADV_CATS); a new
  ADV_CATS stat needs an ADV_INFO entry (fillAdvHead hides the i without one). Closes on x, outside click, Esc or a
  stat switch.

## BPR tab: Box ratings, Indispensability, MVP Score (12/26/2026)
- Individual Stats > Advanced > BPR now shows only box-score numbers: Box OBPR, Box DBPR, Box BPR, Indispensability,
  MVP Score, then Pos / Role. OBPR / DBPR / BPR, on-court possessions, Adj EM and +/- (play-by-play) are off the tab;
  the fields stay on player rows (the player page's Overall Grades use them).
- generate_leaderboard._load_box_value: every player in ccc_bpr_<season>.csv with box ratings (not only BPM
  qualifiers), joined to ccc_bpm_<season>.csv for min_pct (his minutes / his team's over all strict games, so missed
  games count as zero) and Pos / Role.
  Indispensability = (Box BPR + 2.0) x min_pct / 100, / the state's top (5+ games) -> top 1.00, below replacement < 0.
  MVP Score = (Indispensability + Box BPR / the state's best Box BPR) / 2, / its top -> top 1.00.
  Listed: 5+ games (and the leaderboard's usual 30%-minutes rule). Default sort MVP.

## FanMatch matchup Preview (12/26/2026)
- FanMatch rows get a Preview link (both teams rated) opening an EvanMiya-style pop-up (openMatchup in
  generate_leaderboard.py): score / win prob / points per poss / line / O/U / possessions (FanMatch's own
  projection, _sl_upcoming, from the ratings now: HCA 3.0, logistic scale 10), Score Calculation (baseline, home
  court), Tale of the Tape (rank, offense, defense, tempo, schedule, momentum = last 5 game nets vs season,
  consistency = spread of game nets, kill shots for / against per game), and each team's 8 most-played players (Box
  OBPR / DBPR / BPR, minutes, Scoring Volume / Rebounding / Playmaking grades from the Overall Grades). No injury
  report. If the FanMatch model changes, change MP_HCA / MP_WPS and the formula there too.

## BPR tab filters (12/26/2026)
- Above the BPR table: possessions used (TotPoss, 0-500), Position and Offensive Role (two-handle sliders, whole steps
  1-5; handles may pass each other; a player counts as the whole number below his rating, 1.00-1.99 = 1, 5.0 = 5),
  Class. TotPoss = Dean Oliver's 100 x PProd / ORtg (attach_win_shares_per, before pprod is dropped); teams without
  real minutes: FGA + 0.44 FTA + TO (tp_est = 1).

## Team Stats split changes (12/26/2026)
- Team Stats (Basic) with any split but Full Season: under each per-game number and percentage, its change from the
  full season (green = better, red = worse; TO: fewer is better). The baseline is __splitBasicRow over every
  box-score game (split 'full'), so GP is counted the same way on both sides; the roster's own full-season row counts
  GP differently and must not be the baseline. No change for a percentage with no attempts in the split.

## Conference flags audit (12/26/2026)
- South Coast crossover games (North vs South division) are NOT conference games: is_conference false for all of
  them (the site starred a few). Each division plays a 10-game double round robin.
- Games the site left without its conference star but that complete a double round robin are flagged true
  (San Diego Mesa, Glendale, Antelope Valley, Santa Monica and their opponents). Long Beach vs LA Valley (12/18)
  unflagged (LA Valley is WSC South).
- Left as is: Sierra plays Diablo Valley and Modesto once; Imperial Valley and San Diego Miramar play once (both
  files agree).
- Removed duplicate "Miramar" rows (San Diego Mesa 1/7 and 2/5, Southwestern 1/29) that sat next to the real
  "San Diego Miramar" row on the same day. If a nightly scrape brings them back, remove them again.

## RSOS: Remaining Strength of Schedule (12/26/2026)
- update_advanced_analytics.py compute_sos (2026-27 on): team.rsos = SOS (average current opponent net) over the games
  still to play: every in-system opponent in "<season> Teams Schedules" with no result, dated today or later
  (_remaining_opponents). rsos_games = how many. None when no games are left.
- Leaderboard: RSOS column left of NCSOS on Team Stats (no games left = "-", sorted last); team page Strength of
  Schedule card gets a "Remaining" row with the games left. Past seasons: no row, column shows "-".

## BPM strict games: own minutes only; team page Projections (12/26/2026)
- compute_ccc_bpm.py and compute_bpr.py (box prior) accept a game when the TEAM's own minutes are real (190+); the
  opponent's minutes are checked (within 15) only when they are real too. The opponent line feeds possessions and
  points allowed only, never minutes. Before: 78 teams with BPM; after: 81 (Cuesta, Sacramento City, San Joaquin Delta).
- Team page: a "Projections" card under the header (current season, projected games left): Projected Record and
  Projected Conf Record = record now + the expected wins (FanMatch win odds summed, rounded); SOS and RSOS ranks.

## Team Identity card (2026-12-27)

The team page shows "<Team> Identity" under the True Shot Battle card, current season only (hidden for past
seasons). team_identity.py builds it at build time (`build_identity(players, teams)`, called in generate_html; a
failure prints "Team Identity skipped" and drops the card) and the page draws it with `__tdIdentityHtml`.
- Offense / defense identity: two-stat styles (e.g. Three-Point Shooters = many threes + makes them). Offense needs
  both stats at the 50th percentile or better; defense needs both in the top third. Otherwise the best single trait,
  or "No Standout" below the 50th. Strong 0.8+, Leans 0.65+, else Slight. Grade from the ortg / drtg rank (Elite 1-10,
  Very good 11-25, Good 26-40, Average 41-60, Below average 61-80, Poor). Opponent 3P% is pulled halfway to the state
  average (it behaves like luck).
- Strengths (top 20%) and weaknesses (bottom 20%), ordered by how much each separates the bottom quarter of the state.
  "Fouls a lot" is a grey style note: fouling is not linked to losing.
- Iso: bottom 30% in assisted baskets and a regular at 24%+ Poss who takes 25%+ of the team's free throws or points
  ("Iso: X goes at defenders"). With no such creator: bottom 20% in assists and the top two regulars both at 21%+
  Poss = "Iso by committee".
- Approach (Go-To Guy + Sidekick / Efficient Cast, Big Two / Three, Balanced, Top-Heavy, ...) from the regulars' %Poss,
  ORtg and PRPG!, with Top-heavy / Spread from the top two's share of team possessions. It names the regulars at 20%+
  Poss.
- Roles use the user's possession tiers and colours (small square next to the label): Go-to-guys >28%, Major
  Contributor 24-28, Significant Contributor 20-24, Role Players 16-20, Limited Roles 12-16, Nearly Invisible <12,
  Benchwarmer under 10% of minutes. Fake-minutes teams use the estimated %Poss / ORtg / PRPG!.
- Size: frontcourt = the 3 tallest of the top 8 by minutes (roster height_in + height_adjustment_in). "Below its
  size" when a rebounding / blocking stat is 1 SD under what its height predicts.
- Trend: opponent-adjusted margin, last 10 vs the rest (second half under 14 games): Hot +8, Cooling -8. Consistency:
  detrended SD, bottom / top quarter. vs. Talent: talent (average height, FT%, top-3 adj_pts_per100 from ccc_bpm) vs
  effort (rebounding vs size, steals, opponent assist rate); Overachiever / Underachiever at +-5 net vs talent.

## Game Explorer tab (2026-12-27)
Sidebar tab between Universe and Miscellaneous (generate_leaderboard.py: `#explorer-view`, the `gx*` functions, `.gx-*` CSS).
Runs in the browser from the season box files (season_data/boxes_<key>.js via ensureBoxes); nothing new is built.
- Teams or Players; Filter By Criteria (stat ≥/≤ value rows, plus shortcuts) or Highest By Stat (Highest/Lowest, N up to 500,
  plus optional filter rows such as minutes ≥ 20). Season select (one season or All).
- Narrow by conference, opponent conference, team, opponent, player name, wins/losses. Conference comes from TEAM_DATA;
  teams not in it read "Out of state".
- Results: Year, Box (opens renderBoxScore), Date, Team, Opp (@ = away), Tm/Op score, Player, MINS, then the searched stats;
  "Add a column" adds any stat. Under it a Grouped table (Player/Team/Season: games, W, L, Win%).
- Percent stats are typed as decimals like the reference site (0.60 = 60%; GX_PCT lists them; __gxThr scales to the 0-100 values). Player rate stats in Highest By Stat skip cameo games
  (under 5 FGA+FTA and under 15 minutes). Minutes show "—" for teams whose box minutes total under 150 (fake minutes).
- The table sizes to its content (not full width). Under the headers: search boxes for Team/Opp/Player and a Min box per stat
  column (gxF; gxBody re-renders only the rows). (S) marks starters. Team names link to the team page; players link to
  the player page for the active season.
- Single Game / Season switch (gxScope): Season rolls each team's or player's games into one row (__gxSeasonAgg):
  counting stats per game, percentages from season totals, rate stats weighted by possessions (teams) or minutes
  (players); GP and W-L columns; Highest By Stat in Season needs 5+ games unless a Games Played filter is set.
  Season-mode "Categories in Double Figures" counts double-doubles; "Started" counts games started.
- Only games between California community colleges (that season's leaderboard team list, TEAM_DATA / TEAM_DATA_<yr>):
  4-year JV and out-of-state games are left out.
- Outlier check, every season (__gxBadBox): a game is left out when either team has under 50 possessions, a rating
  over 300, or made shots + free throws that miss its final score by more than 3. About 4-6% of games per season
  (12/28 counts: 1617 71, 1718 79, 1819 45, 1920 62, 2122 89, 2223 53, 2324 58, 2425 37, 2526 55, 2627 93).
  Example: Merced at Coalinga 2/11/2026, Merced's box has 36 FGA, 24 OREB, 0 fouls (Synergy: 58 FGA, 14 OREB,
  14 fouls) = ~22 possessions, ORtg 315.
- Universe chart: clicked team names are 9.5px, normal weight (were 11px bold).
- Skipped rows: team-total rows listed as players ("TM TEAM", "Team", the team's own name) and boxes with under 5 player rows.
- Not in the box data, so not offered: points in the paint, fast-break and second-chance points, fouls drawn, plus-minus,
  technicals, height.

## Score fix: San Mateo 90, Shasta 52 (12/18/2026) (2026-12-27)
The state site posted this Tristan Hill tournament game as 90-0 with only San Mateo's box (ledger: PARTIAL, missing
Shasta). The user gave the real score, 90-52. Fixed by hand in both team schedules (2026-27 Teams Schedules) and both box
score copies (score only; Shasta's players are still missing). The Schedule Screenshots copies still list the game as TBA.
A re-scrape of this PARTIAL game while the site still says 90-0 would put 0 back: check it after the next scrape.

## Box fixes from Synergy (12/28/2026)
- 2025-26 Merced at Coalinga 2/11/2026: Merced's side of the stored box (36 FGA, 24 OREB, 0 PF, MIN 1) replaced with
  Synergy's (27-58 FG, 5-20 3P, 11-18 FT, 14 OREB, 17 TO, 14 PF = 70). Coalinga's side and 62 were right (Synergy is
  2 short: the camera missed Alvez's 18:44 layup).
- 2025-26 Moorpark vs Hartnell 1/2/2026: Hartnell's side (10 TO against Moorpark's 14 steals, 0 PF) replaced with
  Synergy's (22-49 FG, 3-15 3P, 13-19 FT, 3 OREB, 20 TO, 15 PF = 60). Moorpark's side kept (the official box).
- Both copies of each box changed; 2025-26 team stats and advanced analytics rebuilt.
- Still open: Moorpark at Oxnard 2/18/2026, final 80-54 but Moorpark's box (and Synergy) add to 74.

## O / Q availability and X Factor labels (12/28/2026)
- export_ratings.status_labels decides all three from the team's box scores on every build, so they clear the first
  build after a player plays again.
- O (red) = missed the team's last 5+ games that have a box; Q (gold) = the last 2-4. Only players with 12+ min or 5+ pts
  a game; games with no usable box (fewer than 5 player rows for the team) don't count either way. Leaderboard only:
  p["st"] on the current season's players (generate_leaderboard.py, after attach_badges), shown as the first icon after
  the name (__stIcons in __bdgIcons), with a hover note that says to verify independently. Not on the tracker or reports.
- X Factor (12/29, backtested): not a top-3 scorer, 5+ games, and 15+ pts in at least 15% of his games, the share
  pulled toward the role-player average (6.9%) over 4 games: (n15 + 4 x 0.069) / (games + 4) >= 0.15. Constants XF_*
  in export_ratings.py. 62 players on 12/29. A regular tracker label (team files' row["labels"], first; plain gold)
  and in the scouting reports; in the Labels guide.
  Backtest (scratch scripts, not in the repo): every clean box 2016-17 to 2026-27 (12,013 games; dropped: <5 players
  a side, <50 poss, made shots off the score by 4+, one team not CCC). Role player = not top 3 by ppg going in. Nights
  = a top-3 scorer sat, or he took 1.5x his usual FGA (min 7). Burn = 15+ pts on TS 53%+. Built on 2016-22, tested
  on 2022-27. Findings: role players get +0.8 FGA and lose ~1 TS point when a star sits; the share of 15+ games
  predicts best (AUC 0.66; count 0.65, season TS 0.57, stats model 0.61); who the big games came against doesn't
  matter (1 prior 15+ game vs good/middle/weak: 20.6/20.6/20.5%); adding a TS bar only trades size for accuracy.
  Held out, star sat: flagged 24% burn vs 10% average (old weighted rule 19%); stars played: 51% vs 27% (old 42%).
  The old rule (one big game vs a top-25 / 3-toughest team, TS 52%+) is gone.
- Gone Off / Shot Hunter (12/29): two more role-player labels under X Factor (same role-player rule, 5+ games, not O).
  Gone Off = has scored 15+ but isn't X Factor. Shot Hunter = no 15+ yet but 5+ FGA a game or 6+ over his last 3,
  never on a Help off player (XF_FGA, XF_FGA3). Backtest, role players on star-out / extra-shot nights, 2022-27:
  burned 34% (X Factor) / 22% (Gone Off) / 17% (Shot Hunter) / 8% (none); together 82% of burns. Hole checks: same
  player as "G 22 Name" in some boxes (2-18% of box files a season; 524 in 2025-26) split his games: status_labels
  now strips it (also fixed O/Q); the backtest rerun on merged names didn't change any result. Blowout 15+ games
  predict like close ones; early season (games 6-10) is weaker; vs Moorpark flagged 46% vs 18% (35 nights); the 4th
  scorer burns 25% and is mostly covered by Gone Off.
- Labels that disagree (12/29, export_ratings.no_help_off, team_file and the scouting reports): X Factor or Efficient
  role player -> no Help off; Help off -> no Gone Off / Shot Hunter (under-5-ppg starters with those burned 12-13% in
  the backtest, near the 8% of no label; 6 players statewide on 12/29); Inefficient volume -> no Shot Hunter.
- Inefficient volume for bench chuckers (12/29): players too low in minutes to be ranked (no ineff_vol composite) get
  it at 24%+ usage, TS under 45% (IV_LOW_TS), 25+ true shot attempts, and count as "plays" for the labels even under
  4 ppg. From Moorpark's 12/21 game: San Diego Miramar's Luca Anzaldu-Bertholdo (33% usage, 37% TS, 6 min) had no
  label and went 2-9. Backtest (role players, 5+ shot nights, 2022-27): under-45% shooters shot 49-50% those nights,
  0.7-0.9 points per 10 shots below an average shooter, 14-15% bad nights (8% for 60%+ shooters), half as likely to
  score 15+. A bad night itself is mostly luck (best predictor AUC 0.58). 8 players added on 12/29.

## BPR Role filter in fifths (12/28/2026)
- The BPR tab's Offensive Role slider (__bprFifths) steps through fifths of the season's players with a box BPR,
  ranked on bx_role (1 = the most creating fifth, 5 = the least). BPM 2.0's Role bunches near 3 (each team averages 3,
  small samples pulled toward 4): with whole numbers, 5 was empty (top Role 4.6). Ties on the one-decimal values make
  the fifths uneven (133/115/87/160/161 on 12/28). Position keeps whole numbers. The Role column shows the BPM value.

## Updating This File
- Update this CLAUDE.md whenever you add scripts, change folder structure, or update workflows.
- Keep instructions concise and actionable.

## See Also
- Terminal Commands README.md for more detailed usage examples.
- Add additional rules or skills in `.claude/rules/` if the project grows.
- Possession tracker team files (pt2_team_files, ~2.5 MB for 25 teams) live in IndexedDB ('gt_files' store), in memory
  as TF_MEM once TF_READY resolves; an old localStorage copy moves over on first open. Safari gives the whole site
  ~5 MB of localStorage (game, practice and possession trackers share it): 12/5/2026 "Could not save — storage is
  full" came from that cache. Keep anything big out of localStorage.
- Team Stats modes (12/11/2026; the Offense / Defense toggle is gone, the Mode dropdown picks the table, showTeamSub):
  Advanced (ratings, Opp / Pace Adjust, SOS, NCSOS, Luck; no four factors), Basic (per game, Opp PPG), Four Factors
  (Record, Conf, Tempo, ORtg, DRtg, Net, then Offense eFG% / TOV% / OREB% / FTR and Defense Opp eFG% / DREB% / Opp TOV% /
  Opp FTR: the old Defense table, team-defense-leaderboard), Adv. Offense (13) and Adv. Defense (13 rates mirroring it:
  Opp TS% / 2P% / 3P% / FT%, Opp AST% (opp_ast_pct, same measure as each builder's ast_pct), Opp TOV%, STL%, BLK%, HKM%,
  DRB%, Opp FTA Rate, Opp 3PAr, PF Eff; no raw counts). The opponent per-game table (team-basic-defense-view) is no
  longer shown.
- Team page Basic table game splits (12/11/2026): a dropdown beside Basic / Advanced (Full Season, Wins, Losses, Home,
  Away, Neutral, Away + Neutral, Conference (W / L / Home / Away), Non-Conference (W / L), Last 5 / 10, Quad 1A / 1 / 2 /
  1+2 / 3 / 4: GAME_SPLITS) rebuilds the per-game lines in the page from that season's box scores (GAME_BOXES, loaded
  on demand; __splitTeamGames / __splitBasicRow); quads by the Misc -> Quads rule on the opponent's current net rank.
- Jersey 00 (12/11/2026): box scores write some 0s as 00 (Derek Peterson, West LA, #0 in some, #00 in others), so 00
  shows as 0 unless a different player on the team wears 0: leaderboard jerseys and box scores (_single_zero), the
  play-by-play lineups (compute_pbp_lineups._zero_jerseys), the typed-in rosters (season_rosters, which also drops
  padding: Santa Ana's "03" is 3) and the scouting reports' numbers.
- Charts: a grey double-arrow crosshair at the plotted points' average on each axis, behind the bubbles (.chart-avg).
- Charts Stats Scope game splits (12/11/2026, every season): Wins, Losses, Home, Away, Neutral, Away + Neutral,
  Conference W / L / Home / Away, Non-Conference (W / L), Quad 1A / 1 / 2 / 1+2 / 3 / 4, beside Full Season / Conference
  Only / Last 5 / 10 / Playoffs. Built like Last 5 / 10 (load_subset_teams / load_subset_players over the split's games,
  build_splits; quads on the opponent's net rank in that season's ratings) into season_data/splits_<key>.js (lazy,
  ensureSplits; qualified players only, ~2-5 MB a season). Players qualify in every game-subset scope with 75% of
  their team's games in it (Conference Only's rule; the 20-game minimum emptied past seasons' Last 5 / 10).
- Misc -> Rate (12/11/2026, EvanMiya's CBB Team Ratings, build_rate_rows, every season): each game's offense and
  defense against what the two teams' ratings expect (home court 0.75 a side) -> offensive / defensive Opponent Tilt
  (slope on the opponent's net) and Pace Tilt (slope on the game's pace minus the team's usual), shrunk as if
  RATE_TILT_K = 8 games sat at the league, centered on it. O-Rate / D-Rate = offense / defense above average plus the
  tilts against its peers (RATE_PEERS = 5 ranked above and below: their net and tempo); Net = O-Rate + D-Rate; then
  neighbours swapped until each team is predicted head to head (both teams' tilts) to beat the one below it (so Net
  can sit slightly out of order). Columns: Change (net, last 30 days, current season), Opp / Pace Tilt bars, kill
  shots (KS/G, KSA/G, margin, totals; current season's play-by-play), True Tempo, Off / Def / Tempo / Resume (WAB) /
  Home ranks (home minus away vs expectation, 2+ of each). No preseason columns (the user's call); no injury /
  eligibility / roster grade (no data). Team badges after the name (RATE_BADGES): Volatile / Consistent (top / bottom
  15% game-to-game swing, 8+ games), Hot Streak / Bad Recently (last 5 vs expectation top / bottom 20% and 3+ / 2-
  wins; 12/11: 15% and 4+ / 1- gave 7 / 10 teams), better / worse recently (last 5 vs the rest, top / bottom 15% and 5+ per 100, 10+ games), Cinderella
  Candidate (Opp Tilt top 15%, outside the top quarter). Volatile shows 💥 (12/11: was a roller coaster), Consistent 🔒 (was a target). The Rate table fills the page width.

- Possession tracker: no quality-game cut (12/11/2026, the user's call). Players' season lines (shooting, per-40,
  FT%: floor flags, Closing FTs, Best 5), the lineup rankings' season side, assists / blocks and the situation
  records count every game (the Adjusted file's playerSeason "all" line). Eric Kubel read 7-13 FT in 4 quality games
  and was flagged Bad FT while 20-28 on the season. Opponents use their all-games line. The Runs page keeps its
  optional "Season · quality opp" button.
- Scouting report Team Profile (12/11/2026, generate_opponent_report.page_profile, its own page right after the cover):
  the leaderboard's Rate tab for the team (generate_leaderboard writes the current season's rows to
  internal_data/rate_rows_2026_27.json, gitignored, every build): rank / offense / defense / record + resume / last 30
  days / home court boxes; True Tempo, Opponent Tilt, Kill Shots Margin, Pace Tilt, Momentum (last third of games vs the
  rest, against expectation) and Consistency (game-to-game swing) sliders, rank 1 at the right; What Stands Out (badges
  and any measure in the state's top / bottom fifth, descriptive only); top 8 players by BPR with BPM position / role,
  40+ possessions in play-by-play games (PROFILE_BPR_POSS). Skill grades stay off the report (the user's call).
- Player page Skill Grades (12/11/2026, __ppSkillGrades, after Shooting & Defense Rates, every season): 13 tiles, each
  skill's percentile among the season's qualified players (q, 5+ games, 10+ MPG) as a letter (A+ 98, A 96, A- 93, B+ 87,
  B 78, B- 68, C+ 55, C 40, C- 30, D+ 17, D 5, else F). Per game for scoring, rebounds, assists, steals, blocks (the rate
  under it); turnovers and fouls as rates (TO%, per 40; per game under it); 3PT / 2PT / FT projected (made + 300 threes
  at the season's 3P% moved 0.3 per point of FT%, 100 twos, 30 FTs); OBPR / DBPR (2026-27). Not in the scouting report.
- Diaper Dandy player badge (👶, 12/11/2026, attach_badges "dandy", Gold): each region's (North / South) best freshman
  by the Player of the Year rating (PRPG! + BPM blend with the team-strength weight); the Region POY can be him too.
  Freshman = roster class "Fr" (2026-27 rosters); a season without classes: not in the season before (prev, any
  school). 2016-17 (no season before it) has none.
- Possession tracker 🎙 Note (12/20/2026; since 12/21 a round floating button in the Live screen's bottom-right corner,
  noteFab / noteTap, outside #view so a re-render never swaps it mid-tap; noteStart / noteFinish / noteCommit, noteModal):
  tap it and talk; logging goes on (no window; a red strip above it shows what's heard, taps pass through it); tap ⏹ and {t:'note',
  kind:'fix', text, at, flag} goes into g.ev right after the play that was last when the mic was tapped. Fix notes are
  flagged (Play-by-Play → Flagged); tapping one there edits it or makes it a 🎬 Film tag (kind 'film', unflagged).
  Browser speech-to-text (webkitSpeechRecognition; restarted after Safari's pauses); none: a box to type in. Notes
  score nothing: derive passes them as kind 'note', impliedReb / ftTrip skip them, Undo lifts trailing notes off.
- `scrape.py missing` day order (12/20/2026, Run.day_order): each day's composite page read is logged in the master
  schedule (master["composites_read"], date -> when). A plain run reads days not read yet today first (the last
  RECENT_DAYS newest first, then older days least recently read, so they come round), then days already read today
  (least recently first), so back-to-back runs move on instead of restarting at the oldest day; a new calendar day
  resets it. Before, every run walked oldest -> newest and the 40-request cap ended it before this week's games.
  --date / --team / --conference runs and the nightly: newest day first, no tab ordering. Logged only after a read.
  A page read in the last REST_HOURS (6) isn't read again in a plain run: neither a day's composite page nor a game's
  box score page (entry last_checked); the run moves on to pages not read lately and ends early when there are none.
  12/20/2026: a third run in two hours re-read the 9 composite pages and 31 PARTIAL box scores read an hour before (97 -> 96).
- Hall of Fame Secret Weapon (🤫, 12/16/2026, generate_leaderboard.SECRET_WEAPON, badge code "secret", tier 4 / the HoF
  hexagon, kind 'special' so the badge guide's sections skip it): a ceremonial badge only Alex Bello (Moorpark) can ever
  have, every season he plays. hall_of_fame.py ignores it (no Hall of Fame badge line, no resume credit).
- Film tracker (12/12/2026, film_tracker/, runs on the PC; nothing on the site): player tracking from game film, like
  the AI film apps. 1) python film_tracker/track.py <film.mp4> [--start 2:00 --end 5:00] -> <film>.tracks.json: YOLO +
  ByteTrack people tracks (joined across short losses), each frame's camera turn / zoom against the first frame (a
  tripod camera's pan; background matched on every frame, players and fixed graphics masked), jersey colours in three
  groups. pip install ultralytics opencv-python lap. 2) film_tracker/viewer.html (open the file in Chrome; pick the
  film, the tracks file and the game's 2026-27 Play by Play file, whose box tables give both rosters with numbers):
  calibrate the court by clicking 4+ court marks on the film then on the diagram (any moments of the clip; "New anchor"
  if the map drifts later on), say which colour group is which team, click players to tag them (a new track after a
  loss is tagged again and joins him), sync the play-by-play with "Selected play happens now" (one sync puts every play
  on the film; add more after stoppages). Shows the tags on the film, play captions and the score, a live court map
  (bench / crowd off the court dropped), heat maps per player or team, a shot chart (each play-by-play shot placed
  where the tagged shooter stood 0.6 s before it was logged), a box score from the play-by-play (plays on the film or
  the whole game) with distance run and top speed from the film. Work saves in the browser per film; Save work /
  Load work move it as <film>.film_work.json (also lists the placed shots). 3) python film_tracker/render.py <film>
  <tracks> <work> -> <film>.tracked.mp4 (rings, numbers, court-map inset). Tested on 30 s of the 11/3 San Bernardino
  Valley home film (screen recording, cropped): camera followed through the whole pan, 4 clicked marks put the court
  lines back on the film. The ball is rarely detected (shots come from the play-by-play); jersey numbers are not read
  (tagging is by click). Next: read the scoreboard graphic's game clock to sync the play-by-play automatically.
- Possession tracker Stat shift (12/12/2026, Rosters -> Stat shift, ssView; databallr's StatLineShift): any team with a
  leaderboard file, Moorpark included. Pick a player and teammates: his numbers with all of them on the floor vs none of
  them ("Alone"), per 100 possessions, with a Diff badge; tabs Overview / Scoring / Playmaking / Shooting / On court,
  Overview's stats chosen in ⚙ Customize (saved on the iPad, pt2_ss_stats). From the state play-by-play, not the
  tracker's own plays (it logs our shots to TEAM): compute_pbp_lineups' stints now carry each side's counts ("c") and
  each player's own counts ("pc"); export_ratings.stat_shift puts every clean stretch (repaired ones left out) in each
  team file as "shift" {k, p, g} (~20-30 KB a team). Garbage time out unless toggled in.
- Possession tracker Subs / Stint records (subStints, 12/12/2026): technical free throws (outside possessions) count in the
  stint each player on the floor then has open, so a stint's +/- matches its score in / out (12/4 San Diego City: the last
  two FTs at 15.4 went in as technical FTs and the five closers read 2 short of 71-66). Garbage-time technicals stay out.
- Possession tracker ⬇ Excel: subs & stints (12/12/2026, Subs and Stint records headings, exportSubsBook / subsBook): one .xlsx
  for the Lineups picker's games and half (built-in xlsx writer xlBook, no library): Player stints (Subs' own stints: score
  in / out, possessions, points, +/-, technical FT +/-, swing), Lineup stints (each stretch with the same five), Players and
  Lineups totals (possessions, points, +/-, ORtg / DRtg / net), Possessions (every one: how it ended, score after, leverage,
  garbage time, both fives). Garbage time out of all but Possessions. Checked 12/12 on the 11/30 export: every stint's +/-
  = its score out minus score in; five times each game's lineup +/- = its players' summed +/-.
- Possession tracker 🏀 Set score (12/22/2026): the score typed in becomes the game's score from that point on, whatever
  the plays add up to (derive: the difference is an item {kind:'score', adj} of points on no play and in no possession;
  perSums adds it to the team points, scoreAt / gameChecks carry the set score forward). Before, it was only a check.
  12/21 vs San Diego Miramar: the clock operator's phantom point (scoreboard 31-23, plays 30-23). Check game still lists
  the difference in case a play was missed. Player stats and +/- are unchanged.
- Hand-entered sides for good (12/23/2026, box["hand_entered"] = {team: note}): a side typed in from our own charting
  counts as posted (classify_box: COMPLETE, off the missing list, never re-checked); keep_provisional keeps it unless the
  site posts that side. 12/15 Moorpark at Fresno (99-93): Fresno's side from Moorpark's charting export (names by the
  jerseys in Fresno's 12/10-12/19 box scores; its #1 was listed as "Roberto Hernandez", Fresno's #1 is Kadynn Ward;
  starters not marked; the charted minutes add up to 243 in a 45-minute game, kept as charted).
- Rate badge Cinderella Candidate (12/23/2026, the user's definition: a prospective playoff team that grabs a 10-24
  seed and knocks off a team or two; never a team with no shot or a top-half seed): projected seed 10-24 in its region
  by WAB (CINDERELLA_SEEDS; or past the 24th by at most CINDERELLA_REACH 1.0 WAB), Opp Tilt top 25%, 2+ games
  (CINDERELLA_TOP_GAMES) against top-quarter teams by current net, better than expected in them on average, and a win
  over one. 12/23: Cerritos, Feather River, Irvine Valley, Mt. San Antonio (before: Santa Barbara with a best opponent
  42nd, Antelope Valley 2-9, LA Southwest 5-9).
- Leaderboard conference dropdown (buildConfPanel) lists only the season's own conferences (from activeTeamData),
  rebuilt on every season switch: 2026-27 listed WSC East. Opening a team page hides Team Stats' Basic tables too
  (team-basic-view / team-basic-defense-view), and Back returns to them.
- %Poss vs Usage % (12/29): usage_pct (%Poss) is Dean Oliver's possessions used (_compute_tot_poss: a made basket shared
  with the passer, a rebounded miss not his; KenPom's %Poss), not plain usage. usg_pct (Usg%) is added next to it:
  100 * (FGA + 0.44 FTA + TO) / ((MIN / team_min) * (team FGA + 0.44 FTA + TO)) (Basketball-Reference / Torvik). Both on
  the leaderboard (column, chart, ADV_INFO) and the tracker's Team Stats. The labels still run on %Poss; the guide says
  %Poss. Compared 12/29 (every label run both ways): median gap +0.3 points, 179 of 1,132 players 2+ apart; Help off
  37 -> 38, Inefficient volume 37 -> 44 (lose 4, gain 11), Efficient role player 24 -> 21, Go-to 9 -> 15.
  Placement (12/29, the user's rule): Usg% is the column right after ORtg wherever a player's ORtg shows (leaderboard
  player table and its buttons, team page Advanced table, Identity roles (team_identity roster[6]), player page splits
  and game log, the tracker's Team Stats). %Poss is for offensive roles (how involved he is with the team around him),
  Usg% for individual evaluation. Box scores' per-game "usg" (_BOX_STATS) is now Usg%, not %Poss.
  Labels (12/29, the user's call): Help off (under 16%) and Inefficient volume (gate 24%+, both its composite pool
  and the bench-chucker rule) run on Usg%; Go-to, Floor general, Glue guy, Efficient role player, Scorer stay on %Poss.
- Scorer for low-info teams and 1st option (12/29). Checked 2016-27 on every team's leading scorer: Scorer had never gone to
  a low-info team's player (it needs minutes; 27-43 low-info leading scorers a season had no label, top tenth 18.8+ pts/g),
  and 17-28 real-minutes leading scorers a season had nothing (median 13.9 pts/g). COMPOSITES "scorer_box" (ppg 60,
  true shot attempts a game 25, TS% 15; top 10% of the qualified players) makes a low-info player a Scorer: 16 on 12/29
  (15.6-19.2 pts/g). "1st option": the leading scorer with no Star / Scorer / Go-to, 10+ pts/g and FIRST_OPT_GAP (1.5)
  ahead of the #2, as 2nd option: 28 on 12/29 (18 real-minutes teams); 14 teams' top two are within 1.5 (none).
  Box score only, by the user's rule: Synergy may sharpen a label, but every label's box-score rule covers everyone.

## Blank box sides are not games played (12/29/2026)
- A side the site posted names only for (every stat but minutes empty or 0: generate_team_stats.blank_side) no longer
  counts as a game for its players or the team totals (games, MIN). The game stays in the game log with its score and
  W/L; team ratings already skipped such sides. 2026-27: 8 sides on 7 teams (Hartnell 12/10 and 12/12, Bakersfield 12/8,
  San Jose 12/18, Los Medanos 11/20, Palo Verde 11/21, Imperial Valley 11/6, Copper Mountain 12/12). Maximus Aceves
  (Hartnell) read 15 games at 9.1 pts; now 13 at 10.5. export_ratings.status_labels skips them too (X Factor, Gone Off).
- Still counted: under-50-possession sides, points off the final score, no turnovers / rebounds.

## Too-short box sides out of team game stats (12/29/2026)
- generate_team_stats.short_side: a side under 50 possessions while the other side has 15%+ more (rows missing) is
  left out of the game log's team_stats / opponent_stats (the game is rated from the other side's possessions and the
  final score, as for a side never posted) and of the opponent totals. The players keep their lines. A real slow game
  has both sides low (2024-25 LA Trade Tech 40 / East LA 44) and stays. 2026-27: Merced 10/31 (36 to Skyline's 66),
  Southwestern 11/28 (44 to Barstow's 62), Chabot 12/11 (48 to San Jose's 69); those six teams' ORtg and DRtg each
  fell about 1.5. Los Medanos 11/7 (49 to Contra Costa's 55) stays: a slow game, points match the score.

## Home page (12/30/2026)
- The leaderboard opens on Home (sidebar first item; a refresh still returns to the last view). EvanMiya-style key
  takeaways from every tab, the current season only (a past season switches back to 2026-27), nothing Moorpark-specific.
  Code: leaderboard_home.js (inserted verbatim into index.html, like leaderboard_tracker_lineups.js; renderHome());
  data from disk: home_data.py -> HOME_DATA (streaks from each team's game_log.json, box-score games only, so they match
  the record shown; Hollinger game scores from the box files; Record Watch from record_book.LAST_RB, which write() now
  keeps). Everything else comes from TEAM_DATA, DATA, REL_RATINGS, WAB_DATA and STORYLINES.
- Cards: Top 10 Teams (net); KenPom vs Torvik vs EvanMiya (net rank, Barthag rank = the T-Rank formula, rank_rel; top 10
  by the average); Last Night (6 games a page, biggest upsets first, box score links); tiles: hottest / coldest team
  (Rate's 30-day change), last night's games in a season top 100 (Dominance, Upsets, ... cycle), best win (game net);
  win / losing streak tiles (top 5 each); Game of the Week; Top Games Coming Up (full rows only, at most 2); Top 10 Players
  (30%+ of minutes; %Poss band and position / Guards / Wings / Bigs filters; PRPG!, BPM or BPR); Regional Award Races
  (the Hall of Fame's region rules on the season so far: POY, Offensive, Defensive, Sixth Man, Freshman, North / South);
  Conference Standings (cycle; projected conference record from FanMatch odds); tiles: hottest / coldest player (game
  score, last 30 days vs before, 4+ games each, 5+ before), last night's player games in the season top 100, line of the
  night (FanMatch, cycles when there are more); strips: most disputed team among the top 40, undefeated teams; Stat
  Leaders (11 stats, the same filters); Team Leaders (14: four factors, tempo, 3PA rate, assist rate, luck); Record
  Watch (season leaders on an all-time top-10 pace); Top Resumes (WAB); Toughest Schedules; Conference Strength.
- Watch score (Game of the Week, Top Games): FanMatch closeness x (1 - average of both teams' net ranks / teams), so a
  coin flip between two bad teams doesn't beat #3 vs #6. The FanMatch tab keeps its Thrill (closeness only).
- Found while building: 23 schedule.json results disagree with the box score on who won (Las Positas at Reedley 12/9:
  box 101-82 Las Positas, both schedules flipped), and some schedules miss tournament games the boxes have (Yuba
  12/10-12/12). Not changed.

## Schedule results fixed to match the box scores (12/30/2026)
- 28 schedule.json games in "2026-27 Teams Schedules" had a result that disagreed with the saved box score: a flipped
  W/L (e.g. Las Positas at Reedley 12/9, box 101-82 Las Positas) or a placeholder ("L, 0-0", "W, 54-0"). Set to the
  box score's winner and score (result, win_loss, team_score, opponent_score; both teams' copies). Forfeits
  (ccc_config.FORFEITS) were left alone. The Schedule Screenshots copies have no results for these games, unchanged.
- Records, ratings and WAB didn't move (they come from the box scores); the team pages' schedule lists and the
  schedule-based label matching in generate_leaderboard (resolve_labels) now agree with the boxes.
- Left as is (right winner, score 1-10 points off the box; which is right is unchecked): (Fresno-Shasta, Merced-Butte, Merced-Las Positas, San Mateo-MPC, West Valley-LA Trade Tech, Barstow-Imperial
  Valley, Irvine Valley-Cuyamaca, Santa Ana-SD Mesa), and tournament games missing from schedules (e.g. Yuba 12/10-12/12).

## Charts: BPR, BPM parts and PIR; Home links (12/30/2026)
- Charts metrics added: Box BPR, Box Offensive BPR, Box Defensive BPR (box_bpr / box_obpr / box_dbpr, the BPR tab's
  numbers), Offensive BPM, Defensive BPM, VORP, PIR (pirValue). Indispensability and MVP Score are left out of Charts
  on purpose.
- Home: house icon on the sidebar's Home button; Game of the Week centers each team's block in its column.
  Top 10 Players' BPR is Box BPR (box_bpr), the BPR tab's number (it read the play-by-play bpr, which only 338 players have).
  See all: Top 10 Players -> Individual Stats Advanced on the stat it's sorted by (PRPG! / BPM 2.0 / BPR); Stat Leaders
  -> Advanced on the card's stat; Team Leaders -> Team Stats on the table with that stat (Four Factors, Adv. Offense or
  Advanced), sorted so the card's #1 is on top; Award Races -> Hall of Fame Awards, this season (the frame is read
  once its data loads; same-origin, so it works on the site, not from a file:// page).

## Line of the Week, box score header, player split bands (12/30/2026)
- Home's Line of the night tile is now Line of the week: the 5 best Hollinger game scores in FanMatch's lines o' the
  night (lines_of_night + lines_of_night_2) over the 7 days ending last night, cycled, each with date, opponent and box.
- Box score header: the winner's logo left, the loser's right, and a location line under the date: FanMatch's home
  team ("at X"), its neutral-site host ("at X (neutral site)") or "Neutral site"; games FanMatch doesn't have (non-CCC
  opponents) use the box's home team.
- Player page Season & Split Stats, Advanced: the section bars span all 24 columns (colspan was 23).

### 12/30/2026: Score-only games, Home RSOS / regional WAB / conference columns
- generate_team_stats.score_only_games: a past, non-scrimmage game in "2026-27 Teams Schedules" with a W/L and a score
  (result "W, 85-77"; the site puts the winner's score first) and no box game that day (one game a day: a day with a
  box game is that game, whatever the box calls the opponent) counts in the record (`_records_from(game_log +
  score_only)`) and is saved as `score_only` in season_stats.json and team_summary.json. Current season only.
  0-0 placeholders and forfeit 2-0 lines are skipped. A "Cabrillo Tourney" opponent stays as written.
- generate_leaderboard passes it on as team `score_only`; `__seasonGames` fills the matching schedule row (or adds the
  game), so the team page shows it green / red with W/L and score and no Box link (`gr.no_box`).
  home_data._streaks counts them too.
- Home: Conference Standings has RSOS with its state rank. Top Resumes is South WAB / North WAB (WAB_SIM_2627,
  cycled) with Win Q, Loss Q and Exp. BW; See all opens the WAB tab on that region (hmOpenWab). Conference Strength
  has non-conference Record / Win% (CONF_FF nonconf) and T-3 Net (the three best teams' average net).

### 12/30/2026: scrape.py colors each team's box side
- Each game's result line colors the two teams: green = that team's box side was already saved, orange = picked up by
  this scrape, red = still missing (`side_posted`, `saved_sides`, `box_result_line`). Off when the output isn't a
  terminal or NO_COLOR is set; then it prints [had] / [new] / [missing]. classify_box's logic is unchanged (all
  4216 saved boxes classify the same).

### 12/30/2026: Mislabeled box folders fixed; Efficiency Landscape
- The site linked three box scores under the wrong games; the players in each box (matched against the teams' other
  boxes) say which teams played. Moved to the teams that played, both copies, and their schedule rows fixed (both copies):
  - 12/12 Santa Rosa 71, Canyons 62 (link 20261212_txvm): Santa Rosa/20261212_canyons, Canyons/20261212_santa_rosa.
  - 12/10 Contra Costa 68, Shasta 63 (20261210_5gza): Shasta/20261210_contra_costa, Contra Costa/20261210_shasta.
  - 11/12 San Mateo 92, San Joaquin Delta 72 (20261112_q48a): San Joaquin Delta/20261112_san_mateo,
    San Mateo/20261112_san_joaquin_delta (a San Mateo row added on Nov 12). Foothill's copy removed.
  - Shasta 12/12 and Foothill 11/12 are TBA with no result: their pages' results were these other games.
  The ledger keeps the old keys (COMPLETE), so nothing is fetched again. A team page re-read can put the site's rows
  back; score_only_games then skips a row whose listed opponent has a box that day and this team doesn't.
- Home -> Efficiency Landscape (EvanMiya's chart): every team's logo at offense ORtg - 100 (up) and defense 100 - DRtg
  (right), so net = their sum. Each dashed line is offense + defense = the average net of the teams that reached that
  playoff round (home_data._playoff_rounds, HOME_DATA.rounds): the rounds counted back from the season's last game in
  the box scores (title game, Final Four, Elite Eight by each team's game before, then the regional rounds as every
  game the day before); Round 1 = the playoff field with the byes; each season's average weighted the same; seasons
  without a full Elite Eight in the boxes and 2019-20 left out. 2016-17 to 2025-26 (8 seasons): Round 1 +7.6,
  Round 2 +10.2, Regional final +13.0, Elite Eight +16.0, Final Four +19.3, Title game +21.9, Champion +23.1.
- Efficiency Landscape, same day (the user: EvanMiya's areas, not the rounds; nobody below 0.0 net): only teams with
  net >= 0, the axes fit to them. EvanMiya's five areas (HM_LS_AREAS) split at past playoff averages: Happy To Be Here
  from Round 1 (+7.6), Hit-or-Miss from the Elite Eight (+16.0), Final Four Potential from the Final Four (+19.3),
  Title Favorites from the title game (+21.9), The Rest below. Each area's rounded label sits on its band's middle
  where it's farthest from the logos.
- Efficiency Landscape, tighter (same day): the axes start at 0, 0 (an average offense and defense) and end just past
  the best team; a team at or above 0.0 net that is below average on one side sits on that edge (hmLsXY). Each area's
  label is placed anywhere in its band (5 offsets across it) where it's farthest from the logos.
  Download image (hmLsDownload): the chart with a title, subtitle (through the last game date) and its note as a 2x PNG;
  the logos are inlined as data URLs so the canvas isn't tainted (needs the live site, not file://). HM_LS_CSS is the
  chart's text styles, shared by the page and the image.
- Scouting report Core Identity (12/30/2026, the user): after the Net Rating, the schedule it came against:
  "against a softer-than-average schedule: SOS #67/99 (-2.8, the average net rating of the opponents they have played)".
  team_metrics carries the advanced file's sos (HB: higher = tougher); the words by state rank: top 15% one of the
  toughest, 35% tougher-than-average, 65% average, 85% softer-than-average, else one of the softest. Left out when the
  team has no SOS yet (0).
- Efficiency Landscape off Home (12/30/2026, the user): the card is gone from Home; the chart, its data
  (HOME_DATA.rounds) and Download image stay, built into index.html every rebuild (so every scrape), at
  index.html#landscape only (renderHome draws just that card for the hash; no link to it).
- Record Watch / record book shooting % (12/30/2026, the user: Ethan Wasem, 14-21 from three in 3 games, was "New #1"):
  FG% / 3P% / FT% lists now also need half the team's games (like the per-game lists), and Home's Record Watch takes
  its leader only from players who qualify for the all-time list (the season's own list pro-rates its minimums).
- Box score header (12/30/2026, the user): each team's record right after the game, under its logo (renderBoxScore:
  games before the box's date from __seasonGames, plus this result); frozen at that game. No "before" record.
- Back buttons (12/30/2026, the user): the player page and team page go back to the page they were opened from,
  Home / Charts / Keys / a player page included, at the same scroll spot (playerReturnViewId + playerReturnY;
  prevView + prevY, tdBack()). The team page's "Back to Leaderboard" is now "Back".
- Home streak news (12/30/2026, the user): two strips under the streaks for the latest game night: "Streaks continued"
  (teams that played that night and are on a 3+ game streak, win or losing) and "Streaks snapped" (a 3+ game streak
  the night's game ended, with the opponent). home_data._streaks rows add the last game's date, its opponent and the
  streak it snapped (indexes 6-8); leaderboard_home.hmStreakNews.
- Charts' Last 5 / Last 10 (12/30/2026, the user: no players on rate charts; 800 points per 40): load_subset_players
  now computes the box rate stats (Min%, %Poss, Usg%, Shot%, AST%, TO%, STL%, BLK%, OR% / DR%, fouls per 40, ORtg / DRtg) over the
  window with the full season's formulas, over the window's games whose box has real minutes (the team's players
  190-360), mpg over those games too; a team with minutes in under half the window is fm = 1 (no rates, no per-40).
  The subset rows were all fm = 0 before, so a minutes-less box gave 800 per 40. Per-40 also needs 10+ mpg (every
  scope). Usage vs TS% plots Usg% (usg_pct), not %Poss. New suggestion: %Poss vs ORtg (poss_ortg).
  12/30 also (the user): 12 more player chart suggestions: Box OBPR vs DBPR, AST% vs Usg%, OR% vs DR%, 3PA Rate vs
  FT Rate, STL% vs FC/40, ORtg vs DRtg, Min% vs Box BPR, Shot% vs AST%, BLK% vs DR%, FD/40 vs FT%, Pts/40 vs TS%,
  TO% vs Usg% (CHART_PRESETS; both option lists).
- Floor general label (12/30/2026, the user): one a team at most (export_ratings.floor_general_of; the tracker's
  floorGeneralOf, same rule). Of the team's players over half its games (10 at most) with 20%+ %Poss, a 20+ assist
  rate and 1.2+ assists a turnover (box APG / TO/G), the best floor_gen composite (assist rate 45, box Ast/TO 25, %Poss
  30, as state percentiles). Teams without real minutes: 20%+ estimated usage (usg_est) and 3.5+ apg, the most assists
  a game. Nobody passes: the team has no floor general (12/30: 41 of 99 teams have one). Was: top 10% statewide on
  assist rate 60 / TO rate 25 / %Poss 15, so 15%-usage passers got it and per-game assists alone decided low-info teams.
  Passer is unchanged (top 20% assist rate). Tracker v2026.12.30.1.
- Stocks (12/31/2026, the user): steals + blocks per game, charts only (CHART_METRICS stocks / stocks40, after BPG and
  Blk/40): Stocks / Game (spg + bpg) and Stocks / 40 (the per-40 rule: real minutes, 10+ mpg). Every scope.
- Charts, PPG and Stocks floor (12/31/2026, the user): either stat on an axis needs 40% Min% (CHART_MINPCT_FLOOR);
  teams without real minutes (fm): started half his games (Last 5 / 10 rows: his full-season starts). Shown in the
  chart's Minimum line. Full season 707 -> 469 players. Axis span floor is now 4 ticks for small-step stats
  (tickStep < 2.5; was always 10, so Stocks / BPG / Stl/40 ran to 10).
- Misc -> Streaks (12/31/2026, the user; pbp_streaks.py, STREAKS_DATA in the page, stkRender), 2026-27 play-by-play
  only (327 games 12/31; screenshot games have none). Teams / Players x Scoring / Make-Miss, top 20 each:
  scoring runs (10+ points in a row; time from the run's first points to the other team's next; both teams' stats in
  that time), droughts (4:00+ without a point, from the last points or the tip), player runs (8+ of his team's points
  in a row; a teammate's points end it), make / miss streaks for 2s, 3s, FGs, FTs and assists (assists without a
  turnover / turnovers without an assist), within one game and across games (active = still going). Member teams
  only. A stretch with a 2:30+ hole in the play-by-play (no play logged) is left out. Players: the game's box score
  name (compute_pbp_lineups.Roster). python3 pbp_streaks.py prints the top of each list.
- Misc / Hall of Fame (12/31/2026): leaving the Hall for another page, then Miscellaneous, showed the Hall under the
  season row and tabs (slActiveTab reset, the tab left on screen); the showView wrapper now switches to Dominance.
- Charts, editable minimums and the player list (12/31/2026, the user): a player chart's qualification is now a list of
  minimums (chartFilters) shown under the controls. Each chart starts with its defaults (chartDefaultFilters: % of team
  games 71.4 = 20 of 28 pro-rated, 75 in Conference / subsets, 20 GP in past seasons; each plotted stat's attempt
  floor, 3PA/G 2.5 etc.; Min% 40 for PPG / Stocks; AST Rate vs TOV%: Min% 30), the same players as before. The user can
  edit any (stat, >= / <=, number), remove it, + Add one on any stat (starts at the middle player's value), Reset or
  Clear. Changing the stats, scope or suggestion re-fills the defaults and keeps the ones the user added or edited.
  Min% on a team without real minutes: started half his games. Beside the chart, a list of every plotted player (team):
  Team, Player, GP, X, Y, sortable, 20 a page; a row or a bubble pins the player (gold row, black ring, on top).
- Phones / iPads (12/31/2026, the user): body.tb-empty (__tbSync, a MutationObserver on the top bar and the views)
  drops the empty white top bar on pages with no filters (Home, Misc, Charts on a phone). Under 700px: the season
  row fits (no gap, 3px padding; 17 and 27 were cut off), Charts hides the page's Region / Conference / Team (the
  chart has its own) and shows only Stats Scope and the two stats until "More options", and the 9.6-9.9px labels
  (game bars' W / L and margins, opponent chips, "of N in state") are 11px.
- Home tables sort (12/31/2026, the user: "These are not sortable"): leaderboard_home.js ends with one click handler
  for every #home-view table.hm-t header. Numbers high-first, names A-Z, records by win share; DRtg and rank
  columns (KenPom, Torvik, EvanMiya, Avg) low-first; a second click flips; blanks last; # stays with its row. A
  table whose rows don't all match the header's cell count is left alone. Re-rendered (cycled) tables start unsorted.
- Box fix (12/31/2026, the user): "#23 Issac Martin" was a San Bernardino Valley gameday addition that the state
  box listed under Moorpark too (11/14/2026 at San Bernardino Valley; SBV's side has him as "#23 Isaac Marin").
  Removed his empty Moorpark line (0 min, all zeros) from both box copies and both halves of the play-by-play file.
  A forced rescrape of that game would bring it back.
- Streaks tab redesign (12/31/2026, the user: "I don't like the look of it" -> CBB Analytics style): the tab is now
  leaderboard_streaks.js (embedded like leaderboard_home.js; the old stkRender in generate_leaderboard is gone). A
  CBB-style title, Teams / Players and Scoring / Shooting buttons, Team and Opponent conference + team filters,
  "at least N points / M-minute drought", a Rows picker, white grouped headers (Streak Info, Streak Clock, Team
  Shooting, Team Stats, Opponent Stats, Game), a Min / Search box under each column and click-to-sort headers.
  pbp_streaks now keeps every run / drought / player run (about 370 KB; the filters search them all) and each make /
  miss list's top 50 (TOP = 50). Out-of-state teams are left out ("Don't care about non-CA teams"): not on the filter
  lists, rows against them dropped, their logos left out of a multi-game streak's Opponents.
- Schedule fix (1/1/2027, the user): De Anza vs Hartnell moved from Dec 31 3:00 PM to Jan 02 1:00 PM (De Anza's
  own site). Both teams, both copies. The old key 20261231|de_anza|hartnell|1 was then removed from
  scrape_state/2026-27/ledger.json and master_schedule.json (the user: "Remove old entry").
