"""Trending: the Polymarket events with the most volume in the last 24h, who is trading them,
and notes on wallets worth a look. Writes trending.json for the Trending menu (loaded on demand).

Called from build.py. Best-effort: any failure leaves the rest of the build alone.
  1. Events: Gamma /events ordered by 24h volume (plus a 'heating up' ratio vs the 7-day daily average).
  2. Trades: the latest trades in each event's busiest markets (data-api v2, same as build.py).
  3. Wallets: the biggest wallets get their public profile (join date, X) and all-time PnL,
     then plain-English notes: new account betting big, proven winner, whale, long shot, against the crowd...
"""
import json, os, time, urllib.parse
import concurrent.futures as cf

import build as B   # shared helpers: get, F, rows_of, norm_ts, V2, cat_of, pnl_series, public_profile, load_wallets

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_FILE = os.path.join(HERE, 'trending.json')
GAMMA = 'https://gamma-api.polymarket.com/events'
N_EVENTS = int(os.environ.get('TRENDING_EVENTS', 30))
SKIP_CATS = {'Sports', 'Esports', 'Crypto'}   # left out of Trending
MKTS_PER_EVENT = 3           # busiest markets per event to read trades from
PAGES = 4                    # 100 trades a page
MIN_USD = 50                 # ignore smaller trades
TOP_PER_EVENT = 8
PROFILE_WALLETS = 150        # biggest wallets that get profile + PnL lookups
HOURS = 24

CATS = [('Sports', ('sports', 'nba', 'nfl', 'nhl', 'mlb', 'soccer', 'tennis', 'cricket', 'ufc', 'f1', 'golf', 'games')),
        ('Esports', ('esports', 'counter strike', 'cs2', 'dota', 'league of legends', 'valorant')),
        ('Crypto', ('crypto', 'bitcoin', 'ethereum', 'solana', 'xrp', 'crypto prices')),
        ('World', ('geopolitics', 'iran', 'israel', 'china', 'ukraine', 'russia')),
        ('Culture', ('culture', 'tweet markets', 'movies', 'music', 'poty', 'mentions')),
        ('Economy', ('fed', 'fomc', 'economy', 'inflation', 'oil', 'commodities', 'stocks', 'ai', 'tech', 'ceo')),
        ('Politics', ('politics', 'elections', 'election', 'senate', 'trump', 'midterms', 'main election'))]


def _num(v):
    try: return float(v)
    except (TypeError, ValueError): return 0.0


def _ts(s):
    if not s: return 0
    try:
        from datetime import datetime
        return int(datetime.fromisoformat(str(s).replace('Z', '+00:00')).timestamp())
    except Exception:
        return 0


def _jl(s):
    try: return json.loads(s) if isinstance(s, str) else (s or [])
    except Exception: return []


def _cat(ev):
    labels = [str(t.get('label') or t.get('slug') or '').lower() for t in (ev.get('tags') or [])]
    for c, keys in CATS:
        if any(l in keys for l in labels): return c
    c = B.cat_of(ev.get('title') or '')
    return {'US politics': 'Politics', 'Iran/Israel': 'World', 'Tech & economy': 'Economy', 'Pop culture': 'Culture', 'Mention': 'Culture'}.get(c, c)


