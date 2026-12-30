// Browser smoke test for the site (the verify skill runs it before every PR).
//   node tools/verify/smoke.js [leaderboard] [tracker]     (both when none named)
// Serves the repo root itself (no other server needed), opens the pages in Playwright's Chromium and fails on any
// JavaScript error or a broken check. Screenshots go to $VERIFY_OUT (default /tmp/verify).
const http = require('http'), fs = require('fs'), path = require('path');
const { chromium } = require('playwright');
const ROOT = path.resolve(__dirname, '..', '..');
const OUT = process.env.VERIFY_OUT || '/tmp/verify';
fs.mkdirSync(OUT, { recursive: true });
const want = process.argv.slice(2);
const run = k => !want.length || want.includes(k);
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.json': 'application/json', '.css': 'text/css', '.png': 'image/png', '.svg': 'image/svg+xml', '.pdf': 'application/pdf' };
const server = http.createServer((req, res) => {
  let p; try { p = path.join(ROOT, decodeURIComponent(req.url.split('?')[0])); } catch (e) { res.writeHead(400); return res.end(); }
  if (!(p === ROOT || p.startsWith(ROOT + path.sep)) || !fs.existsSync(p) || fs.statSync(p).isDirectory()) { res.writeHead(404); return res.end(); }
  res.writeHead(200, { 'Content-Type': TYPES[path.extname(p)] || 'application/octet-stream' });
  fs.createReadStream(p).pipe(res);
});
const results = [];
const check = (name, ok, detail = '') => { results.push({ name, ok: !!ok, detail }); console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? '  — ' + detail : ''}`); };

async function page(b, url, viewport) {
  const p = await b.newPage({ viewport });
  const errs = [];
  p.on('pageerror', e => errs.push(e.message));
  await p.goto(url); await p.waitForTimeout(5000);
  return { p, errs };
}

async function leaderboard(b, base) {
  const { p, errs } = await page(b, base + '/index.html', { width: 1400, height: 900 });
  check('leaderboard: loads', await p.evaluate(() => typeof showView === 'function'));
  // Home is the landing view: its cards render, every ‹ › steps, every See all opens a view (leaderboard_home.js)
  {
    const h = await p.evaluate(() => ({ on: getComputedStyle(document.getElementById('home-view')).display !== 'none',
      cards: document.querySelectorAll('#home-view .hm-card').length, ids: Object.keys(HM.st) }));
    check('leaderboard: Home opens first', h.on && h.cards >= 14, `${h.cards} cards`);
    let n = errs.length;
    await p.evaluate(ids => ids.forEach(id => { hmStep(id, 1); hmStep(id, -1); hmStep(id, -1); }), h.ids);
    await p.evaluate(() => { for (const s of ['hm-pb', 'hm-pp', 'hm-sb', 'hm-sp']) { const e = document.getElementById(s); e.selectedIndex = e.options.length - 1; e.dispatchEvent(new Event('change')); } });
    check('leaderboard: Home cyclers and filters', errs.length === n, errs.slice(n).join(' | '));
    const arr = await p.evaluate(() => [...document.querySelectorAll('#home-view .hm-arr')].map(a => a.getAttribute('onclick')));
    for (const a of [...new Set(arr)]) {
      n = errs.length;
      await p.evaluate(a => { new Function(a.replace(/;return false$/, ''))(); }, a); await p.waitForTimeout(500);
      check(`leaderboard: Home See all ${a.split(';')[0]}`, errs.length === n, errs.slice(n).join(' | '));
      await p.evaluate(() => showView('home')); await p.waitForTimeout(300);
    }
  }
  // conference dropdown: only the season's own conferences
  for (const [s, mustNot] of [['2627', 'WSC East'], ['2526', 'WSC East']]) {
    await p.evaluate(s => switchSeason(s), s); await p.waitForTimeout(4000);
    const confs = await p.evaluate(() => [...document.querySelectorAll('#ms-conf-panel input')].map(i => i.value));
    check(`leaderboard ${s}: conference dropdown`, confs.length && !confs.includes(mustNot), `${confs.length} listed`);
  }
  await p.evaluate(() => switchSeason('2627')); await p.waitForTimeout(3000);
  // every main view opens
  for (const v of ['home', 'individual', 'team', 'charts', 'universe', 'storylines', 'fanmatch', 'keys']) {
    const n = errs.length;
    await p.evaluate(v => showView(v), v); await p.waitForTimeout(800);
    check(`leaderboard: view ${v}`, errs.length === n, errs.slice(n).join(' | '));
  }
  // every Misc tab renders (Rate, Quads, Records, Hall of Fame...)
  await p.evaluate(() => showView('storylines')); await p.waitForTimeout(800);
  const tabs = await p.evaluate(() => [...document.querySelectorAll('[onclick^="slSwitchTab("]')].map(x => x.getAttribute('onclick')));
  for (const t of [...new Set(tabs)]) {
    const n = errs.length;
    await p.evaluate(t => { try { (0, eval)(t); } catch (e) { throw e; } }, t); await p.waitForTimeout(600);
    check(`leaderboard: Misc ${t.match(/'([^']+)'/)[1]}`, errs.length === n, errs.slice(n).join(' | '));
  }
  // Skill projections: Individual -> Mode Skills lists players; a player page has the lollipop chart and Expand works
  {
    const n = errs.length;
    await p.evaluate(() => { showView('individual'); const s = document.getElementById('ind-mode-select'); s.value = 'skills'; s.dispatchEvent(new Event('change')); });
    await p.waitForTimeout(800);
    const rows = await p.evaluate(() => document.querySelectorAll('#skills-view tbody tr').length);
    check('leaderboard: Skills table', rows >= 100 && errs.length === n, `${rows} rows`);
    await p.evaluate(() => { const s = document.getElementById('ind-mode-select'); s.value = 'basic'; s.dispatchEvent(new Event('change')); });
    const pl = await p.evaluate(() => (activeFullPlayerData().find(x => x.school === 'Moorpark' && x.sp && x.sc) || activeFullPlayerData().find(x => x.sp)));
    await p.evaluate(x => showPlayerProfile(x.name, x.school), pl); await p.waitForTimeout(1000);
    const card = await p.evaluate(() => { const c = document.getElementById('sk-card'); return c ? { dots: c.querySelectorAll('svg circle').length, tiles: c.querySelectorAll('[onclick^="skOpen"]').length } : null; });
    check('leaderboard: player page skill projections', card && card.dots >= 12 && card.tiles >= 12, JSON.stringify(card));
    await p.evaluate(() => document.querySelector('#sk-card [onclick^="skOpen"]').click()); await p.waitForTimeout(300);
    const opened = await p.evaluate(() => /Projected vs a top-25 defense/.test(document.getElementById('sk-card').textContent));
    check('leaderboard: skill Expand', opened && errs.length === n, errs.slice(n).join(' | '));
    await p.screenshot({ path: path.join(OUT, 'skills_player.png'), fullPage: false });
    await p.evaluate(() => showView('team')); await p.waitForTimeout(500);
  }
  // Team Stats: each Mode table, then a team name opens the team page alone and Back returns
  await p.evaluate(() => showView('team')); await p.waitForTimeout(800);
  const modes = await p.evaluate(() => [...document.getElementById('team-mode-select').options].map(o => o.value));
  for (const m of modes) {
    const r = await p.evaluate(m => { const sel = document.getElementById('team-mode-select'); sel.value = m; sel.dispatchEvent(new Event('change'));
      const shown = ['team-view', 'team-defense-view', 'team-adv-offense-view', 'team-adv-defense-view', 'team-basic-view', 'team-basic-defense-view']
        .filter(id => getComputedStyle(document.getElementById(id)).display !== 'none');
      const team = (TEAM_DATA[0] || {}).team; showTeamDetail(team);
      const still = shown.filter(id => getComputedStyle(document.getElementById(id)).display !== 'none');
      const detail = getComputedStyle(document.getElementById('team-detail-view')).display !== 'none';
      showView(prevView); sel.value = m; sel.dispatchEvent(new Event('change'));
      return { shown, still, detail }; }, m);
    check(`leaderboard: Team Stats ${m} -> team page alone`, r.shown.length && !r.still.length && r.detail, JSON.stringify(r));
  }
  await p.screenshot({ path: path.join(OUT, 'leaderboard.png') });
  check('leaderboard: no JavaScript errors', !errs.length, errs.slice(0, 3).join(' | '));
}

