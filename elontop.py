"""Top Elon post-count traders: wallets with the most profit on resolved "Elon Musk # of tweets/posts" markets.

For each resolved market we read every trade (data-api v2 trades by condition) and work out each wallet's
profit: money from sells - money spent on buys + shares still held x the final payout (1 or 0).
Resolved markets never change, so each build only adds markets it has not read yet (within a time budget)
and keeps running totals in elonstate.json on the site. elontop.json holds the top wallets for the page.
Markets merged or split outside the order book (neg-risk conversions) are not seen, so numbers are close, not exact.
"""
import json, os, time, urllib.request, urllib.parse, urllib.error
import concurrent.futures as cf
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
SITE = os.environ.get('SITE_URL', 'https://smartmoney-2ym.pages.dev')
V2 = 'https://data-api.polymarket.com/v2/'
GAMMA = 'https://gamma-api.polymarket.com/'
BUDGET = float(os.environ.get('ELON_SECS', 150))
START_DAYS = 120          # first run: markets that ended in the last 120 days
TOP = 60
MIN_MARKETS = 5
UA = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130 Safari/537.36', 'Accept': 'application/json',
      'Accept-Encoding': 'identity'}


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


def F(p, *names, default=None):
    for n in names:
        if isinstance(p, dict) and p.get(n) not in (None, ''): return p[n]
    return default


def num(x):
    try: return float(x)
    except Exception: return 0.0


def is_elon_post(e):
    t = (str(e.get('slug', '')) + ' ' + str(e.get('title', ''))).lower()
    return 'elon' in t and ('tweet' in t or 'post' in t)


def resolved_markets(since):
    """Resolved Elon post-count markets that ended after `since` (ISO date)."""
    ev = {}
    for q in ('elon musk # tweets', 'elon musk tweets', 'elon musk posts', 'elon musk of tweets'):
        for page in range(1, 12):
            d = get(GAMMA + 'public-search?' + urllib.parse.urlencode({'q': q, 'events_status': 'closed', 'limit_per_type': 50, 'page': page}))
            rows = (d or {}).get('events') or []
            for e in rows:
                if is_elon_post(e) and str(e.get('endDate', '')) >= since: ev[e['slug']] = e
            if not rows or not ((d or {}).get('pagination') or {}).get('hasMore'): break
    s = get(GAMMA + 'series?slug=elon-tweets')
    for e in ((s[0] if isinstance(s, list) and s else s) or {}).get('events') or []:
        if e.get('closed') and str(e.get('endDate', '')) >= since: ev.setdefault(e['slug'], e)
    out = []
    for slug, e in ev.items():
        mk = e.get('markets')
        if not mk or not isinstance(mk, list) or 'outcomePrices' not in (mk[0] or {}):
            full = get(GAMMA + 'events?slug=' + urllib.parse.quote(slug))
            mk = (full[0] if isinstance(full, list) and full else {}).get('markets') or []
        for m in mk:
            try: px = [float(x) for x in json.loads(m.get('outcomePrices') or '[]')]
            except Exception: continue
            if len(px) != 2 or sorted(px) != [0.0, 1.0] or not m.get('conditionId'): continue
            out.append({'c': m['conditionId'], 'pay': px, 'end': str(m.get('endDate') or e.get('endDate', ''))[:10], 'ev': slug})
    return out


def market_pnl(cid, pay):
    """wallet -> [pnl, volume, name] for one resolved market."""
    rows, cur = [], None
    for _ in range(40):
        q = {'condition': cid, 'limit': 1000, 'taker_only': 'false'}
        if cur: q['cursor'] = cur
        d = get(V2 + 'trades?' + urllib.parse.urlencode(q))
        if d is None: return None
        r = d if isinstance(d, list) else (d.get('data') or [])
        cur = None if isinstance(d, list) else (d.get('pagination') or {}).get('next_cursor')
        rows += r
        if not cur or not r: break
    W = {}
    for x in rows:
        a = str(F(x, 'proxy_wallet', 'proxyWallet', default='')).lower()
        if not a: continue
        sz, px = num(F(x, 'size', 'amount')), num(F(x, 'price'))
        oi = F(x, 'outcome_index', 'outcomeIndex')
        if oi is None: oi = 0 if str(F(x, 'outcome', default='')).lower() == 'yes' else 1
        oi = int(oi)
        sell = str(F(x, 'side', default='')).upper() == 'SELL'
        w = W.setdefault(a, [0.0, 0.0, F(x, 'name', 'pseudonym', default='') or ''])
        usd = sz * px
        w[1] += usd
        # cash flow now, plus held shares worth the payout at the end
        w[0] += (usd - sz * pay[oi]) if sell else (sz * pay[oi] - usd)
    return W


def main():
    t0 = time.time()
    st = get(SITE + '/elonstate.json?t=' + str(int(t0))) or {}
    W = st.get('w') or {}           # a -> [pnl, vol, markets, wins, name]
    done = set(st.get('done') or [])
    since = st.get('since') or (datetime.now(timezone.utc) - timedelta(days=START_DAYS)).strftime('%Y-%m-%d')
    mk = [m for m in resolved_markets(since) if m['c'] not in done]
    mk.sort(key=lambda m: m['end'], reverse=True)   # newest first
    print(f'  elontop: {len(done)} markets read before, {len(mk)} new resolved markets since {since}')
    n = 0
    def one(m):
        if time.time() - t0 > BUDGET: return m, None
        return m, market_pnl(m['c'], m['pay'])
    with cf.ThreadPoolExecutor(6) as ex:
        for m, r in ex.map(one, mk):
            if r is None: continue
            for a, (p, v, nm) in r.items():
                w = W.setdefault(a, [0.0, 0.0, 0, 0, ''])
                w[0] += p; w[1] += v; w[2] += 1; w[3] += p > 0
                if nm and not str(nm).lower().startswith('0x'): w[4] = nm
            done.add(m['c']); n += 1
    W = {a: [round(w[0], 2), round(w[1], 2), w[2], w[3], w[4]] for a, w in W.items()}
    top = sorted(([a] + w for a, w in W.items() if w[2] >= MIN_MARKETS and w[0] > 0), key=lambda r: -r[1])[:TOP]
    out = {'built': int(time.time()), 'since': since, 'markets': len(done), 'min_markets': MIN_MARKETS,
           'w': [{'a': r[0], 'pnl': round(r[1]), 'vol': round(r[2]), 'm': r[3], 'win': r[4], 'n': r[5]} for r in top]}
    json.dump(out, open(os.path.join(HERE, 'elontop.json'), 'w', encoding='utf-8'), separators=(',', ':'))
    json.dump({'since': since, 'done': sorted(done), 'w': W}, open(os.path.join(HERE, 'elonstate.json'), 'w', encoding='utf-8'), separators=(',', ':'))
    print(f'  elontop: read {n} markets this build ({int(time.time() - t0)}s), {len(done)} total, {len(W)} wallets, top: '
          + ', '.join(f"{r['n'] or r['a'][:8]} {r['pnl']:+.0f}" for r in out['w'][:5]))


if __name__ == '__main__':
    main()
