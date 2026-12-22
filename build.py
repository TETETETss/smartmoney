"""Smart Money (copy) build: fetch the wallets' Polymarket positions and PnL, inject into template.html -> index.html.
Usage: python3 build.py   (needs wallets.json next to it; writes data.json and index.html)"""
import json, time, urllib.request, urllib.parse, re, os, sys, threading

HERE = os.path.dirname(os.path.abspath(__file__))
MIN_VALUE = float(os.environ.get('MIN_VALUE', 10))      # ignore positions worth less than this ($)
MIN_TRADERS = int(os.environ.get('MIN_TRADERS', 2))
# Squad view: cards built from only these wallets (SloppyDonny, jesuslovesy0u, Faston, Jamieeee, -Dominus-)
SQUAD = {'0x9b2fcb79bdb8a6a6174da327e9335f7889c6d8f8', '0x1e934f01216bf34b277eaeebe2c81183bed278bc', '0xa7fea388f955a9517067111030eb771c6d911f3e',
         '0x8a4ec9c5684b23599bb1dd827b8a5673c2fab38c', '0x5415c298dde8c84f4ba726d36b411df6e9a72a6e'}
SOLO_MIN = float(os.environ.get('SOLO_MIN', 0))   # 0 = only markets held by MIN_TRADERS+ traders; set e.g. 250 to also show big single-trader bets

import urllib.error
def get(url, tries=3, quiet=False):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36', 'Accept': 'application/json'})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            body = e.read()[:200].decode('utf-8', 'replace')
            if e.code < 500 and e.code != 429:   # not worth retrying
                if not quiet: print('  failed', url[:80], e.code, body)
                return None
            err = f'{e.code} {body}'
        except Exception as e:
            err = str(e)
        time.sleep(1.5 * (i + 1))
    if not quiet: print('  failed', url[:80], err)
    return None

DEBUG = {}
_DBG_LOCK = threading.Lock()
def dbg(k, v):
    with _DBG_LOCK:
        if k not in DEBUG: DEBUG[k] = v
        json.dump(DEBUG, open(os.path.join(HERE, 'debug.json'), 'w', encoding='utf-8'), indent=1, default=str)

V2 = 'https://data-api.polymarket.com/v2/'
def try_get(route, params):
    """try a few names for the wallet parameter; return first non-error JSON"""
    a = params.pop('_addr')
    for key in ('user', 'address', 'wallet', 'proxy_wallet'):
        q = dict(params); q[key] = a
        url = V2 + route + '?' + urllib.parse.urlencode(q)
        d = get(url, quiet=True)
        if d is not None:
            dbg(route + ' url', url); return d, key
        dbg(route + ' fail ' + key, url)
    return None, None

def rows_of(d):
    if isinstance(d, list): return d, None
    if isinstance(d, dict):
        r = d.get('data')
        if isinstance(r, dict): r = r.get('positions') or r.get('items') or r.get('data') or []
        return (r or []), (d.get('pagination') or {}).get('next_cursor')
    return [], None

def positions(addr):
    out, cur = [], None
    for _ in range(60):
        prm = {'_addr': addr, 'limit': 100}
        if cur: prm['cursor'] = cur
        d, key = try_get('positions', prm)
        if d is None: break
        dbg('positions sample', d if not isinstance(d, dict) else {k: (v[:2] if isinstance(v, list) else v) for k, v in d.items()})
        rows, cur = rows_of(d); out += rows
        if not cur or not rows: break
    print('  positions:', len(out)); return out

def pnl_series(addr):
    for prm in ({'interval': 'all', 'fidelity': '1d'}, {'interval': 'max', 'fidelity': '1d'}, {}):
        d, key = try_get('user-pnl', dict(prm, _addr=addr))
        if d is None: continue
        dbg('pnl sample', d if isinstance(d, dict) and not isinstance(d.get('data'), list) else (d[:3] if isinstance(d, list) else {**d, 'data': d['data'][:3]}))
        rows = d if isinstance(d, list) else (d.get('data') or [])
        if isinstance(rows, dict): rows = rows.get('series') or rows.get('points') or []
        pts = []
        for x in rows:
            t = x.get('t', x.get('timestamp', x.get('time'))); v = F(x,'p','economic_pnl','position_pnl','pnl','value')
            if t is None or v is None: continue
            if isinstance(t, str):
                import datetime; t = datetime.datetime.fromisoformat(t.replace('Z', '+00:00')).timestamp()
            pts.append((float(t) / (1000 if float(t) > 1e11 else 1), float(v)))
        if pts: return sorted(pts)
    print('  pnl: no data'); return []

def F(p, *names, default=None):
    for n in names:
        if n in p and p[n] is not None: return p[n]
    return default

def public_profile(addr):
    return get('https://gamma-api.polymarket.com/public-profile?address=' + addr, quiet=True) or {}

# Polymarket's default "name" is the checksum address plus a timestamp, e.g.
# 0x66E7…BcD1-1771870353938. That is not a name the trader chose.
_ADDRISH = re.compile(r'^0x[0-9a-fA-F]{8,}')
def looks_like_addr(s):
    return bool(_ADDRISH.match(str(s or '').strip()))

def good_label(*cands):
    for c in cands:
        c = str(c or '').strip()
        if c and not looks_like_addr(c):
            return c
    return ''

PROFILE_CACHE = 'profiles.json'
_PROFILES = None

def load_profile_cache():
    """Local file, then the copy published with the previous deploy. A fresh CI checkout still reuses names."""
    cache = {}
    path = os.path.join(HERE, PROFILE_CACHE)
    if os.path.exists(path):
        try:
            raw = json.load(open(path, encoding='utf-8'))
            if isinstance(raw, dict):
                cache.update({k.lower(): v for k, v in raw.items() if str(k).startswith('0x') and isinstance(v, dict)})
        except Exception as e:
            print('  profile cache unreadable', e)
    remote = get(SITE_URL + '/' + PROFILE_CACHE + '?t=' + str(int(time.time())), quiet=True) or {}
    if isinstance(remote, dict):
        for k, v in remote.items():
            if not str(k).startswith('0x') or not isinstance(v, dict):
                continue
            k = k.lower()
            if k not in cache or int(v.get('at') or 0) > int((cache.get(k) or {}).get('at') or 0):
                cache[k] = v
    return cache

def save_profile_cache(cache):
    out = {k: v for k, v in cache.items() if str(k).startswith('0x') and isinstance(v, dict)}
    json.dump(out, open(os.path.join(HERE, PROFILE_CACHE), 'w', encoding='utf-8'), separators=(',', ':'))

def ensure_profiles(addrs):
    """Fetch public profiles only for wallets we have not cached. Empty results are retried after 2 hours, not every run."""
    global _PROFILES
    if _PROFILES is None:
        _PROFILES = load_profile_cache()
    now = int(time.time())
    need = []
    for a in addrs:
        a = a.lower()
        hit = _PROFILES.get(a)
        if hit and (hit.get('name') or now - int(hit.get('at') or 0) < 2 * 3600):
            continue
        need.append(a)
    print(f'profiles: {len(set(x.lower() for x in addrs)) - len(need)} cached, fetching {len(need)}')
    def one(a):
        p = public_profile(a) or {}
        raw = str(p.get('name') or '')
        m = re.match(r'^(0x[0-9a-fA-F]{40})', raw)
        # User-set name first. The address-shaped default is skipped so the pseudonym (Wee-Pig) wins.
        name = good_label(p.get('name'), p.get('pseudonym'))
        img = (p.get('profileImage') or p.get('profile_image') or '').strip()
        return a, {'name': name, 'img': img, 'at': now, 'addr': m.group(1) if m else ''}
    if need:
        # Four at a time. get() already backs off on HTTP 429.
        with cf.ThreadPoolExecutor(4) as ex:
            for a, rec in ex.map(one, need):
                _PROFILES[a] = rec
        save_profile_cache(_PROFILES)
    return _PROFILES