async function tracker(b, base) {
  const fx = JSON.parse(fs.readFileSync(path.join(ROOT, 'Neural Network - Codex Optimized/internal_data/tracker/mbb_season_2026-11-30.json')));
  const { p, errs } = await page(b, base + '/poss/index.html', { width: 1180, height: 820 });
  await p.evaluate(d => { try { closeModal(); } catch (e) {} games = d.games; curId = games[3].id; games[3].final = false; UI.tab = 'live'; render(); }, fx);
  check('tracker: live game loads', await p.evaluate(() => !!liveGame()));
  // log a play, set the score one higher, undo the play
  const r = await p.evaluate(() => {
    const g = liveGame(), pts = () => perSums(derive(g)).pts, a0 = pts();
    push(g, { t: 'play', team: 'a', k: '2m', player: 'TEAM' }); render(); const a1 = pts();
    SCM = null; scoreModal(); document.querySelector('#sc-a').value = a1.a + 1; document.querySelector('#sc-b').value = a1.b;
    document.querySelector('[data-act="sc-ok"]').click(); const a2 = pts();
    return { a0: a0.a, a1: a1.a, a2: a2.a, sb: [...document.querySelectorAll('.sb-score')].map(x => x.textContent) };
  });
  check('tracker: a 2 adds 2', r.a1 === r.a0 + 2, JSON.stringify(r));
  check('tracker: Set score changes the score', r.a2 === r.a1 + 1 && r.sb[0] === String(r.a2), JSON.stringify(r));
  check('tracker: note button on Live', await p.evaluate(() => !!document.getElementById('note-fab')));
  await p.screenshot({ path: path.join(OUT, 'tracker_live.png') });
  // every tab renders
  const tabs = await p.evaluate(() => [...document.querySelectorAll('.nav .tab')].map(x => x.dataset.tab));
  for (const t of tabs) {
    const n = errs.length;
    // a DOM click: the Scouting panel covers the nav while open (its PDF viewer is full screen)
    await p.evaluate(t => document.querySelector(`.nav .tab[data-tab="${t}"]`).click(), t); await p.waitForTimeout(700);
    check(`tracker: tab ${t}`, errs.length === n, errs.slice(n).join(' | '));
  }
  check('tracker: no JavaScript errors', !errs.length, errs.slice(0, 3).join(' | '));
}

(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const base = `http://127.0.0.1:${server.address().port}`;
  const b = await chromium.launch();
  try {
    if (run('leaderboard')) await leaderboard(b, base);
    if (run('tracker')) await tracker(b, base);
  } catch (e) { check('smoke test ran to the end', false, e.message); }
  await b.close(); server.close();
  const bad = results.filter(x => !x.ok);
  console.log(`\n${results.length - bad.length} passed, ${bad.length} failed. Screenshots: ${OUT}`);
  process.exit(bad.length ? 1 : 0);
})();
