"""Wallet Scout: profitable Polymarket wallets with a steady, upward PnL curve and small drawdowns.

Candidates come from the Polymarket leaderboard (all-time + this month, overall + categories).
For each wallet we read its daily PnL curve and measure:
  pnl   all-time profit            p30 / p90  profit over the last 30 / 90 days
  dd    worst drop from a running peak, as a share of the best PnL ever reached (0.12 = 12%)
  cdd   how far below its peak it is right now
  r2    how straight the curve is (1.0 = perfectly steady climb)
  up    share of weeks that ended higher than they started
Writes scout.json. Each build refreshes the stalest wallets within a time budget and keeps the rest
from the previous copy on the site, so the list grows and stays fresh without slowing the build.
"""
import json, os, time, math, urllib.request, urllib.parse, urllib.error
import concurrent.futures as cf

HERE = os.path.dirname(os.path.abspath(__file__))
SITE = os.environ.get('SITE_URL', 'https://smartmoney-2ym.pages.dev')
V2 = 'https://data-api.polymarket.com/v2/'
MIN_PNL = 20000
BUDGET = float(os.environ.get('SCOUT_SECS', 120))
STALE = 3 * 86400          # re-measure a wallet every 3 days
UA = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130 Safari/537.36', 'Accept': 'application/json'}
CATS = ['politics', 'geopolitics', 'culture', 'finance', 'tech', 'crypto', 'economics', 'sports', 'weather', 'mentions']


