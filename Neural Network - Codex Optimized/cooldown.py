"""How long until the old-season scrapers may read the site again (no requests; reads the cool-down file).

    cooldown            (Windows, from this folder: runs cooldown.bat)
    python cooldown.py
"""
import time
from datetime import datetime
from pathlib import Path

COOL_FILE = Path(__file__).with_name("internal_data") / "old_seasons" / ".cooldown"
HOURS = 24

try:
    t0, _, why = COOL_FILE.read_text().strip().partition(" ")
    t0 = float(t0)
except Exception:
    print("No cool-down on record: the old-season scrapers are free to run (one batch, 30 pages at most).")
    raise SystemExit
left = HOURS * 3600 - (time.time() - t0)
ends = datetime.fromtimestamp(t0 + HOURS * 3600)
if left <= 0:
    print(f"Cool-down over (it ended {ends:%a %b %d, %I:%M %p}). Free to run one batch, 30 pages at most.")
else:
    h, m = int(left // 3600), int(left % 3600 // 60)
    print(f"COOL-DOWN: {h} h {m} min left. Ends {ends:%a %b %d, %I:%M %p}.")
    print(f"  Started {datetime.fromtimestamp(t0):%a %b %d, %I:%M %p} -- {why or 'the site refused a run'}.")
    print("  Don't run scrape_old_season.py / scrape_old_boxes.py until then (they refuse anyway).")