def events():
    d = []
    for off in (0, 50, 100):     # Gamma serves /events pages over 50 only gzipped, so page by 50
        page = B.get(f'{GAMMA}?closed=false&active=true&limit=50&offset={off}&order=volume24hr&ascending=false', quiet=True)
        if not isinstance(page, list) or not page: break
        d += page
    if not d: return []
    now, out = time.time(), []
    for e in d:
        mk = [m for m in (e.get('markets') or []) if not m.get('closed') and m.get('conditionId')]
        if not mk: continue
        if _cat(e) in SKIP_CATS: continue
        mk.sort(key=lambda m: -_num(m.get('volume24hr')))
        v24, v7 = _num(e.get('volume24hr')), _num(e.get('volume1wk'))
        age_d = (now - _ts(e.get('createdAt') or e.get('startDate'))) / 86400
        # 24h volume vs the average day of the 6 days before it (needs 2+ days of history)
        days = min(age_d, 7) - 1
        spike = round(v24 / ((v7 - v24) / days), 1) if days >= 1 and v7 - v24 > 0 else None
        markets = []
        for m in mk:
            outs, px = _jl(m.get('outcomes')), [_num(x) for x in _jl(m.get('outcomePrices'))]
            markets.append({'cid': m['conditionId'], 'name': m.get('groupItemTitle') or m.get('question') or '',
                            'q': m.get('question') or '', 'outs': outs or ['Yes', 'No'], 'px': px,
                            'v24': _num(m.get('volume24hr')), 'slug': m.get('slug') or ''})
        out.append({'id': str(e.get('id')), 't': e.get('title') or '', 'slug': e.get('slug') or '',
                    'url': 'https://polymarket.com/event/' + (e.get('slug') or ''),
                    'img': e.get('icon') or e.get('image') or '', 'cat': _cat(e),
                    'v24': round(v24), 'v7': round(v7), 'vol': round(_num(e.get('volume'))),
                    'liq': round(_num(e.get('liquidity'))), 'end': _ts(e.get('endDate')),
                    'created': _ts(e.get('createdAt')), 'spike': spike, 'nm': len(mk), 'markets': markets})
        if len(out) >= N_EVENTS: break
    return out


_MKEY = {'k': None}
def market_trades(cid):
    """Latest trades in one market (newest first), stopping once older than HOURS."""
    cutoff = time.time() - HOURS * 3600
    keys = [_MKEY['k']] if _MKEY['k'] else ['market', 'condition_id', 'conditionId', 'market_id']
    for key in keys:
        rows, cur, ok = [], None, False
        for _ in range(PAGES):
            q = {key: cid, 'limit': 100, 'taker_only': 'false'}
            if cur: q['cursor'] = cur
            d = B.get(B.V2 + 'trades?' + urllib.parse.urlencode(q), quiet=True)
            if d is None: break
            r, cur = B.rows_of(d)
            r = r or []
            mine = [x for x in r if (B.F(x, 'condition_id', 'conditionId') or '') == cid]
            if r and not mine: break          # this parameter name is ignored -> try the next one
            ok = True
            rows += mine
            if not cur or not r: break
            if min(B.norm_ts(x) or cutoff for x in r) < cutoff: break
        if ok:
            _MKEY['k'] = key
            return [x for x in rows if B.norm_ts(x) >= cutoff]
    return []


def _usd(x):
    sh, px = _num(B.F(x, 'size', default=0)), _num(B.F(x, 'price', default=0))
    u = B.F(x, 'usdc_size', 'usdcSize')
    return (_num(u) if u is not None else sh * px), sh, px


def _money(v):
    a = abs(v)
    s = f'${a / 1e6:.1f}M' if a >= 1e6 else f'${a / 1e3:.0f}K' if a >= 1e3 else f'${a:.0f}'
    return ('-' if v < 0 else '') + s