def short_addr(addr, hint=''):
    prof = (_PROFILES or {}).get(str(addr or '').lower()) or {}
    core = prof.get('addr') or ''
    if not core:
        m = re.match(r'^(0x[0-9a-fA-F]{40})', str(hint or ''))
        core = m.group(1) if m else str(addr or '')
    if not core.startswith('0x') and not core.startswith('0X'):
        core = '0x' + core
    core = core[:42]
    if len(core) < 10:
        return core or '?'
    return core[:6] + '…' + core[-4:]

def display_name(addr, *hints):
    """Prefer a real name, then the auto pseudonym. Address-shaped defaults become 0x66E7…BcD1."""
    addr = str(addr or '').lower()
    prof = (_PROFILES or {}).get(addr) or {}
    name = good_label(*hints, prof.get('name'))
    if name:
        return name
    return short_addr(addr, next((str(h) for h in hints if looks_like_addr(h)), ''))

def name_of(addr, given):
    if given and not looks_like_addr(given):
        return given
    ensure_profiles([addr])
    return display_name(addr, given)

def wallet_avatars(W):
    """Name -> Polymarket profile image. Uses the profile cache; missing pictures fall back to a letter."""
    profs = ensure_profiles([w['address'] for w in W])
    av = {}
    for w in W:
        a = w['address'].lower()
        img = ((profs.get(a) or {}).get('img') or '').strip()
        name = display_name(a, w.get('name'))
        if name and img and not looks_like_addr(name):
            av[name] = img
    print(f'avatars: {len(av)} of {len(W)}')
    return av

CATS = [('Mention', r'\b(say|says|said|mention|mentions|mentioned|tweet|post)\b.*["\u201c]|\bmention'),
        ('Pop culture', r'(movie|film|oscar|academy award|emmy|grammy|golden globe|james bond|halftime|super bowl|big game|album|song|spotify|netflix|box office|top grossing|actor|actress|best picture|searched|time person of the year|pregnant|marvel|avengers|spider-man| as [a-z]+ [a-z]+\?$|taylor swift|drake|kardashian|celebrity)'),
        ('Sports', r'\b(nba|nfl|nhl|mlb|ufc|premier league|champions league|la liga|serie a|bundesliga|world cup|grand slam|f1|grand prix|league of legends|worlds 20\d\d|esports|vs\.?)\b'),
        ('Crypto', r'\b(bitcoin|btc|ethereum|eth|solana|xrp|crypto|doge|token|airdrop|predict\.fun)\b'),
        ('Iran/Israel', r'(iran|israel|gaza|hamas|hezbollah|lebanon|netanyahu|khamenei|hormuz|knesset)'),
        ('US politics', r'\b(trump|senate|house|governor|midterm|democrats?|republicans?|mayor|white house|press secretary|congress|epstein|vance|harris|newsom|mamdani|supreme court|cabinet)\b'),
        ('World', r'\b(putin|russia|ukraine|china|xi|takaichi|kim jong|brazil|bolsonaro|greece|prime minister|president of|election|ceasefire|nato|venezuela)\b'),
        ('Tech & economy', r'\b(openai|anthropic|ai model|ipo|fed|rate|inflation|recession|stock|market cap|oil|diesel|tariff|nvidia|apple|meta|google)\b')]
def cat_of(title):
    t = title.lower()
    if '2028' in t and ('president' in t or 'nomination' in t): return '2028'
    for c, rx in CATS:
        if re.search(rx, t): return c
    return 'Other'

RAW = {}
def load_wallets(fname):
    path = os.path.join(HERE, fname)
    if not os.path.exists(path): return []
    seen, W = set(), []
    for w in json.load(open(path, encoding='utf-8')):
        a = w['address'].lower()
        if a in seen: continue
        item = {'address': a, 'name': w.get('name')}
        if w.get('min') is not None: item['min'] = float(w['min'])
        seen.add(a); W.append(item)
    return W


