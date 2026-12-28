// The page in a real browser, with a made-up report and a set clock. Run: node tests/page.test.cjs   (needs playwright)
const { chromium } = require('playwright');
const fs = require('fs'), path = require('path'), assert = require('assert');
const HERE = process.env.PAGE_DIR || path.join(__dirname, '..');
const NOW = '2026-12-27T18:30:00Z';   // a Sunday evening

const show = (title, times, more) => Object.assign({ title, venue: 'V', walk_min: 20, travel_min: 20, how: 'walk', start: '2026-12-01', end: '2027-01-10', min_age: 0, max_age: 99, fit: 'both', from: 20, next: times, link: 'https://x.example/' + title,
  prices: [{ seller: 'SeatPlan', url: 'https://x.example/', low: 10, for: 4, n_low: times.length + 2, dates: times.map((at) => ({ at, link: 'https://x.example/' + at })) }] }, more);
const TIMES = ['2026-12-27T11:00', '2026-12-27T19:30', '2026-12-29T14:00'];
const step = (title, length) => ({ title, link: 'https://x.example/' + title, source: 'S', kind: 'Podcast', length });
const report = () => ({
  title: 'News', updated: '2026-12-27T18:20+00:00', kept: [], tips: {}, coming_up: [],
  sections: [
    { name: '1. Health', screen: 'health', blocks: [{ name: 'Last night', type: 'sleep', date: '2026-12-22', score: 80, sleep_s: 28000, hrv: { last: 61, status: 'Balanced', date: '2026-12-22', nights: [] } }] },
    { name: '2. Local', blocks: [{ name: 'News', type: 'feed', items: [{ title: 'Two days ago at night', link: 'https://x.example/a', source: 'BBC', time: '2026-12-25T21:00:00+00:00' }, { title: 'Yesterday', link: 'https://x.example/b', source: 'BBC', time: '2026-12-26T08:00:00+00:00' }] },
      { name: 'Home values', type: 'home_values', link: 'https://x.example/', rows: [{ label: 'Flat', area: 'Area flats', pct: 12.3, annual: 1.5, how: 'moved with an index', as_of: 'Oct 2026', range: [5, 20], comps: [{ label: 'Next door', pct: 9.1 }], sites: { names: ['SiteA'], read: '2026-11' } }] },
      { name: 'Crime nearby', type: 'crime', month: '2026-10', total: 90, prev_total: 80, year_ago_total: 100, size_km: 1, place: 'around X', categories: [['Other theft', 30], ['Shoplifting', 20], ['Violence and sexual offences', 15], ['Drugs', 5]].map((c) => ({ name: c[0], count: c[1] })) },
      { name: 'Economy', type: 'economy', kept_from: '2026-12-27T13:00+00:00', rows: [{ name: 'Bank Rate', value: 4, prev: 4, when: 'x', link: 'https://x.example/' }] },
      { name: 'Swap', type: 'swap', rate: 4.47, date: '2026-12-17', change_day_bp: 0.5, change_month_bp: -25, month_start: '2026-12-01', years: 1.5, link: 'https://x.example/' }] },
    { name: '3. Kids', screen: 'kids', blocks: [
      { name: 'Weekend', type: 'weekend', days: ['2026-12-27'], picks: [{ kind: 'Show', title: 'Over', when: 'Sun 11:00', times: ['2026-12-27T11:00'], cost: '', link: 'https://x.example/', key: 'a' }, { kind: 'Show', title: 'Tonight', when: 'Sun 11:00, 19:30', times: ['2026-12-27T11:00', '2026-12-27T19:30'], cost: '', link: 'https://x.example/', key: 'b' }] },
      { name: 'Shows', type: 'shows', grouped: true, shows: [show('Panto', TIMES)] },
      { name: 'Deals', type: 'ticket_deals', tickets: 4, sellers: ['SeatPlan'], rows: [{ title: 'Panto', venue: 'V', fit: 'both', seller: 'SeatPlan', low: 10, for: 4, n_low: 5, dates: TIMES.map((at) => ({ at, link: 'https://x.example/' })), url: 'https://x.example/', others: [], olt: 20, saving: 10, saving_total: 40 }] }] },
    { name: '4. Money', blocks: [{ name: 'Energy', type: 'energy_deals', threshold: 50, suppliers: ['A'], count: 3, region_name: 'London', window_from: '2027-04-12',
      current: { supplier: 'E', tariff: 'T', label: 'E T', ends: '2027-05-31', e_kwh: 1, g_kwh: 1, e_cost: 1, g_cost: 1, total: 1600, e_unit: 1, e_sc: 1, g_unit: 1, g_sc: 1 },
      deals: [{ label: 'D', supplier: 'S', term: '12m', total: 1480, diff: -120, net: 20, exit_now: 100, e_unit: 1, e_sc: 1, g_unit: 1, g_sc: 1, link: 'https://x.example/' }] }] },
    { name: '7. Short-term interests', blocks: [{ name: 'Price', type: 'watchlist', updated: '2026-12-27T18:00+00:00', items: [
      { id: 'w', name: 'Washer', rule: 'below', target: 1100, best: { retailer: 'Shop', price: 1299, was: 1479, delivery: 'free', link: 'https://x.example/', detail: '' }, hits: [], low: 1250, low_date: '2026-12-20', week_change: -20 },
      { id: 'k', name: 'Kettle', rule: 'below', target: 105, best: null, hits: [], blocked: ['One', 'Two'], errors: [], last: { price: 119, retailer: 'One', link: 'https://x.example/', date: '2026-12-27' } }] }] },
    { name: '9. Career', screen: 'board', subtabs: true, time_filter: [5, 15, 30], blocks: [{ name: 'Podcasts', type: 'learn', tab: 'Podcasts', steps: [step('Long one', '40 min')] }, { name: 'Reading', type: 'learn', tab: 'Reading', steps: [step('Short one', '4 min')] }] }
  ]
});