def get(url, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 429: return None
        except Exception:
            pass
        time.sleep(1.5 * (i + 1))
    return None


def num(x):
    try: return float(x)
    except Exception: return None


def candidates():
    combos = [('all', None, 12), ('month', None, 5)] + [('all', c, 2) for c in CATS] + [('month', c, 1) for c in CATS]
    def crawl(combo):
        period, cat, pages = combo; out = []; cur = ''
        for _ in range(pages):
            q = f'{V2}leaderboard?time_period={period}&limit=200' + (f'&category={cat}' if cat else '') + (f'&cursor={urllib.parse.quote(cur)}' if cur else '')
            j = get(q)
            if not j or not j.get('data'): break
            for r in j['data']:
                a = str(r.get('user_id') or r.get('proxy_wallet') or '').lower()
                if a.startswith('0x'):
                    out.append((a, r.get('user_name') or '', r.get('profile_image') or r.get('profile_image_optimized') or '',
                                r.get('x_username') or '', num(r.get('pnl')) if period == 'all' and not cat else None))
            cur = (j.get('pagination') or {}).get('next_cursor') or ''
            if not cur: break
        return out
    C = {}
    with cf.ThreadPoolExecutor(8) as ex:
        for rows in ex.map(crawl, combos):
            for a, n, img, x, pnl in rows:
                c = C.setdefault(a, {'n': '', 'img': '', 'x': '', 'pnl': None})
                c['n'] = c['n'] or n; c['img'] = c['img'] or img; c['x'] = c['x'] or x
                if pnl is not None: c['pnl'] = pnl
    return C


def series(a):
    d = get(V2 + 'user-pnl?' + urllib.parse.urlencode({'user': a, 'interval': 'all', 'fidelity': '1d'}))
    rows = d if isinstance(d, list) else ((d or {}).get('data') or [])
    if isinstance(rows, dict): rows = rows.get('series') or rows.get('points') or []
    pts = []
    for x in rows:
        t = x.get('t', x.get('timestamp')); v = None
        for k in ('economic_pnl', 'p', 'pnl', 'value'):
            if x.get(k) is not None: v = num(x[k]); break
        if t is None or v is None: continue
        t = num(t)
        if t and t > 1e11: t /= 1000
        pts.append((t, v))
    return sorted(pts)


def measure(pts):
    if len(pts) < 30: return None
    ts = [p[0] for p in pts]; vs = [p[1] for p in pts]
    pnl = vs[-1]; now = ts[-1]
    def at(days):
        cut = now - days * 86400
        prev = [v for t, v in pts if t <= cut]
        return pnl - (prev[-1] if prev else vs[0])
    # worst fall from a running peak, measured against the best PnL ever reached (so tiny early peaks don't dominate)
    peak, drop = vs[0], 0.0
    for v in vs:
        peak = max(peak, v); drop = max(drop, peak - v)
    top = max(vs)
    mdd = min(1.0, drop / top) if top > 0 else 1.0
    cdd = (top - pnl) / top if top > 0 else 1
    n = len(vs); mx = sum(ts) / n; my = sum(vs) / n
    sxx = sum((t - mx) ** 2 for t in ts); sxy = sum((t - mx) * (v - my) for t, v in zip(ts, vs)); syy = sum((v - my) ** 2 for v in vs)
    r2 = (sxy * sxy / (sxx * syy)) if sxx > 0 and syy > 0 and sxy > 0 else 0.0
    wk = [vs[i] for i in range(0, n, 7)] + [vs[-1]]
    up = sum(1 for i in range(1, len(wk)) if wk[i] > wk[i - 1]) / max(1, len(wk) - 1)
    step = max(1, n // 48)
    spark = [round(v) for v in vs[::step]] + ([round(vs[-1])] if (n - 1) % step else [])
    return {'pnl': round(pnl), 'p30': round(at(30)), 'p90': round(at(90)), 'dd': round(mdd, 3), 'cdd': round(cdd, 3),
            'r2': round(r2, 3), 'up': round(up, 3), 'days': int((now - ts[0]) / 86400), 'spark': spark}


def main():
    t0 = time.time()
    prev = get(SITE + '/scout.json?t=' + str(int(t0))) or {}
    W = {w['a']: w for w in (prev.get('w') or []) if isinstance(w, dict) and w.get('a')}
    SKIP = {a: ts for a, ts in (prev.get('skip') or {}).items() if t0 - ts < STALE}   # measured, under the profit bar
    C = candidates()
    print(f'  scout: {len(C)} leaderboard wallets, {len(W)} measured before')
    # who to (re)measure: never measured first, then the stalest; skip known small all-time profits
    todo = [a for a, c in C.items() if a not in W and a not in SKIP and (c['pnl'] is None or c['pnl'] >= MIN_PNL)]
    todo += sorted([a for a in W if t0 - W[a].get('ts', 0) > STALE], key=lambda a: W[a].get('ts', 0))
    done = 0
    def one(a):
        if time.time() - t0 > BUDGET: return a, None
        return a, measure(series(a))
    with cf.ThreadPoolExecutor(8) as ex:
        for a, m in ex.map(one, todo[:1500]):
            if m is None:
                if time.time() - t0 <= BUDGET:
                    if a in W: W[a]['ts'] = int(t0)
                    else: SKIP[a] = int(t0)
                continue
            if m['pnl'] < MIN_PNL:
                SKIP[a] = int(t0); W.pop(a, None); continue
            c = C.get(a, {})
            W[a] = {'a': a, 'n': c.get('n') or (W.get(a) or {}).get('n') or '', 'img': c.get('img') or (W.get(a) or {}).get('img') or '',
                    'x': c.get('x') or (W.get(a) or {}).get('x') or '', **m, 'ts': int(t0)}
            done += 1
    keep = [w for w in W.values() if (w.get('pnl') or 0) >= MIN_PNL]
    keep.sort(key=lambda w: -(w.get('r2', 0) * (1 - min(1, w.get('dd', 1)))))
    out = {'built': int(time.time()), 'min': MIN_PNL, 'n': len(keep), 'w': keep, 'skip': SKIP}
    json.dump(out, open(os.path.join(HERE, 'scout.json'), 'w', encoding='utf-8'), separators=(',', ':'))
    print(f'  scout: measured {done} this build, {len(keep)} wallets with ${MIN_PNL // 1000}K+ profit ({int(time.time() - t0)}s, {max(0, len(todo) - done)} left for later)')


if __name__ == '__main__':
    main()
