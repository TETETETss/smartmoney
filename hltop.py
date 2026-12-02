"""Hyperliquid prediction-market (HIP-4 outcomes) top traders, by category.

Hyperliquid has no outcome leaderboard and no holder list, so the list is built up over time:
  1. Discover: subscribe to the trades feed of every live outcome for a short window. Each
     subscription sends the latest trades first, so every run sees the recent traders of every market.
  2. Refresh: for a few wallets per run, read their outcome fills since the last refresh.
     Fills carry closedPnl for sells, merges and settlements, so realized PnL needs no guessing.
     Open positions come from their outcome balances at the current mid.
  3. Publish hltop.json (small, loaded by the HL Top Traders menu) and hlstate.json (the running state,
     restored next run from the Actions cache, or from the live site if the cache is empty).
Everything is best-effort: any failure leaves the rest of the build alone.
"""
import json, os, time, asyncio, urllib.request, urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
API = 'https://api.hyperliquid.xyz/info'
WS = 'wss://api.hyperliquid.xyz/ws'
SITE_URL = 'https://smartmoney-2ym.pages.dev'
STATE_FILE = os.path.join(HERE, 'hlstate.json')
OUT_FILE = os.path.join(HERE, 'hltop.json')

LISTEN_SECONDS = 25          # live trades window after the snapshots arrive
REFRESH_BUDGET_S = 75        # time spent refreshing wallets per run
REFRESH_EVERY_S = 6 * 3600   # re-read a wallet at most this often
BACKFILL_DAYS = 30           # first read of a wallet goes back this far
KEEP_DAYS = 120              # forget outcome stats older than this
MAX_PAGES = 3                # fill pages per wallet per refresh (2000 fills each)
WEIGHT_PER_MIN = 900         # stay under Hyperliquid's 1200/min info limit
TOP_N = 50
CATS = ['Crypto', 'Tradfi', 'Sports', 'Economics', 'Other']

_bucket = {'t': time.time(), 'w': 0.0}


def _spend(weight):
    """Simple rate limiter: at most WEIGHT_PER_MIN weight per rolling minute."""
    now = time.time()
    if now - _bucket['t'] >= 60:
        _bucket['t'], _bucket['w'] = now, 0.0
    if _bucket['w'] + weight > WEIGHT_PER_MIN:
        time.sleep(max(0.0, 60 - (now - _bucket['t'])) + 0.5)
        _bucket['t'], _bucket['w'] = time.time(), 0.0
    _bucket['w'] += weight