# ---------- chart data: YES price history + the tracked traders' trades in each shown market ----------
import concurrent.futures as cf
def _price_history(tok, side):
    if not tok: return []
    # CLOB /prices-history was retired (410) on 2026-12-10; the data API v2 replaces it
    for bs in (3600, 14400, 86400):
        d = get(f'https://data-api.polymarket.com/v2/prices-history?tokenId={tok}&interval=max&bucketSeconds={bs}', quiet=True)
        h = (d or {}).get('data') if isinstance(d, dict) else None
        if h:
            dbg('prices sample', {'history': h[:3]})
            pts = [(int(x['timestamp']), float(x['price'])) for x in h if x.get('timestamp') is not None and x.get('price') is not None]
            if side == 'No': pts = [(t, 1 - p) for t, p in pts]
            step = max(1, len(pts) // 300); out = pts[::step]
            if out and out[-1] != pts[-1]: out.append(pts[-1])
            return [[t, round(p, 4)] for t, p in out]
    return []

def _trades(addr, conds):
    rows = []
    for i in range(0, len(conds), 20):
        batch = conds[i:i+20]; cur = None
        for _ in range(10):
            q = {'user': addr, 'condition': ','.join(batch), 'taker_only': 'false', 'limit': 1000}
            if cur: q['cursor'] = cur
            d = get(V2 + 'trades?' + urllib.parse.urlencode(q), quiet=True)
            if d is None: break
            r, cur = rows_of(d)
            if r: dbg('trades sample', r[:2])
            rows += r
            if not cur or not r: break
    want = set(conds)
    return [x for x in rows if F(x, 'condition_id', 'conditionId') in want]

def charts(D, W, T):
    print('\n== charts: price history + trades ==')
    name2addr = {t['n']: t['a'] for t in T}
    held = {}
    for m in D:
        for t in m['tr']:
            a = name2addr.get(t['n'])
            if a: held.setdefault(a, set()).add(m['cid'])
    with cf.ThreadPoolExecutor(8) as ex:
        ph = dict(zip([m['url'] for m in D], ex.map(lambda m: _price_history(*(m['tok'] or (None, None))), D)))
        tr = dict(zip(list(held), ex.map(lambda a: _trades(a, sorted(held[a])), list(held))))
    addr2name = {a: n for n, a in name2addr.items()}
    by_cid = {}
    for a, rows in tr.items():
        for x in rows:
            try:
                o = F(x, 'outcome'); ix = F(x, 'outcome_index', 'outcomeIndex')
                o = o if o in ('Yes', 'No') else ('Yes' if str(ix) == '0' else 'No')
                px, sz = float(F(x, 'price', default=0)), float(F(x, 'size', default=0))
                ts = int(float(F(x, 'timestamp', default=0)))
                if ts > 1e11: ts //= 1000
                by_cid.setdefault(F(x, 'condition_id', 'conditionId'), []).append(
                    [ts, addr2name.get(a, a[:8]), 'B' if str(F(x, 'side')).upper() == 'BUY' else 'S', o[0], round(px, 4), round(sz, 2)])
            except Exception:
                continue
    CH = {}
    for m in D:
        p = ph.get(m['url']) or []; t = sorted(by_cid.get(m['cid'], []))
        if p or t: CH[m['url']] = {'p': p, 't': t}
    print(f'charts: {sum(1 for v in CH.values() if v["p"])} price histories, {sum(len(v["t"]) for v in CH.values())} trades')
    return CH


# ---- stablecoin cash on Polygon (pUSD = Polymarket's collateral since Apr 2026, plus any USDC.e / native USDC left in the wallet)
STABLES = ['0xC011a7E12a19f7B1f670d46F03B03f3342E82DFB',   # pUSD (CollateralToken proxy)
           '0x2791bca1f2de4661ed88a30c99a7a9449aa84174',   # USDC.e
           '0x3c499c542cef5e3811e1192ce70d8cc03d5c3359']   # USDC (native)
RPCS = ['https://polygon-bor-rpc.publicnode.com', 'https://polygon-rpc.com', 'https://1rpc.io/matic']
def stable_cash(addr):
    data = '0x70a08231' + addr.lower().replace('0x', '').rjust(64, '0')
    body = json.dumps([{'jsonrpc': '2.0', 'id': i, 'method': 'eth_call', 'params': [{'to': t, 'data': data}, 'latest']} for i, t in enumerate(STABLES)]).encode()
    for rpc in RPCS:
        try:
            req = urllib.request.Request(rpc, data=body, headers={'content-type': 'application/json', 'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=20) as r:
                res = json.loads(r.read().decode())
            if isinstance(res, list) and all('result' in x for x in res):
                return round(sum(int(x['result'], 16) for x in res if x['result'] not in (None, '0x')) / 1e6, 2)
        except Exception as e:
            print('  cash rpc failed', rpc, str(e)[:80])
    return None

def prefetch_positions(addrs):
    need = [a for a in addrs if a not in RAW]
    if not need: return
    print(f'  fetching positions for {len(need)} wallets')
    with cf.ThreadPoolExecutor(8) as ex:
        got = list(ex.map(positions, need))
    for a, P in zip(need, got):
        RAW[a] = P or []

def build_group(W, min_value, label, min_traders=None):
    MT = MIN_TRADERS if min_traders is None else min_traders
    print(f'\n== {label}: {len(W)} traders ==')
    prefetch_positions([w['address'] for w in W])
    ensure_profiles([w['address'] for w in W])
    markets, traders = {}, []
    with cf.ThreadPoolExecutor(8) as ex:
        pnl_by = dict(zip([w['address'] for w in W], ex.map(lambda w: pnl_series(w['address']), W)))
    with cf.ThreadPoolExecutor(8) as ex:
        cash_by = dict(zip([w['address'] for w in W], ex.map(lambda w: stable_cash(w['address']), W)))
    for w in W:
        a = w['address']
        P = RAW[a] if a in RAW else positions(a)
        RAW[a] = P
        pos_name = next((F(p,'name') for p in P if F(p,'name')), None)
        pos_pseudo = next((F(p,'pseudonym') for p in P if F(p,'pseudonym')), None)
        # wallets.json name, then a real name/pseudonym on the position, then the cached public profile.
        n = display_name(a, w.get('name'), pos_pseudo, pos_name); print('-', n)
        # markets where this trader holds BOTH sides (hedged): leave the trader out of that market
        sides = {}
        for p in P:
            if F(p,'redeemable') in (True, 'True', 'true') or float(F(p,'current_size','size',default=0) or 0) <= 0: continue
            o = F(p,'outcome'); ix = F(p,'outcomeIndex','outcome_index')
            sides.setdefault(F(p,'conditionId','condition_id','asset','token_id'), set()).add(o if o in ('Yes','No') else str(ix))
        both = {c for c, v in sides.items() if len(v) > 1}
        if both: print(f'  skipping {len(both)} market(s) where {n} holds both sides')
        for p in P:
            if F(p,'conditionId','condition_id','asset','token_id') in both: continue
            price = float(F(p,'curPrice','cur_price','current_price','price',default=0) or 0); val = float(F(p,'currentValue','current_value','value',default=0) or 0)
            is_mention = cat_of(F(p,'title','market_title','question',default='')) == 'Mention'
            # Redeemable positions are already settled. A price of $1 is still a live hold until then,
            # so a market trading at 99¢ or $1 stays on the Markets list.
            if F(p,'redeemable') in (True, 'True', 'true') or (val < w.get('min', min_value) and not is_mention) or val <= 0 or price <= 0 or price > 1: continue
            out = F(p,'outcome'); idx = F(p,'outcomeIndex','outcome_index')
            side = out if out in ('Yes', 'No') else ('Yes' if str(idx) == '0' else 'No')
            yes = price if side == 'Yes' else 1 - price
            cid = F(p,'conditionId','condition_id','asset','token_id')
            m = markets.setdefault(cid, {'t': F(p,'title','market_title','question',default=''), 'slug': F(p,'slug','market_slug'), 'ev': F(p,'eventSlug','event_slug'),
                 'yes': yes, 'tok': (F(p,'token_id','asset','tokenId'), side), 'end': str(F(p,'endDate','end_date',default='') or '')[:10], 'img': F(p,'icon','image',default='') or '', 'tr': {}, 'out2': (out, F(p,'oppositeOutcome','opposite_outcome'))})
            prev = m['tr'].get(n)
            if prev and prev['val'] >= val: continue   # a trader holding both sides: keep the bigger one
            m['tr'][n] = {'n': n, 'side': side, 'sh': round(float(F(p,'current_size','size','shares',default=0)), 4), 'avg': round(float(F(p,'avgPrice','avg_price','average_price',default=0) or 0), 4), 'val': round(val, 4), 'ex': None, 'fe': int(float(F(p,'first_entry_at','firstEntryAt',default=0) or 0)),
                          'bt': round(float(_num(F(p,'total_size','totalSize')) or 0), 2) or None}
        # portfolio value = all open positions (any market) + stablecoin cash, used for "Size %" on the site
        pos_v = round(sum(float(F(q,'currentValue','current_value','value',default=0) or 0) for q in P
                       if F(q,'redeemable') not in (True, 'True', 'true') and float(F(q,'currentValue','current_value','value',default=0) or 0) > 0), 2)
        cash = cash_by.get(a)
        pv = round(pos_v + (cash or 0), 2)   # portfolio = all open positions + stablecoin cash
        s = pnl_by.get(a) or []
        if s:
            pts = [v for _, v in s]; step = max(1, len(pts) // 90); spark = pts[::step][-90:]
            if spark[-1] != pts[-1]: spark.append(pts[-1])
            month = next((v for t, v in s if t >= s[-1][0] - 30 * 86400), pts[0])
            traders.append({'n': n, 'a': a, 'pv': pv, 'pos': pos_v, 'cash': cash, 'pnl': pts[-1], 'mpnl': pts[-1] - month, 'days': int((s[-1][0] - s[0][0]) / 86400), 's': [round(v, 2) for v in spark]})
        else:
            traders.append({'n': n, 'a': a, 'pv': pv, 'pos': pos_v, 'cash': cash, 'pnl': None, 'mpnl': None, 'days': 0, 's': []})
    D = []
    multi = sum(len(m['tr']) >= MT for m in markets.values())
    solo_ok = SOLO_MIN > 0
    for cid, m in markets.items():
        tr = list(m['tr'].values())
        if len(tr) < MT and cat_of(m['t']) != 'Mention' and not (solo_ok and sum(t['val'] for t in tr) >= SOLO_MIN): continue   # mention markets: always a card, even with 1 trader   # every market needs 2+ traders (mention markets: no $ minimum)
        cy = sum(t['side'] == 'Yes' for t in tr); top = 'Yes' if cy >= len(tr) - cy else 'No'
        url = 'https://polymarket.com/event/' + (f"{m['ev']}/{m['slug']}" if m['ev'] and m['ev'] != m['slug'] else (m['slug'] or ''))
        title = m['t']
        o1, o2 = m['out2']
        if o1 not in ('Yes', 'No') and o1 and o2: title = f"{title} ({o1} = YES, {o2} = NO)"
        D.append({'cid': cid, 'tok': m['tok'], 't': title, 'url': url, 'cat': cat_of(m['t']), 'bid': round(m['yes'], 4), 'ask': round(m['yes'], 4), 'top': top,
                  'cnt': max(cy, len(tr) - cy), 'n': len(tr), 'tot': round(sum(t['val'] for t in tr), 2), 'tr': tr,
                  'q': urllib.parse.quote_plus(re.sub(r'^Will ', '', m['t']).rstrip('?')), 'end': m['end'], 'img': m['img']})
    traders.sort(key=lambda t: -(t['pnl'] or -1e18))
    print(f'{label}: {len(markets)} markets held, {multi} by {MT}+ traders, {len(D)} shown')
    return D, traders, bool(markets) or any(t['pnl'] is not None for t in traders)

# ---------- live trades: recent v2 activity for every tracked wallet ----------
LIVE_HOURS = float(os.environ.get('LIVE_HOURS', 36))
LIVE_PAGES = int(os.environ.get('LIVE_PAGES', 3))
LIVE_ROWS = int(os.environ.get('LIVE_ROWS', 120))
FILL_GAP = 120          # fills of one order, grouped when they land within two minutes
MIN_TRADE_USD = 1.0

def norm_ts(x):
    t = F(x, 'timestamp', 'ts', 'time')
    if t is None: return 0
    try:
        t = float(t)
    except (TypeError, ValueError):
        return 0
    if t > 1e11: t /= 1000
    return int(t)

def market_url(slug, event_slug):
    slug, ev = slug or '', event_slug or ''
    path = f'{ev}/{slug}' if ev and slug and ev != slug else (slug or ev)
    return 'https://polymarket.com/event/' + path if path else 'https://polymarket.com/'

def js_json(obj):
    return json.dumps(obj, separators=(',', ':')).replace('<', '\\u003c')

def _activity_pages(addr, hours=None, pages=None):
    """Recent TRADE rows from data-api v2 activity, falling back to v2 trades. v1 is retired (HTTP 410)."""
    hours = LIVE_HOURS if hours is None else hours
    pages = LIVE_PAGES if pages is None else pages
    cutoff = time.time() - hours * 3600
    rows, cur = [], None
    for _ in range(max(1, pages)):
        q = {'user': addr, 'limit': 100, 'type': 'TRADE'}
        if cur: q['cursor'] = cur
        d = get(V2 + 'activity?' + urllib.parse.urlencode(q), quiet=True)
        if d is None: break
        r, cur = rows_of(d)
        rows += r or []
        if not r or not cur: break
        if min(norm_ts(x) or cutoff for x in r) < cutoff: break
    trades = [x for x in rows if str(F(x, 'type', default='TRADE')).upper() == 'TRADE' and str(F(x, 'side', default='')).upper() in ('BUY', 'SELL') and norm_ts(x) >= cutoff]
    if trades or rows: return trades
    rows, cur = [], None
    for _ in range(max(1, pages)):
        q = {'user': addr, 'limit': 100, 'taker_only': 'false'}
        if cur: q['cursor'] = cur
        d = get(V2 + 'trades?' + urllib.parse.urlencode(q), quiet=True)
        if d is None: break
        r, cur = rows_of(d)
        rows += r or []
        if not r or not cur: break
        if min(norm_ts(x) or cutoff for x in r) < cutoff: break
    return [x for x in rows if str(F(x, 'side', default='')).upper() in ('BUY', 'SELL') and norm_ts(x) >= cutoff]

def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None

def pos_index():
    """Shares and dollar value currently held: addr -> condition -> outcome.
    Value prefers current_value from data-api v2, otherwise current price × size."""
    idx, vals = {}, {}
    for addr, P in RAW.items():
        for p in P or []:
            if F(p, 'redeemable') in (True, 'True', 'true', 1): continue
            sh = _num(F(p, 'current_size', 'size', default=0))
            if sh is None or sh <= 0.01: continue
            cid = F(p, 'condition_id', 'conditionId')
            if not cid: continue
            out = F(p, 'outcome') or ('Yes' if str(F(p, 'outcome_index', 'outcomeIndex')) == '0' else 'No')
            val = _num(F(p, 'current_value', 'currentValue'))
            if val is None:
                px = _num(F(p, 'current_price', 'cur_price', 'curPrice')) or 0.0
                val = sh * px
            slot = idx.setdefault(addr, {}).setdefault(cid, {})
            slot[out] = slot.get(out, 0.0) + sh
            vslot = vals.setdefault(addr, {}).setdefault(cid, {})
            vslot[out] = vslot.get(out, 0.0) + val
    return idx, vals

_BT = None
def bought_index():
    """Total shares ever bought per open position: addr -> condition -> outcome -> total_size (data-api v2)."""
    global _BT
    if _BT is not None: return _BT
    _BT, more, same, ex = {}, 0, 0, []
    for addr, P in RAW.items():
        for p in P or []:
            cid = F(p, 'condition_id', 'conditionId')
            tot = _num(F(p, 'total_size', 'totalSize', 'total_bought', 'totalBought'))
            cur = _num(F(p, 'current_size', 'size')) or 0
            if not cid or not tot or cur <= 0.01: continue
            out = F(p, 'outcome') or ('Yes' if str(F(p, 'outcome_index', 'outcomeIndex')) == '0' else 'No')
            s = _BT.setdefault(str(addr).lower(), {}).setdefault(cid, {})
            s[out] = s.get(out, 0.0) + tot
            if tot > cur + 0.01:
                more += 1
                if len(ex) < 3: ex.append((F(p, 'title', default='')[:40], round(cur, 2), round(tot, 2)))
            else: same += 1
    print(f'  bought index: {more} open positions partly sold, {same} untouched; examples {ex}')
    return _BT

def bought_of(addr, cid, out):
    return round(float(((bought_index().get(str(addr).lower()) or {}).get(cid) or {}).get(out) or 0), 2) or None

def _holders(state):
    """state: addr -> outcome -> shares. One wallet on both outcomes is a hedge and is left out."""
    h = {}
    for addr, sides in state.items():
        live = {o: sh for o, sh in sides.items() if sh > 0.01}
        if len(live) != 1: continue
        o = next(iter(live))
        h.setdefault(o, set()).add(addr)
    return h

def _summary(holders):
    if not holders: return {'n': 0, 'cnt': 0, 'top': None, 'frac': 0.0}
    counts = {o: len(s) for o, s in holders.items()}
    top = max(counts, key=lambda o: (counts[o], o))
    n = sum(counts.values())
    return {'n': n, 'cnt': counts[top], 'top': top, 'frac': counts[top] / n if n else 0.0}

def _arrow(before, now):
    if now['n'] == 0: return '↓' if before['n'] else ''
    if before['n'] == 0: return '↑'
    if before['top'] != now['top']:
        return '↑' if now['frac'] >= before['frac'] else '↓'
    if abs(now['frac'] - before['frac']) < 1e-9 and now['cnt'] == before['cnt']: return ''
    if now['frac'] > before['frac'] + 1e-9 or (abs(now['frac'] - before['frac']) < 1e-9 and now['cnt'] > before['cnt']): return '↑'
    if now['frac'] < before['frac'] - 1e-9 or now['cnt'] < before['cnt']: return '↓'
    return ''

def _chip(side, outcome, summary, addr, holders):
    if summary['n'] == 0: return 'Exited', ''
    only = next(iter(next(iter(holders.values())))) if summary['n'] == 1 else None
    if summary['n'] == 1 and side == 'BUY' and only == addr: return 'First smart wallet', ''
    supports = (side == 'BUY' and outcome == summary['top']) or (side == 'SELL' and outcome != summary['top'])
    return ('With' if supports else 'Against'), f"{summary['cnt']}/{summary['n']}"

def _held_peak(held, events):
    """Peak shares of this outcome across the fetched window, so a partial sell shrinks the bar and a full exit empties it."""
    sh = held
    for t in reversed(events):
        sh += -t['shares'] if t['side'] == 'BUY' else t['shares']
        if sh < 0: sh = 0.0
    peak, cur = max(held, sh), sh
    for t in events:
        cur += t['shares'] if t['side'] == 'BUY' else -t['shares']
        if cur < 0: cur = 0.0
        if cur > peak: peak = cur
    return max(peak, held)

def live_feed(addrs, names):
    print(f'\n== live trades: {len(addrs)} wallets, last {LIVE_HOURS:g}h ==')
    with cf.ThreadPoolExecutor(8) as ex:
        fetched = list(ex.map(_activity_pages, addrs))
    raw_n = sum(len(x) for x in fetched)
    trades = []
    for addr, rows in zip(addrs, fetched):
        for x in rows:
            ts = norm_ts(x)
            side = str(F(x, 'side', default='')).upper()
            if side not in ('BUY', 'SELL') or not ts: continue
            try:
                shares = float(F(x, 'size', default=0) or 0)
                price = float(F(x, 'price', default=0) or 0)
            except (TypeError, ValueError):
                continue
            if shares <= 0: continue
            usd = F(x, 'usdc_size', 'usdcSize')
            try:
                usd = float(usd) if usd is not None else shares * price
            except (TypeError, ValueError):
                usd = shares * price
            if usd < MIN_TRADE_USD: continue
            cid = F(x, 'condition_id', 'conditionId') or ''
            if not cid: continue
            outcome = F(x, 'outcome') or ('Yes' if str(F(x, 'outcome_index', 'outcomeIndex')) == '0' else 'No')
            trades.append({'a': addr, 'n': names.get(addr) or display_name(addr, F(x, 'pseudonym'), F(x, 'name')),
                'avatar': F(x, 'profile_image', 'profileImage') or '', 'cid': cid, 't': F(x, 'title', 'market_title', 'question') or 'Market',
                'slug': F(x, 'slug', 'market_slug') or '', 'ev': F(x, 'event_slug', 'eventSlug') or '', 'img': F(x, 'icon', 'image') or '',
                'side': side, 'out': outcome, 'shares': shares, 'price': price, 'usd': usd, 'ts': ts})
    print(f'  activity rows: {raw_n}, priced trades >= ${MIN_TRADE_USD:g}: {len(trades)}')
    idx, vals = pos_index()
    by_cid = {}
    for t in trades: by_cid.setdefault(t['cid'], []).append(t)
    cons, arrows = {}, {}
    for cid, evs in by_cid.items():
        state = {}
        for addr, markets in idx.items():
            sides = {o: sh for o, sh in (markets.get(cid) or {}).items() if sh > 0.01}
            if sides: state[addr] = dict(sides)
        now_h = _holders(state)
        now = _summary(now_h)
        for t in sorted(evs, key=lambda z: z['ts'], reverse=True):
            sides = state.setdefault(t['a'], {})
            cur = sides.get(t['out'], 0.0)
            cur += -t['shares'] if t['side'] == 'BUY' else t['shares']
            if cur <= 0.01: sides.pop(t['out'], None)
            else: sides[t['out']] = cur
            if not sides: state.pop(t['a'], None)
        before = _summary(_holders(state))
        cons[cid] = (now, now_h)
        arrows[cid] = _arrow(before, now)
    # group a burst of fills from the same wallet, market, side and outcome
    groups = []
    for t in sorted(trades, key=lambda z: (z['a'], z['cid'], z['side'], z['out'], z['ts'])):
        g = groups[-1] if groups else None
        if g and g['a'] == t['a'] and g['cid'] == t['cid'] and g['side'] == t['side'] and g['out'] == t['out'] and t['ts'] - g['ts'] <= FILL_GAP:
            g['fills'].append(t); g['ts'] = t['ts']
        else:
            groups.append({'a': t['a'], 'cid': t['cid'], 'side': t['side'], 'out': t['out'], 'ts': t['ts'], 'fills': [t]})
    ev_key = {}
    for t in trades: ev_key.setdefault((t['a'], t['cid'], t['out']), []).append(t)
    for k in ev_key: ev_key[k].sort(key=lambda z: z['ts'])
    rows = []
    for g in groups:
        fills = sorted(g['fills'], key=lambda z: z['ts'])
        head = max(fills, key=lambda z: z['ts'])
        usd, shares = sum(f['usd'] for f in fills), sum(f['shares'] for f in fills)
        price = usd / shares if shares else head['price']
        held = float((idx.get(g['a'], {}).get(g['cid'], {}) or {}).get(g['out'], 0.0) or 0.0)
        hval = float((vals.get(g['a'], {}).get(g['cid'], {}) or {}).get(g['out'], 0.0) or 0.0)
        if held <= 0.01: held, hval = 0.0, 0.0
        peak = _held_peak(held, ev_key.get((g['a'], g['cid'], g['out']), []))
        now, holders = cons.get(g['cid'], (_summary({}), {}))
        chip, split = _chip(g['side'], g['out'], now, g['a'], holders)
        title, slug, ev, img = head['t'], head['slug'], head['ev'], head['img']
        if title == 'Market' or not img:
            for p in RAW.get(g['a']) or []:
                if F(p, 'condition_id', 'conditionId') != g['cid']: continue
                title = title if title != 'Market' else (F(p, 'title', 'market_title', 'question') or title)
                slug = slug or F(p, 'slug', 'market_slug') or ''
                ev = ev or F(p, 'event_slug', 'eventSlug') or ''
                img = img or F(p, 'icon', 'image') or ''
                break
        rows.append({'a': g['a'], 'n': head['n'], 'avatar': head['avatar'] or '', 't': title, 'url': market_url(slug, ev), 'img': img or '', 'cid': g['cid'],
            'side': g['side'], 'out': g['out'], 'price': round(price, 4), 'usd': round(usd, 2), 'shares': round(shares, 2),
            'ts': head['ts'], 'held': round(held, 2), 'hval': round(hval, 2), 'peak': round(max(peak, held), 2), 'chip': chip, 'split': split,
            'arrow': arrows.get(g['cid'], ''),
            'fills': [{'ts': f['ts'], 'usd': round(f['usd'], 2), 'shares': round(f['shares'], 2), 'price': round(f['price'], 4)} for f in fills] if len(fills) > 1 else []})
    rows.sort(key=lambda r: -r['ts'])
    # Parlay legs sometimes come back without a slug or image. Keep rows that link to a real market.
    rows = [r for r in rows if r['t'] and r['t'] != 'Market' and r['url'].startswith('https://polymarket.com/event/')]
    rows = rows[:max(1, LIVE_ROWS)]
    for i, r in enumerate(rows): r['id'] = i
    print(f'live trades: {len(rows)} rows from {len(addrs)} wallets')
    if rows:
        s = rows[0]
        print(f'  newest: {s["n"]} {s["side"]} {s["out"]} ${s["usd"]} · {s["chip"]} {s["split"]} {s["arrow"]} · {s["t"][:70]}')
    return rows

INFLOW_HOURS = 24
INFLOW_PAGES = int(os.environ.get('INFLOW_PAGES', 8))
INFLOW_MIN = float(os.environ.get('INFLOW_MIN', 2000))

def _redeemable(p):
    return F(p, 'redeemable') in (True, 'True', 'true', 1)

def _resolved(cid):
    """Every share we still see has been marked redeemable. A 99¢ market that is not redeemable is still open."""
    saw = False
    for P in RAW.values():
        for p in P or []:
            if F(p, 'condition_id', 'conditionId') != cid: continue
            sh = _num(F(p, 'current_size', 'size')) or 0
            if sh <= 0.01: continue
            saw = True
            if not _redeemable(p): return False
    return saw

def _yes_price(cid):
    """Current YES price from open positions, else 1 minus the NO price."""
    no_px = None
    for P in RAW.values():
        for p in P or []:
            if F(p, 'condition_id', 'conditionId') != cid: continue
            px = _num(F(p, 'current_price', 'cur_price', 'curPrice'))
            if px is None: continue
            if str(F(p, 'outcome') or '').lower() == 'yes': return px
            if str(F(p, 'outcome') or '').lower() == 'no': no_px = px
    return None if no_px is None else 1 - no_px

def _flow_meta(b, x, addr, names, ts):
    b['names'][addr] = names.get(addr) or display_name(addr, F(x, 'pseudonym'), F(x, 'name'))
    av = F(x, 'profile_image', 'profileImage') or ''
    if av: b['avatar'][addr] = av
    if ts >= b['ts']:
        b['ts'] = ts
        title = F(x, 'title', 'market_title', 'question') or ''
        if title: b['t'] = title
        img = F(x, 'icon', 'image') or ''
        if img: b['img'] = img
        url = market_url(F(x, 'slug', 'market_slug') or '', F(x, 'event_slug', 'eventSlug') or '')
        if url.startswith('https://polymarket.com/event/'): b['url'] = url

def _avg(usd, sh):
    return None if not sh else round(usd / sh, 4)

def _flow_markets(books, held, is_out):
    mk = []
    for cid, b in books.items():
        net = max(b['yes'], 0) + max(b['no'], 0)
        if net < INFLOW_MIN or not b['t'] or not str(b['url']).startswith('https://polymarket.com/event/'): continue
        if _resolved(cid): continue
        tr = []
        for (addr, out), slot in b['tr'].items():
            val = slot['usd']
            if val <= 0: continue
            if is_out:
                sh, avg = slot['sh'], _avg(slot['usd'], slot['sh'])
            else:
                sh = slot['buy_sh'] - slot['sell_sh']
                avg = _avg(slot['buy_usd'], slot['buy_sh'])
            row = {'n': b['names'].get(addr, addr[:6]), 'avatar': b['avatar'].get(addr, ''), 'out': out,
                   'usd': round(val), 'sh': round(sh, 2) if sh and sh > 0 else 0, 'avg': avg,
                   'hd': round(float(((held.get(addr) or {}).get(cid) or {}).get(out) or 0), 2), 'bt': bought_of(addr, cid, out)}
            if is_out:
                left = float(((held.get(addr) or {}).get(cid) or {}).get(out) or 0)
                row['exited'] = left <= 0.01
            tr.append(row)
        tr.sort(key=lambda r: -r['usd'])
        px = _yes_price(cid)
        if is_out:
            ysh, yavg = b.get('yes_sh') or 0, _avg(max(b['yes'], 0), b.get('yes_sh') or 0)
            nsh, navg = b.get('no_sh') or 0, _avg(max(b['no'], 0), b.get('no_sh') or 0)
        else:
            ysh = (b.get('yes_buy_sh') or 0) - (b.get('yes_sell_sh') or 0)
            nsh = (b.get('no_buy_sh') or 0) - (b.get('no_sell_sh') or 0)
            yavg, navg = _avg(b.get('yes_buy_usd') or 0, b.get('yes_buy_sh') or 0), _avg(b.get('no_buy_usd') or 0, b.get('no_buy_sh') or 0)
        mk.append({'cid': cid, 't': b['t'], 'url': b['url'], 'img': b['img'] or '', 'yes': round(b['yes']), 'no': round(b['no']),
                   'ysh': round(ysh, 2) if ysh and ysh > 0 else 0, 'yavg': yavg,
                   'nsh': round(nsh, 2) if nsh and nsh > 0 else 0, 'navg': navg,
                   'px': None if px is None else round(px, 4), 'tr': tr})
    mk.sort(key=lambda m: -(max(m['yes'], 0) + max(m['no'], 0)))
    return mk

def money_flow(addrs, names):
    """Last 24h. Inflow yes/no are buys minus sells. Outflow yes/no are dollars sold, skipping 95c+ sells and redemptions."""
    print(f'\n== money flow: {len(addrs)} wallets, last {INFLOW_HOURS}h ==')
    cutoff = time.time() - INFLOW_HOURS * 3600
    with cf.ThreadPoolExecutor(8) as ex:
        fetched = list(ex.map(lambda a: _activity_pages(a, INFLOW_HOURS, INFLOW_PAGES), addrs))
    held, _vals = pos_index()
    inn, out = {}, {}
    def book(store, cid):
        return store.setdefault(cid, {'yes': 0.0, 'no': 0.0, 'tr': {}, 'names': {}, 'avatar': {}, 't': '', 'url': '', 'img': '', 'ts': 0,
            'yes_buy_usd': 0.0, 'yes_buy_sh': 0.0, 'yes_sell_sh': 0.0, 'no_buy_usd': 0.0, 'no_buy_sh': 0.0, 'no_sell_sh': 0.0, 'yes_sh': 0.0, 'no_sh': 0.0})
    def slot_in(b, addr, outcome):
        return b['tr'].setdefault((addr, outcome), {'usd': 0.0, 'buy_usd': 0.0, 'buy_sh': 0.0, 'sell_sh': 0.0, 'sh': 0.0})
    for addr, rows in zip(addrs, fetched):
        for x in rows:
            ts = norm_ts(x)
            if ts < cutoff: continue
            kind = str(F(x, 'type', default='TRADE')).upper()
            if kind and kind != 'TRADE': continue
            side = str(F(x, 'side', default='')).upper()
            if side not in ('BUY', 'SELL'): continue
            ol = str(F(x, 'outcome') or '').strip().lower()
            if ol == 'yes': outcome = 'Yes'
            elif ol == 'no': outcome = 'No'
            else: continue
            sh = _num(F(x, 'size')) or 0
            px = _num(F(x, 'price')) or 0
            usd = _num(F(x, 'usdc_size', 'usdcSize'))
            if usd is None: usd = sh * px
            if usd <= 0: continue
            if sh <= 0 and px > 0: sh = usd / px
            cid = F(x, 'condition_id', 'conditionId') or ''
            if not cid: continue
            key = 'yes' if outcome == 'Yes' else 'no'
            bi = book(inn, cid)
            sl = slot_in(bi, addr, outcome)
            if side == 'BUY':
                bi[key] += usd
                sl['usd'] += usd
                sl['buy_usd'] += usd
                sl['buy_sh'] += sh
                bi[key + '_buy_usd'] += usd
                bi[key + '_buy_sh'] += sh
            else:
                bi[key] -= usd
                sl['usd'] -= usd
                sl['sell_sh'] += sh
                bi[key + '_sell_sh'] += sh
            _flow_meta(bi, x, addr, names, ts)
            if side == 'SELL' and px < 0.95:
                bo = book(out, cid)
                so = slot_in(bo, addr, outcome)
                bo[key] += usd
                so['usd'] += usd
                so['sh'] += sh
                bo[key + '_sh'] += sh
                _flow_meta(bo, x, addr, names, ts)
    built = int(time.time())
    inflow = {'built': built, 'mk': _flow_markets(inn, held, False)}
    outflow = {'built': built, 'mk': _flow_markets(out, held, True)}
    print(f'top inflows: {len(inflow["mk"])} markets >= ${INFLOW_MIN:.0f}')
    print(f'top outflows: {len(outflow["mk"])} markets >= ${INFLOW_MIN:.0f}')
    return inflow, outflow

def weekly(addrs, names):
    """Markets where 3+ tracked traders first entered within 7 days and still hold.
    first_entry_at is the data-api's first trade time for that outcome, so this does not page full history."""
    print(f'\n== weekly entries: {len(addrs)} wallets, last 7d ==')
    cutoff = time.time() - 7 * 86400
    want = {a.lower() for a in addrs}
    books = {}
    for addr, P in RAW.items():
        if str(addr).lower() not in want: continue
        for p in P or []:
            if _redeemable(p): continue
            sh = _num(F(p, 'current_size', 'size')) or 0
            if sh <= 0.01: continue
            fe = _num(F(p, 'first_entry_at', 'firstEntryAt')) or 0
            if fe > 1e11: fe /= 1000
            if fe < cutoff: continue
            ol = str(F(p, 'outcome') or '').strip().lower()
            if ol == 'yes': side = 'Yes'
            elif ol == 'no': side = 'No'
            else: continue
            cid = F(p, 'condition_id', 'conditionId') or ''
            if not cid: continue
            val = _num(F(p, 'current_value', 'currentValue'))
            if val is None:
                px = _num(F(p, 'current_price', 'cur_price', 'curPrice')) or 0
                val = sh * px
            avg = _num(F(p, 'avg_price', 'avgPrice')) or 0
            b = books.setdefault(cid, {'t': '', 'url': '', 'img': '', 'tr': {}})
            name = names.get(str(addr).lower()) or display_name(str(addr).lower(), F(p, 'pseudonym'), F(p, 'name'))
            slot = b['tr'].get((str(addr).lower(), side))
            if slot:
                slot['sh'] += sh
                slot['val'] += val
                slot['fe'] = min(slot['fe'], int(fe))
            else:
                b['tr'][(str(addr).lower(), side)] = {'n': name, 'side': side, 'sh': sh, 'avg': avg, 'val': val, 'fe': int(fe), 'bt': bought_of(addr, cid, side)}
            if not b['t']:
                b['t'] = F(p, 'title', 'market_title', 'question') or ''
                b['img'] = F(p, 'icon', 'image') or ''
                b['url'] = market_url(F(p, 'slug', 'market_slug') or '', F(p, 'event_slug', 'eventSlug') or '')
    mk = []
    for cid, b in books.items():
        if _resolved(cid) or not b['t'] or not str(b['url']).startswith('https://polymarket.com/event/'): continue
        rows = list(b['tr'].values())
        if len({r['n'] for r in rows}) < 3: continue
        ask = _yes_price(cid)
        tr = [{'n': r['n'], 'side': r['side'], 'sh': round(r['sh'], 2), 'avg': round(r['avg'], 4), 'val': round(r['val'], 2), 'fe': r['fe'], 'bt': r.get('bt')} for r in rows]
        tr.sort(key=lambda r: -r['val'])
        mk.append({'cid': cid, 't': b['t'], 'url': b['url'], 'img': b['img'] or '', 'ask': None if ask is None else round(ask, 4), 'tr': tr})
    def rank(m):
        return (-len({r['n'] for r in m['tr']}), -sum(r['val'] for r in m['tr']))
    mk.sort(key=rank)
    print(f'weekly: {len(mk)} markets with 3+ new traders')
    return {'built': int(time.time()), 'mk': mk}

# ---- Kalshi post-count markets (Trump Truth Social weekly/daily, Elon weekly when listed).
# Kalshi's API has no CORS, so prices are fetched here and embedded; the page adds live counts.
KPOST_SERIES = [('KXTRUTHSOCIAL', 'trump'), ('KXTRUTHSOCIALD', 'trump'), ('KXELONTWEETS', 'elon')]
_MON = {m: i for i, m in enumerate(['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'], 1)}
def _et_ms(y, mo, d, end=False):
    from zoneinfo import ZoneInfo
    from datetime import datetime, timedelta
    t = datetime(y, mo, d, tzinfo=ZoneInfo('America/New_York'))
    if end: t = t + timedelta(days=1)
    return int(t.timestamp() * 1000)
def kalshi_posts():
    out = []
    for ser, who in KPOST_SERIES:
        j = get(f'https://api.elections.kalshi.com/trade-api/v2/events?series_ticker={ser}&status=open&with_nested_markets=true', quiet=True) or {}
        for ev in j.get('events') or []:
            ms = ev.get('markets') or []
            if not ms: continue
            rule = ms[0].get('rules_primary') or ''
            dts = re.findall(r'([A-Z][a-z]{2}) (\d{1,2}), (\d{4})', rule)
            if not dts: continue
            a = dts[0]; b = dts[1] if len(dts) > 1 else dts[0]
            try:
                start = _et_ms(int(a[2]), _MON[a[0]], int(a[1])); end = _et_ms(int(b[2]), _MON[b[0]], int(b[1]), True)
            except Exception:
                continue
            br = []
            for m in ms:
                f = lambda k: (float(m[k]) if m.get(k) not in (None, '') else None)
                st, lo, hi = m.get('strike_type'), m.get('floor_strike'), m.get('cap_strike')
                if st == 'less': lo, hi = 0, (hi - 1 if hi is not None else None)
                elif st in ('greater', 'greater_or_equal'): hi = None
                if st == 'greater' and lo is not None: lo = lo + 1
                br.append({'l': m.get('yes_sub_title') or '', 'lo': lo if lo is not None else 0, 'hi': hi,
                           'b': f('yes_bid_dollars'), 'a': f('yes_ask_dollars'), 'p': f('last_price_dollars'), 'v': f('volume_fp'), 't': m.get('ticker')})
            br.sort(key=lambda x: x['lo'])
            out.append({'who': who, 'venue': 'kalshi', 'id': ev.get('event_ticker'), 'title': ev.get('title') or '', 'start': start, 'end': end,
                        'url': 'https://kalshi.com/markets/' + ser.lower(), 'br': br})
    print(f'Kalshi post-count events: {len(out)}')
    return {'built': int(time.time()), 'ev': out}

# ---- X (Twitter) -> Polymarket index. Only accounts that linked X on their own Polymarket profile.
# Grows over time: starts from the copy published with the previous build, adds leaderboard traders
# (the leaderboard returns x_username) and tracked wallets (checked via /public-profile).
SITE_URL = 'https://smartmoney-2ym.pages.dev'
X_CATS = ['politics', 'geopolitics', 'culture', 'finance', 'tech', 'crypto', 'economics', 'sports', 'weather', 'mentions', 'esports']
def x_index(addrs):
    now = int(time.time())
    prev = get(SITE_URL + '/xindex.json?t=' + str(now), quiet=True) or {}
    idx = {}
    for h, rows in (prev.get('x') or {}).items():
        if isinstance(rows, list): idx[h] = [r for r in rows if isinstance(r, list) and len(r) >= 5]
    def add(handle, wallet, name, verified):
        handle = (handle or '').strip().lstrip('@'); wallet = (wallet or '').lower()
        if not handle or not re.match(r'^0x[0-9a-f]{40}$', wallet): return
        rows = idx.setdefault(handle.lower(), [])
        for r in rows:
            if r[0] == wallet:
                r[1], r[2], r[3], r[4] = name or r[1], bool(verified), handle, now // 86400; return
        rows.append([wallet, name or '', bool(verified), handle, now // 86400])
    combos = [('all', 'overall', 25), ('month', 'overall', 10), ('week', 'overall', 5), ('day', 'overall', 3)] + [('month', c, 4) for c in X_CATS] + [('all', c, 4) for c in X_CATS]
    def crawl(combo):
        period, cat, pages = combo; got = []; cur = ''
        for _ in range(pages):
            q = f'{V2}leaderboard?time_period={period}&limit=200' + ('' if cat == 'overall' else f'&category={cat}') + (f'&cursor={urllib.parse.quote(cur)}' if cur else '')
            j = get(q, quiet=True)
            if not j or not j.get('data'): break
            got += [(r.get('x_username'), r.get('user_id'), r.get('user_name'), r.get('verified')) for r in j['data'] if r.get('x_username')]
            cur = (j.get('pagination') or {}).get('next_cursor') or ''
            if not cur: break
        return got
    with cf.ThreadPoolExecutor(8) as ex:
        for got in ex.map(crawl, combos):
            for g in got: add(*g)
    def prof(a):
        j = get('https://gamma-api.polymarket.com/public-profile?address=' + a, quiet=True) or {}
        return (j.get('xUsername'), a, j.get('name'), j.get('verifiedBadge'))
    with cf.ThreadPoolExecutor(8) as ex:
        for g in ex.map(prof, addrs[:400]):
            add(*g)
    out = {'built': now, 'x': idx}
    json.dump(out, open(os.path.join(HERE, 'xindex.json'), 'w', encoding='utf-8'), separators=(',', ':'))
    print(f'X index: {len(idx)} linked X accounts')

def main():
    # One tracked list. Each wallet keeps its own position minimum (macro $500, fast $10).
    W = load_wallets('wallets.json')
    D, T, ok = build_group(W, MIN_VALUE, 'Markets')
    CH = charts(D, W, T) if ok and os.environ.get('NO_CHARTS') != '1' else {}
    names = {t['a']: t['n'] for t in T if t.get('a') and t.get('n')}
    addrs = [w['address'] for w in W]
    prefetch_positions(addrs)
    LIVE = live_feed(addrs, names)
    INFLOW, OUTFLOW = money_flow(addrs, names)
    WEEKLY = weekly(addrs, names)
    try:
        KPOSTS = kalshi_posts()
    except Exception as e:
        print('  kalshi post counts failed', e); KPOSTS = {'built': int(time.time()), 'ev': []}
    try:
        import scout; scout.main()
    except Exception as e:
        print('  scout failed', e)
    try:
        import mentions; mentions.main()
    except Exception as e:
        print('  mentions failed', e)
    try:
        import elontop; elontop.main()
    except Exception as e:
        print('  elontop failed', e)
    try:
        x_index(addrs)
    except Exception as e:
        print('  X index failed', e)
    try:
        import hltop; hltop.main()
    except Exception as e:
        print('  HL top traders failed', e)
    try:
        import trending; trending.main()
    except Exception as e:
        print('  trending failed', e)
    for m in D: m.pop('tok', None)
    json.dump(RAW, open(os.path.join(HERE, 'raw.json'), 'w', encoding='utf-8'))
    if not ok:
        sys.exit('No data came back from Polymarket (network blocked?). index.html was NOT changed.')
    if not LIVE:
        sys.exit('No recent trades came back from the Polymarket data API. index.html was NOT changed.')
    json.dump({'D': D, 'TR': T, 'CH': CH, 'LIVE': LIVE, 'INFLOW': INFLOW, 'OUTFLOW': OUTFLOW, 'WEEKLY': WEEKLY}, open(os.path.join(HERE, 'data.json'), 'w', encoding='utf-8'))
    html = open(os.path.join(HERE, 'template.html'), encoding='utf-8').read()
    json.dump(CH, open(os.path.join(HERE, 'charts.json'), 'w', encoding='utf-8'), separators=(',', ':'))
    # Squad: market cards from only these wallets (one holder is enough)
    try:
        SQ = [w for w in W if w['address'].lower() in SQUAD]
        DQ, _, okq = build_group(SQ, MIN_VALUE, 'Squad', min_traders=1)
        if okq: json.dump({'built': int(time.time()), 'n': len(SQ), 'm': DQ}, open(os.path.join(HERE, 'squad.json'), 'w', encoding='utf-8'), separators=(',', ':'))
    except Exception as e:
        print('  squad failed', e)   # price charts load on demand from charts.json
    html = html.replace('__CHARTS__', js_json({u: 1 for u in CH})).replace('__DATA__', js_json(D)).replace('__TRADERS__', js_json(T)).replace('__NTRADERS__', str(len(W)))
    html = html.replace('__LIVE__', js_json(LIVE)).replace('__NLIVE__', str(len(LIVE))).replace('__BUILT__', str(int(time.time())))
    html = html.replace('__INFLOW__', js_json(INFLOW)).replace('__OUTFLOW__', js_json(OUTFLOW)).replace('__WEEKLY__', js_json(WEEKLY)).replace('__AVATARS__', js_json(wallet_avatars(W))).replace('__KPOSTS__', js_json(KPOSTS))
    open(os.path.join(HERE, 'index.html'), 'w', encoding='utf-8').write(html)
    print(f'\nDone: {len(W)} traders, {len(D)} markets shown -> index.html')

if __name__ == '__main__':
    main()