const tests = {};
const test = (name, fn) => { tests[name] = fn; };
const flat = (s) => s.replace(/\s+/g, ' ');

test('what is over is not offered', async (p) => {
  const t = await text(p);
  assert.match(t, /next: today 19:30/); assert.doesNotMatch(t, /11:00/);
  assert.match(t, /Cheapest dates at SeatPlan: Sun 27 Dec 19:30, Tue 29 Dec 14:00 and 2 more/);
  assert.match(t, /Cheapest dates: Sun 27 Dec 19:30, Tue 29 Dec 14:00 \+2 more/);
  assert.match(t, /Tonight Show Sun 19:30/); assert.doesNotMatch(t, /Over Show/);
});
test('days and dates', async (p) => {
  const t = await text(p);
  assert.match(t, /Two days ago at night BBC · 25 Dec/); assert.match(t, /Yesterday BBC · yesterday/);
  assert.match(t, /HRV · Balanced · 22 Dec/, 'an old night says which one'); assert.match(t, /Sleep score · 22 Dec/);
});
test('a box that could not be refreshed says so, and Christmas is no fault', async (p) => {
  const t = await text(p);
  assert.match(t, /Couldn't be refreshed at the last update: this was read [56] hr ago/); assert.doesNotMatch(t, /Swap rate is from/);
});
test('home values: the working is folded and opens and closes', async (p) => {
  const box = () => p.evaluate(() => [...document.querySelectorAll('.block')].find((b) => /Home values/.test(b.textContent)).innerText.replace(/\s+/g, ' '));
  const tap = () => p.evaluate(() => document.querySelector('.bb-more.both summary').click());
  let t = await box(); assert.match(t, /Flat \+1\.5% in 12 months \+12\.3% since purchase Show more/); assert.doesNotMatch(t, /likely|Next door|SiteA|Price Index|Show less/);
  await tap(); t = await box(); assert.match(t, /Show less ▴ Flat Area flats likely \+5% to \+20% Next door: \+9\.1% includes SiteA estimates from Nov 2026/); assert.match(t, /UK House Price Index/); assert.doesNotMatch(t, /Show more/);
  await tap(); assert.doesNotMatch(await box(), /likely/);
});
test('seen on four days, then folded; what is new or changed comes back', async (p, ctx) => {
  const story = (t) => ({ title: t, link: 'https://x.example/' + t, source: 'BBC', time: '2026-12-26T08:00:00+00:00' }), act = (n) => ({ name: n, venue: n, walk_min: 5, link: 'https://x.example/' + n });
  let stories = ['A', 'B', 'C'].map(story), month = '2026-10', regular = ['P', 'Q', 'R'].map(act);
  await ctx.route('**/report.json*', (r) => r.fulfill(json({ title: 'News', updated: '2026-12-27T18:20+00:00', kept: [], tips: {}, coming_up: [], sections: [
    { name: '2. Local', blocks: [{ name: 'News', type: 'feed', items: stories }, { name: 'Crime', type: 'crime', month, total: 9, year_ago_total: 10, categories: [] }] }, { name: '3. Kids', blocks: [{ name: 'Days out', type: 'kids', part: 'regular', show_regular: 2, regular }] }] })));
  const q = await ctx.newPage(); q.on('pageerror', (e) => assert.fail(e.message));
  const open = async (d) => { await q.clock.setFixedTime(new Date('2026-12-' + d + 'T09:00:00Z')); await q.goto('https://news.test/index.html'); await q.waitForTimeout(150); };
  const look = async () => { await q.setViewportSize({ width: 412, height: 3000 }); await q.waitForTimeout(1250); };
  const box = (n) => q.evaluate((name) => [...document.querySelectorAll('.block')].find((b) => b.getAttribute('data-box') === name).innerText.replace(/\s+/g, ' '), n);
  for (const d of [20, 21, 22, 23]) { await open(d); await look(); assert.match(await box('News'), /A BBC/, 'day ' + d); }
  stories = [story('New')].concat(stories); regular = regular.concat([act('Fresh')]);
  await open(24);
  let t = await box('News'); assert.match(t, /New BBC/); assert.doesNotMatch(t, /A BBC|B BBC/); assert.match(t, /seen before ▾/);
  assert.strictEqual(await box('Crime'), 'CRIME Show more ▾');
  t = await box('Days out'); assert.match(t, /Fresh/, 'a new place is not hidden among the old ones'); assert.doesNotMatch(t, /P 🚶/);
  const tap = () => q.evaluate(() => document.querySelector('.block[data-box=News] .seen-btn').click());
  await tap(); assert.match(await box('News'), /A BBC.*Show less ▴/); await tap(); assert.doesNotMatch(await box('News'), /A BBC/);
  month = '2026-11'; await open(24); assert.match(await box('Crime'), /9 crimes in Nov 2026/, 'a new month is news again');
});
test('two devices share the days', async (p, ctx) => {
  const F = 'my-news-learned.json'; let gist = '{}', saves = 0;
  const route = async (c) => { await c.route('https://api.github.com/**', (r) => {
    if (r.request().method() === 'PATCH') { saves++; gist = JSON.parse(r.request().postData()).files[F].content; return r.fulfill(json({})); }
    return r.fulfill(json({ files: { [F]: { content: gist } } })); }); };
  const other = await ctx.browser().newContext({ viewport: { width: 412, height: 6000 }, timezoneId: 'Europe/London', serviceWorkers: 'block' });
  await other.route('**/*', (r) => { const u = new URL(r.request().url()); return u.pathname === '/index.html' ? r.fulfill({ contentType: 'text/html', body: fs.readFileSync(path.join(HERE, 'index.html')) }) : u.pathname === '/report.json' ? r.fulfill(json(report())) : r.fulfill({ status: 404, body: '' }); });
  await route(ctx); await route(other);
  const phone = await ctx.newPage(), pad = await other.newPage(); await phone.setViewportSize({ width: 412, height: 6000 });
  for (const q of [phone, pad]) { q.on('pageerror', (e) => assert.fail(e.message)); await q.addInitScript(() => localStorage.setItem('mynews.sync', '{"token":"t","gist":"g"}')); }
  const send = async (q) => { await q.evaluate(() => { document.dispatchEvent(new Event('visibilitychange')); }); await q.waitForTimeout(250); };
  const on = async (q, d) => { await q.clock.setFixedTime(new Date('2026-12-' + d + 'T09:00:00Z')); await q.goto('https://news.test/index.html'); await q.waitForTimeout(1350); await send(q); };
  const folded = (q) => q.evaluate(() => !!document.querySelector('.block[data-box="Home values"] .seen-old'));
  await on(phone, 20); await on(pad, 20); await on(pad, 21); await on(phone, 22); assert.strictEqual(await folded(phone), false);
  await on(phone, 23); assert.strictEqual(await folded(phone), false, 'three days before today: the same day on both counts once');
  await on(phone, 24); await on(pad, 24); assert.deepStrictEqual([await folded(phone), await folded(pad)], [true, true], 'the other device has never shown it on four days');
  assert.doesNotMatch(JSON.stringify(JSON.parse(gist).seen), /example|Flat|News|kids|box/); assert.ok(Object.keys(JSON.parse(gist).seen).length > 3);
  const n = saves; await send(phone); await send(pad); await send(phone); assert.strictEqual(saves, n, 'nothing new: nothing sent');
  await other.close();
});
test('not looked at, not folded', async (p, ctx) => {
  const q = await ctx.newPage(); await q.setViewportSize({ width: 412, height: 60 });
  for (const d of [20, 21, 22, 23, 24]) { await q.clock.setFixedTime(new Date('2026-12-' + d + 'T09:00:00Z')); await q.goto('https://news.test/index.html'); await q.waitForTimeout(1200); }
  assert.strictEqual(await q.evaluate(() => document.querySelectorAll('.seen-old').length), 0);
});
test('crime in two lines', async (p) => {
  const t = await text(p);
  assert.match(t, /90 crimes in Oct 2026 · ▼ 10% on a year earlier Mostly other theft 30, shoplifting 20, violence and sexual offences 15\. Police data, about two months late\./); assert.doesNotMatch(t, /Drugs|month before/);
});
test('prices and energy', async (p) => {
  const t = await text(p);
  assert.match(t, /now £1,299\.00 \(was £1,479\.00\)/); assert.match(t, /lowest seen £1,250\.00 \(20 Dec\) · ▼ £20\.00 this week/);
  assert.match(t, /One, Two block automatic checks/); assert.match(t, /last known £119\.00 at One earlier today/);
  assert.match(t, /Not worth switching yet: the best deal is £120 a year cheaper before exit fees/);
});
test('an update asked for by hand', async (p, ctx) => {
  const q = await ctx.newPage(), asked = []; let online = false;
  await ctx.route('https://api.github.com/**', (r) => { if (/dispatches/.test(r.request().url())) { asked.push(JSON.parse(r.request().postData() || '{}')); } return online ? r.fulfill({ status: 204, body: '' }) : r.abort(); });
  await q.addInitScript(() => localStorage.setItem('mynews.buildtoken', 'x'));
  await q.clock.setFixedTime(new Date('2026-12-27T20:30:00Z')); await q.goto('https://news.test/index.html'); await q.waitForTimeout(1500);
  const before = asked.length; assert.ok(before >= 1, 'old news: asked for on opening'); online = true;
  await q.evaluate(() => document.getElementById('refreshBtn').click()); await q.waitForTimeout(700);
  assert.strictEqual(asked.length, before + 1, 'the button asks again at once'); assert.deepStrictEqual(asked[before], { ref: 'main', inputs: { auto: 'true' } });
});
test('a day that is not kept any more', async (p, ctx) => {
  let asked = 0; const q = await ctx.newPage(); q.on('request', (r) => { if (/archive\/2026-01-01/.test(r.url())) { asked++; } });
  await q.clock.install({ time: new Date(NOW) }); await q.goto('https://news.test/index.html?date=2026-01-01'); await q.waitForTimeout(400); await q.clock.runFor(120000); await q.waitForTimeout(200);
  assert.match(await q.innerText('#updated'), /The news from 1 Jan isn't kept any more: only the last 14 days are/); assert.strictEqual(asked, 1);
});
const json = (body) => ({ contentType: 'application/json', body: JSON.stringify(body) });
test('ticks of this week stay when a past day is ticked', async (p, ctx) => {
  const plan = (monday) => json({ title: 'News', updated: '2026-12-29T09:20+00:00', kept: [], tips: {}, coming_up: [], sections: [{ name: '1. Health', screen: 'health', blocks: [{ name: 'Plan', type: 'training_plan', week_start: monday, week: 3, weeks: 12, start: '2026-12-01', targets: { strength: 2 }, 'this': {}, now: {}, core_of: 4 }] }] });
  await ctx.route('**/report.json*', (r) => r.fulfill(plan('2026-12-28'))); await ctx.route('**/archive/2026-12-27.json*', (r) => r.fulfill(plan('2026-12-21')));
  const q = await ctx.newPage(), tap = (k) => q.evaluate((s) => document.querySelector('[data-plan=' + s + ']').click(), k); await q.clock.setFixedTime(new Date('2026-12-29T09:30:00Z'));
  await q.goto('https://news.test/index.html'); await q.waitForTimeout(500); await tap('run');
  await q.goto('https://news.test/index.html?date=2026-12-27'); await q.waitForTimeout(500); await tap('swim');
  assert.deepStrictEqual(await q.evaluate(() => JSON.parse(localStorage.getItem('mynews.plan'))), { '2026-12-28': { run: 1 }, '2026-12-21': { swim: 1 } });
});
test('no connection does not stop the next request for a build', async (p, ctx) => {
  let asked = 0; await ctx.route('https://api.github.com/**', (r) => { if (/dispatches/.test(r.request().url())) { asked++; } return r.abort(); });
  const q = await ctx.newPage(); await q.addInitScript(() => localStorage.setItem('mynews.buildtoken', 'x')); await q.clock.setFixedTime(new Date('2026-12-27T20:30:00Z'));
  await q.goto('https://news.test/index.html'); await q.waitForTimeout(1500); const before = asked;
  await q.evaluate(() => window.dispatchEvent(new Event('online'))); await q.waitForTimeout(700); assert.ok(before >= 1 && asked > before);
});
test('the next morning', async (p) => {
  await p.clock.setFixedTime(new Date('2026-12-28T06:45:00Z')); await p.evaluate(() => document.getElementById('refreshBtn').click()); await p.waitForTimeout(500);
  assert.match(await text(p), /Yesterday BBC · 26 Dec/, 'the same news, drawn again for the new day');
});
test('an interrupted swipe puts the story back', async (p) => {
  const at = await p.evaluate(() => {
    const el = document.querySelector('.item'), fire = (type, x) => { const t = new Touch({ identifier: 1, target: el, clientX: x, clientY: 100 }); el.dispatchEvent(new TouchEvent(type, { bubbles: true, cancelable: true, touches: type === 'touchcancel' ? [] : [t], changedTouches: [t] })); };
    fire('touchstart', 300); fire('touchmove', 250); fire('touchmove', 150); const mid = el.style.transform; fire('touchcancel', 150); return [mid, el.style.transform];
  });
  assert.match(at[0], /translateX\(-/); assert.strictEqual(at[1], '');
});
test('nothing short enough', async (p) => {
  const tap = (sel) => p.evaluate((s) => document.querySelector(s).click(), sel), note = () => p.evaluate(() => { const n = document.querySelector('.time-none'); return n && n.style.display !== 'none' ? n.textContent : ''; });
  assert.strictEqual(await note(), '');
  await tap('[data-time="5"]'); assert.strictEqual(await note(), '', 'the short one fits');
  await p.evaluate(() => [...document.querySelectorAll('[data-sub]')].find((b) => /Podcasts/.test(b.textContent)).click());
  assert.strictEqual(await note(), 'Nothing here takes 5 minutes or less.');
  await tap('[data-time="0"]'); assert.strictEqual(await note(), '');
});
test('another window of the same browser', async (p, ctx) => {
  const q = await ctx.newPage(); await q.goto('https://news.test/index.html');
  await q.evaluate(() => localStorage.setItem('mynews.learned', JSON.stringify({ one: 1, two: 2 }))); await p.waitForTimeout(300);
  await p.evaluate(() => document.querySelector('[data-learn]').click()); await p.waitForTimeout(200);
  assert.strictEqual(await p.evaluate(() => Object.keys(JSON.parse(localStorage.getItem('mynews.learned'))).length), 3);
});

test('the morning brief: today only, and its lines lead to their screens', async (p, ctx) => {
  const brief = { date: '2026-12-27', since: '2026-12-26', more: 0, lines: [{ screen: 'health', text: '😴 You slept 7 h 10 min' }, { screen: 'news', text: '<b>x</b> up to 4.75%' }], facts: {}, ref: {} };
  const see = async (b, app) => {
    await ctx.unroute('**/report.json*').catch(() => {}); await ctx.route('**/report.json*', (r) => r.fulfill({ contentType: 'application/json', body: JSON.stringify(Object.assign(report(), { brief: b })) }));
    const q = await ctx.newPage(); q.on('pageerror', (e) => assert.fail(e.message)); await q.clock.setFixedTime(new Date(NOW)); await q.goto('https://news.test/index.html' + (app || '')); await q.waitForTimeout(700); return q;
  };
  const box = (q) => q.evaluate(() => { const e = document.getElementById('brief'); return e.offsetParent ? e.innerText.replace(/\s+/g, ' ').trim() : ''; });
  let q = await see(brief); assert.strictEqual(await box(q), '☀️ SINCE YESTERDAY 😴 You slept 7 h 10 min <b>x</b> up to 4.75%');
  assert.match(await q.getAttribute('#brief a', 'href'), /^#sec0$/); if (process.env.SHOTS) { await q.screenshot({ path: process.env.SHOTS + '/brief.png' }); } await q.close();
  q = await see(Object.assign({}, brief, { lines: [], since: '2026-12-24' })); assert.strictEqual(await box(q), '☀️ SINCE 24 DEC Nothing new that needs you.'); await q.close();
  q = await see(Object.assign({}, brief, { date: '2026-12-26' })); assert.strictEqual(await box(q), ''); await q.close();
  q = await see(undefined); assert.strictEqual(await box(q), ''); await q.close();
});

const text = async (p) => flat(await p.evaluate(() => { document.querySelectorAll('details').forEach((d) => { d.open = true; }); return document.body.innerText + ' ' + document.getElementById('glance').innerText; }));
(async () => {
  const b = await chromium.launch(); let bad = 0;
  await Promise.all(Object.keys(tests).map(async (name) => {
    const ctx = await b.newContext({ viewport: { width: 412, height: 915 }, timezoneId: 'Europe/London', locale: 'en-GB', serviceWorkers: 'block' }), errors = [];
    await ctx.route('**/*', (r) => { const u = new URL(r.request().url());
      if (u.host !== 'news.test') { return r.abort(); }
      if (u.pathname === '/index.html') { return r.fulfill({ contentType: 'text/html', body: fs.readFileSync(path.join(HERE, 'index.html')) }); }
      return u.pathname === '/report.json' ? r.fulfill({ contentType: 'application/json', body: JSON.stringify(report()) }) : r.fulfill({ status: 404, body: '' }); });
    const p = await ctx.newPage(); p.on('pageerror', (e) => errors.push(e.message)); await p.clock.setFixedTime(new Date(NOW));
    try { await p.goto('https://news.test/index.html'); await p.waitForTimeout(900); await tests[name](p, ctx); assert.deepStrictEqual(errors, []); console.log('ok   ' + name); }
    catch (e) { bad++; console.log('FAIL ' + name + ': ' + e.message.split('\n').slice(0, 6).join(' ').slice(0, 700)); }
    await ctx.close();
  }));
  await b.close(); console.log(bad ? bad + ' failed' : 'all passed'); process.exit(bad ? 1 : 0);
})();