def post(body, weight=20, tries=3):
    for i in range(tries):
        _spend(weight)
        try:
            req = urllib.request.Request(API, data=json.dumps(body).encode(), headers={'Content-Type': 'application/json', 'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(5 * (i + 1)); continue
            if e.code < 500:
                return None
        except Exception:
            pass
        time.sleep(1.5 * (i + 1))
    return None


def _get(url):
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0', 'Accept': 'application/json'})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None


def load_state():
    for src in ('cache', 'site'):
        try:
            if src == 'cache':
                if not os.path.exists(STATE_FILE): continue
                st = json.load(open(STATE_FILE, encoding='utf-8'))
            else:
                st = _get(SITE_URL + '/hlstate.json?t=' + str(int(time.time())))
            if isinstance(st, dict) and isinstance(st.get('w'), dict):
                st.setdefault('oc', {}); st.setdefault('since', int(time.time()))
                print(f'HL top: state from {src}: {len(st["w"])} wallets, {len(st["oc"])} outcome categories')
                return st
        except Exception as e:
            print('  HL state load failed', src, e)
    print('HL top: starting a fresh state')
    return {'v': 1, 'since': int(time.time()), 'w': {}, 'oc': {}}


# ---------- categories ----------
def _desc(d):
    out = {}
    for part in str(d or '').split('|'):
        k, _, v = part.partition(':')
        out[k] = v
    return out


def category(spec):
    name = str(spec.get('name') or '').lower()
    desc = str(spec.get('description') or '')
    d = _desc(desc)
    if 'sports' in name or 'participant' in d or 'competition' in d or 'sport' in d:
        return 'Sports'
    if 'policyrate' in name or 'fomc' in desc.lower() or 'cpi' in desc.lower():
        return 'Economics'
    perp = d.get('perp') or ''
    if perp:
        return 'Tradfi' if ':' in perp else 'Crypto'
    return 'Other'


def outcome_title(spec):
    d = _desc(spec.get('description'))
    tpl = str(spec.get('name') or '').replace('template:', '')
    a = d.get('perp', '')
    if tpl == 'binaryPrice': return f"{a} above {d.get('threshold')}"
    if tpl == 'priceTouch': return f"{a} touches {d.get('target')}"
    if tpl == 'scalarPrice': return f"{a} {d.get('low')}-{d.get('high')}"
    return d.get('participant') or spec.get('name') or ''


def map_live(meta, st):
    """Record categories for every live outcome; question outcomes inherit the question's category."""
    oc = st['oc']
    for o in meta.get('outcomes') or []:
        oc[str(o['outcome'])] = category(o)
    for q in meta.get('questions') or []:
        cat = category(q)
        for oid in [q.get('fallbackOutcome')] + list(q.get('namedOutcomes') or []):
            if oid is not None: oc[str(oid)] = cat


def cat_of(oid, st, budget):
    oc = st['oc']
    if oid in oc: return oc[oid]
    if budget['n'] <= 0: return None
    budget['n'] -= 1
    j = post({'type': 'settledOutcome', 'outcome': int(oid)})
    if j and isinstance(j.get('spec'), dict):
        oc[oid] = category(j['spec'])
        return oc[oid]
    return None


# ---------- discovery ----------
async def _listen(coins):
    import websockets
    seen = {}
    async with websockets.connect(WS, max_size=None, ping_interval=20) as ws:
        for c in coins:
            await ws.send(json.dumps({'method': 'subscribe', 'subscription': {'type': 'trades', 'coin': c}}))
        end = time.time() + LISTEN_SECONDS + min(30, len(coins) / 40)
        while time.time() < end:
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=max(0.1, end - time.time()))
            except asyncio.TimeoutError:
                break
            j = json.loads(msg)
            if j.get('channel') != 'trades': continue
            for t in j.get('data') or []:
                for u in t.get('users') or []:
                    u = str(u).lower()
                    seen[u] = seen.get(u, 0) + 1
    return seen


def discover(meta):
    coins = []
    for o in meta.get('outcomes') or []:
        n = len(o.get('sideSpecs') or []) or 2
        coins += ['#' + str(o['outcome'] * 10 + s) for s in range(n)]
    try:
        seen = asyncio.run(_listen(coins[:990]))
        print(f'HL top: trades feed on {len(coins)} outcome coins -> {len(seen)} wallets')
        return seen
    except Exception as e:
        print('  HL websocket discovery failed, using recent trades on a sample', e)
    seen = {}
    start = int(time.time() // 600) * 37 % max(1, len(coins))
    for c in (coins[start:] + coins[:start])[:40]:
        for t in post({'type': 'recentTrades', 'coin': c}) or []:
            for u in t.get('users') or []:
                u = str(u).lower(); seen[u] = seen.get(u, 0) + 1
    return seen


# ---------- refresh ----------
def refresh_wallet(addr, w, st, mids, now_ms, cat_budget):
    start = int(w.get('ft') or 0) + 1
    start = max(start, now_ms - BACKFILL_DAYS * 86400000)
    oc_stats = w.setdefault('o', {})
    for _ in range(MAX_PAGES):
        fills = post({'type': 'userFillsByTime', 'user': addr, 'startTime': start, 'aggregateByTime': True}, weight=60)
        if not isinstance(fills, list) or not fills: break
        fills.sort(key=lambda f: f.get('time', 0))
        for f in fills:
            coin = str(f.get('coin') or '')
            if not coin.startswith('#'): continue
            try: oid = str(int(coin[1:]) // 10)
            except ValueError: continue
            pnl = float(f.get('closedPnl') or 0) - (float(f.get('fee') or 0) if f.get('feeToken') in (None, '', 'USDC', 'USDH') else 0)
            d = str(f.get('dir') or '')
            vol = float(f.get('px') or 0) * float(f.get('sz') or 0) if d in ('Buy', 'Sell') else 0.0
            day = int(f.get('time', 0) // 86400000)
            s = oc_stats.get(oid) or [0.0, 0.0, day, day, 0]
            s[0] += pnl; s[1] += vol; s[2] = min(s[2], day); s[3] = max(s[3], day); s[4] += 1
            oc_stats[oid] = s
        last = fills[-1].get('time', start)
        w['ft'] = max(int(w.get('ft') or 0), int(last))
        if len(fills) < 2000: break
        start = int(last) + 1
    # open positions at the current mid
    sp = post({'type': 'spotClearinghouseState', 'user': addr}, weight=2) or {}
    opens = {}
    for b in sp.get('balances') or []:
        coin = str(b.get('coin') or '')
        if not coin.startswith('+'): continue
        try: n = int(coin[1:])
        except ValueError: continue
        size = float(b.get('total') or 0)
        if size <= 0: continue
        mid = mids.get('#' + str(n))
        if mid is None: continue
        value = size * float(mid)
        oid = str(n // 10)
        o = opens.get(oid) or [0.0, 0.0]
        o[0] += value - float(b.get('entryNtl') or 0); o[1] += value
        opens[oid] = o
    w['u'] = {k: [round(v[0], 2), round(v[1], 2)] for k, v in opens.items()}
    for oid in list(oc_stats) + list(opens):
        cat_of(oid, st, cat_budget)
    cutoff = now_ms // 86400000 - KEEP_DAYS
    for oid in [k for k, s in oc_stats.items() if s[3] < cutoff]:
        del oc_stats[oid]
    for oid, s in oc_stats.items():
        oc_stats[oid] = [round(s[0], 4), round(s[1], 2), s[2], s[3], s[4]]
    w['up'] = int(time.time())


def build_board(st, now_ms):
    today = now_ms // 86400000
    windows = {'7d': 7, '30d': 30, 'all': 10 ** 6}
    board = {c: {k: [] for k in windows} for c in CATS}
    for addr, w in st['w'].items():
        if not w.get('up'): continue
        per = {}
        for oid, s in (w.get('o') or {}).items():
            cat = st['oc'].get(oid) or 'Other'
            per.setdefault(cat, []).append(('r', oid, s))
        for oid, u in (w.get('u') or {}).items():
            cat = st['oc'].get(oid) or 'Other'
            per.setdefault(cat, []).append(('u', oid, u))
        for cat, items in per.items():
            if cat not in board: cat = 'Other'
            for win, days in windows.items():
                pnl = vol = openv = 0.0; mk = set(); wins = losses = 0
                for kind, oid, s in items:
                    if kind == 'r':
                        if s[3] < today - days: continue
                        pnl += s[0]; vol += s[1]; mk.add(oid)
                        if oid not in (w.get('u') or {}):
                            if s[0] > 0.01: wins += 1
                            elif s[0] < -0.01: losses += 1
                    else:
                        pnl += s[0]; openv += s[1]; mk.add(oid)
                if len(mk) < 3 or (vol < 50 and openv < 50): continue
                board[cat][win].append([addr, round(pnl, 2), round(vol, 2), len(mk), wins, losses, round(openv, 2)])
    for c in board:
        for k in board[c]:
            board[c][k].sort(key=lambda r: -r[1])
            board[c][k] = board[c][k][:TOP_N]
    return board


def main():
    t0 = time.time()
    st = load_state()
    meta = post({'type': 'outcomeMeta'}) or {}
    if not meta.get('outcomes'):
        print('  HL top: outcomeMeta unavailable, republishing the previous state')
    else:
        map_live(meta, st)
        now = int(time.time())
        for addr, n in discover(meta).items():
            w = st['w'].setdefault(addr, {'seen0': now})
            w['seen'] = now; w['k'] = w.get('k', 0) + n
    mids = post({'type': 'allMids'}, weight=2) or {}
    now_ms = int(time.time() * 1000)
    # refresh: never-read wallets first (most active first), then the stalest recently-seen ones
    W = st['w']
    fresh_cut = time.time() - 14 * 86400
    todo = sorted([a for a, w in W.items() if not w.get('up')], key=lambda a: -W[a].get('k', 0))
    todo += sorted([a for a, w in W.items() if w.get('up') and time.time() - w['up'] > REFRESH_EVERY_S and w.get('seen', 0) > fresh_cut], key=lambda a: W[a]['up'])
    budget_end = time.time() + REFRESH_BUDGET_S
    cat_budget = {'n': 30}
    done = 0
    for a in todo:
        if time.time() > budget_end: break
        try:
            refresh_wallet(a, W[a], st, mids, now_ms, cat_budget); done += 1
        except Exception as e:
            print('  HL refresh failed', a[:10], e)
    st['built'] = int(time.time())
    board = build_board(st, now_ms)
    read = sum(1 for w in W.values() if w.get('up'))
    json.dump(st, open(STATE_FILE, 'w', encoding='utf-8'), separators=(',', ':'))
    json.dump({'built': st['built'], 'since': st['since'], 'wallets': len(W), 'read': read, 'cats': board}, open(OUT_FILE, 'w', encoding='utf-8'), separators=(',', ':'))
    print(f'HL top: {len(W)} wallets known, {read} read ({done} this run), {round(time.time() - t0)}s')


if __name__ == '__main__':
    main()