def main():
    t0 = time.time()
    print('\n== trending ==')
    EV = events()
    if not EV:
        print('  trending: no events from Gamma'); return
    jobs = [(i, m) for i, e in enumerate(EV) for m in e['markets'][:MKTS_PER_EVENT]]
    # first call alone, so the working parameter name is known before the parallel run
    first = market_trades(jobs[0][1]['cid'])
    with cf.ThreadPoolExecutor(8) as ex:
        rest = list(ex.map(lambda j: market_trades(j[1]['cid']), jobs[1:]))
    fetched = [first] + rest
    print(f'  trending: {len(EV)} events, {sum(len(r) for r in fetched)} trades from {len(jobs)} markets ({_MKEY["k"]})')

    W = {}          # wallet -> totals across every trending event
    names, imgs = {}, {}
    for e in EV:
        e['_w'], e['_n'], e['_flow'], e['_old'] = {}, 0, [0.0, 0.0], time.time()
    for (i, m), rows in zip(jobs, fetched):
        e = EV[i]
        for x in rows:
            side = str(B.F(x, 'side', default='')).upper()
            a = str(B.F(x, 'proxy_wallet', 'proxyWallet', 'user', 'wallet', 'taker') or '').lower()
            usd, sh, px = _usd(x)
            if side not in ('BUY', 'SELL') or not a.startswith('0x') or usd < MIN_USD: continue
            e['_n'] += 1
            e['_old'] = min(e['_old'], B.norm_ts(x) or e['_old'])
            oi = B.F(x, 'outcome_index', 'outcomeIndex')
            out = str(B.F(x, 'outcome') or '')
            if oi is None: oi = 0 if out.lower() in ('yes', (m['outs'] or ['Yes'])[0].lower()) else 1
            oi = int(_num(oi))
            label = (m['name'] + ' · ' if e['nm'] > 1 and m['name'] else '') + (out or (m['outs'][oi] if oi < len(m['outs']) else ''))
            if side == 'BUY': e['_flow'][min(oi, 1)] += usd
            nm = B.F(x, 'name', 'pseudonym')
            if nm and a not in names: names[a] = nm
            im = B.F(x, 'profile_image', 'profileImage')
            if im: imgs[a] = im
            pw = e['_w'].setdefault(a, {'b': 0.0, 's': 0.0, 'n': 0, 'pos': {}})
            pw['n'] += 1
            pw['b' if side == 'BUY' else 's'] += usd
            p = pw['pos'].setdefault(label, {'b': 0.0, 'sh': 0.0, 's': 0.0, 'oi': oi, 'url': B.market_url(m['slug'], e['slug'])})
            if side == 'BUY': p['b'] += usd; p['sh'] += sh
            else: p['s'] += usd
            g = W.setdefault(a, {'v': 0.0, 'b': 0.0, 's': 0.0, 'ev': set(), 'bets': []})
            g['v'] += usd; g['ev'].add(i)
            g['b' if side == 'BUY' else 's'] += usd

    # biggest bet per wallet per event
    for i, e in enumerate(EV):
        tot = sum(e['_flow']) or 1
        for a, pw in e['_w'].items():
            lab, p = max(pw['pos'].items(), key=lambda kv: kv[1]['b'] - kv[1]['s'])
            net = p['b'] - p['s']
            avg = p['b'] / p['sh'] if p['sh'] else 0
            crowd = e['_flow'][min(p['oi'], 1)] / tot      # share of buy money on the same side
            W[a]['bets'].append({'e': i, 'lab': lab, 'net': net, 'b': pw['b'], 's': pw['s'], 'avg': avg, 'crowd': crowd, 'n': pw['n'], 'url': p['url']})

    # profiles + all-time PnL for the biggest wallets
    tracked = {w['address'].lower(): w.get('name') or '' for w in B.load_wallets('wallets.json')}
    top = sorted(W, key=lambda a: -W[a]['v'])[:PROFILE_WALLETS]
    for a in tracked:
        if a in W and a not in top: top.append(a)
    def prof(a):
        p = B.public_profile(a) or {}
        try: s = B.pnl_series(a)
        except Exception: s = []
        return a, p, (s[-1][1] if s else None)
    with cf.ThreadPoolExecutor(8) as ex:
        info = {a: (p, pnl) for a, p, pnl in ex.map(prof, top)}

    now = time.time()
    wallets = {}
    for a in top:
        g, (p, pnl) = W[a], info.get(a, ({}, None))
        name = tracked.get(a) or p.get('name') or names.get(a) or p.get('pseudonym') or ''
        joined = _ts(p.get('createdAt'))
        days = int((now - joined) / 86400) if joined else None
        bets = sorted(g['bets'], key=lambda b: -abs(b['net']))
        big = bets[0] if bets else None
        tags, notes, score = [], [], 0
        if a in tracked:
            tags.append('Tracked'); notes.append('One of your tracked smart-money wallets.'); score += 3
        if days is not None and days <= 14 and g['b'] >= 2000:
            tags.append('New wallet'); score += 4
            notes.append(f'New account: joined {days} day{"s" if days != 1 else ""} ago and already bought {_money(g["b"])} in trending markets. Fresh wallets making big bets can mean someone knows something.')
        elif not p and g['b'] >= 5000:
            tags.append('No profile'); score += 1
            notes.append(f'No public Polymarket profile, yet bought {_money(g["b"])} today.')
        if pnl is not None and pnl >= 50000:
            tags.append('Winner'); score += 3
            notes.append(f'Proven winner: +{_money(pnl)} all-time profit.')
        elif pnl is not None and pnl <= -25000:
            tags.append('Losing'); score += 1
            notes.append(f'Down {_money(-pnl)} all-time. Some traders fade wallets like this.')
        if big and big['net'] >= 50000:
            tags.append('Whale'); score += 2
            notes.append(f'Whale bet: {_money(big["net"])} net on {big["lab"]} in "{EV[big["e"]]["t"]}".')
        if big and big['net'] >= 3000 and 0 < big['avg'] <= 0.2:
            tags.append('Long shot'); score += 2
            notes.append(f'Long-shot bet: {_money(big["net"])} on {big["lab"]} at {big["avg"] * 100:.0f}¢ average (pays about {1 / big["avg"]:.0f}x if right).')
        if big and big['net'] >= 5000 and big['crowd'] < 0.3:
            tags.append('Contrarian'); score += 2
            notes.append(f'Against the crowd: only {big["crowd"] * 100:.0f}% of the buying in this event went the same way.')
        if big and big['net'] >= 5000 and len(g['ev']) == 1 and (days is None or days <= 60):
            tags.append('One market'); score += 1
            notes.append('All of its trending activity is in this one event.')
        gross = g['b'] + g['s']
        if gross >= 10000 and g['s'] >= 0.4 * gross and abs(g['b'] - g['s']) < 0.2 * gross:
            tags.append('Market maker'); score -= 3
            notes.append(f'Buys and sells both ways ({_money(g["b"])} in, {_money(g["s"])} out). Likely a market maker or scalper, so not much of a signal.')
        if p.get('xUsername'):
            notes.append(f'X: @{p["xUsername"]}' + (' (verified)' if p.get('verifiedBadge') else ''))
        wallets[a] = {'n': name, 'img': p.get('profileImage') or imgs.get(a) or '', 'pnl': None if pnl is None else round(pnl),
                      'joined': joined or None, 'x': p.get('xUsername') or '', 'v': round(g['v']), 'b': round(g['b']), 's': round(g['s']),
                      'ne': len(g['ev']), 'tags': tags, 'notes': notes, 'score': score,
                      'big': None if not big else {'e': big['e'], 'lab': big['lab'], 'net': round(big['net']), 'avg': round(big['avg'], 3), 'url': big['url']}}

    ev_out = []
    for i, e in enumerate(EV):
        tops = sorted(e['_w'].items(), key=lambda kv: -(kv[1]['b'] + kv[1]['s']))[:TOP_PER_EVENT]
        rows = []
        for a, pw in tops:
            b = next((x for x in W[a]['bets'] if x['e'] == i), None)
            rows.append({'a': a, 'n': (wallets.get(a) or {}).get('n') or names.get(a) or '', 'b': round(pw['b']), 's': round(pw['s']),
                         'lab': b['lab'] if b else '', 'net': round(b['net']) if b else 0, 'avg': round(b['avg'], 3) if b else 0, 'k': pw['n']})
        ev_out.append({k: e[k] for k in ('id', 't', 'url', 'img', 'cat', 'v24', 'v7', 'vol', 'liq', 'end', 'created', 'spike', 'nm')} | {
            'mk': [[m['name'], m['outs'][:2], [round(x, 3) for x in m['px'][:2]], round(m['v24']), B.market_url(m['slug'], e['slug'])] for m in e['markets'][:4]],
            'nt': e['_n'], 'nw': len(e['_w']), 'span': round((time.time() - e['_old']) / 3600, 1) if e['_n'] else 0,
            'flow': [round(x) for x in e['_flow']], 'top': rows})
    out = {'built': int(time.time()), 'hours': HOURS, 'events': ev_out, 'wallets': wallets}
    json.dump(out, open(OUT_FILE, 'w', encoding='utf-8'), separators=(',', ':'))
    print(f'  trending: {len(ev_out)} events, {len(wallets)} wallets profiled, '
          f'{sum(1 for w in wallets.values() if w["score"] >= 2)} interesting, {time.time() - t0:.0f}s')


if __name__ == '__main__':
    main()
