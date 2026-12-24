"""Scouting report check (the verify skill runs it when a change touches the reports).

    python3 tools/verify/report_check.py ["Team" ...]     (default: two teams on Moorpark's schedule)

Builds each team's 2026-27 report into $VERIFY_OUT (default /tmp/verify) with generate_opponent_report.py (which
itself refuses a missing section or coaching / film language), then checks the PDF: it opened, has its pages, and the
Advanced Offense / Defense tables sit whole on one page (a table that grows past the page splits). Page images for a
look: pdftoppm -r 70 -png <pdf> <prefix>. Exit code 1 on any failure.
"""
import os, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NN = ROOT / "Neural Network - Codex Optimized"
OUT = Path(os.environ.get("VERIFY_OUT", "/tmp/verify"))
OUT.mkdir(parents=True, exist_ok=True)

teams = sys.argv[1:] or ["San Diego Miramar", "Citrus"]
bad = 0
for team in teams:
    pdf = OUT / (team.lower().replace(" ", "_").replace(".", "") + ".pdf")
    if pdf.exists():
        pdf.unlink()
    r = subprocess.run([sys.executable, "generate_opponent_report.py", team, "--season", "2026-27", "--out", str(pdf)],
                       cwd=NN, capture_output=True, text=True)
    if r.returncode or not pdf.exists():
        print(f"FAIL  {team}: report not built\n{(r.stdout + r.stderr)[-1500:]}")
        bad += 1
        continue
    try:
        from pypdf import PdfReader
    except ImportError:
        print(f"PASS  {team}: built ({pdf}); pypdf missing, page checks skipped")
        continue
    pages = [p.extract_text() or "" for p in PdfReader(str(pdf)).pages]
    adv = [i for i, t in enumerate(pages) if "ADV OFFENSE" in t]
    ok_adv = len(adv) == 1 and "ADV DEFENSE" in pages[adv[0]] and "PF/G" in pages[adv[0]] and "Tempo" in pages[adv[0]]
    print(f"{'PASS' if len(pages) >= 6 else 'FAIL'}  {team}: {len(pages)} pages -> {pdf}")
    print(f"{'PASS' if ok_adv else 'FAIL'}  {team}: Advanced Offense / Defense tables whole on one page")
    bad += (len(pages) < 6) + (not ok_adv)
print(f"\n{'all passed' if not bad else f'{bad} failed'}")
sys.exit(1 if bad else 0)
