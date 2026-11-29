"""Mention markets: every open Polymarket market whose question has the word "say" / "says"
(e.g. "Will Trump say 'crypto' during ...?"). Writes mentions.json for the Mentions menu.

Called from build.py. Scans the open markets on the Gamma API in parallel pages; takes ~10-30s.
"""
import json, os, re, time, urllib.request, urllib.error, urllib.parse
import concurrent.futures as cf

HERE = os.path.dirname(os.path.abspath(__file__))
GAMMA = 'https://gamma-api.polymarket.com/markets'
PAGE = 500
MAX_PAGES = int(os.environ.get('MENTION_PAGES', 120))     # 60k open markets max
WORD = re.compile(r'\bsays?\b', re.I)
UA = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130 Safari/537.36', 'Accept': 'application/json'}


def _get(url, tries=3):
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


def _num(x):
    try: return float(x)
    except Exception: return 0.0


def _ts(s):
    if not s: return 0
    try:
        from datetime import datetime
        return int(datetime.fromisoformat(str(s).replace('Z', '+00:00')).timestamp())
    except Exception:
        return 0


def _word(q):
    """The word/phrase being asked about: text in quotes, else what follows 'say'."""
    m = re.search(r'["“”\'‘’]([^"“”\'‘’]{1,60})["“”\'‘’]', q)
    if m: return m.group(1).strip()
    m = re.search(r'\bsays?\s+(.{1,40}?)(?:\s+(?:during|in|on|at|by|before|at the|this)\b|\?|$)', q, re.I)
    return m.group(1).strip() if m else ''


def _row(m, ev=None):
    q = m.get('question') or ''
    if not WORD.search(q) or m.get('closed'): return None
    mid = str(m.get('id') or m.get('conditionId') or '')
    if not mid: return None
    ev = ev or (m.get('events') or [{}])[0] or {}
    try: px = [float(x) for x in json.loads(m.get('outcomePrices') or '[]')]
    except Exception: px = []
    ba, bb = _num(m.get('bestAsk')), _num(m.get('bestBid'))
    yes = ba if 0 < ba < 1 else (px[0] if px else None)
    return {
        'id': mid, 'q': q, 'w': _word(q),
        'ev': ev.get('title') or '', 'es': ev.get('slug') or '', 'eid': str(ev.get('id') or ''),
        'url': 'https://polymarket.com/event/' + (ev.get('slug') or m.get('slug') or ''),
        'img': m.get('icon') or m.get('image') or ev.get('icon') or ev.get('image') or '',
        'yes': round(yes, 3) if yes is not None else None,
        'no': round(1 - bb, 3) if 0 < bb < 1 else (round(px[1], 3) if len(px) > 1 else None),
        'vol': round(_num(m.get('volumeNum') or m.get('volume'))),
        'v24': round(_num(m.get('volume24hr'))),
        'liq': round(_num(m.get('liquidityNum') or m.get('liquidity'))),
        'end': _ts(m.get('endDate') or ev.get('endDate')),
        'new': _ts(m.get('createdAt') or m.get('startDate') or ev.get('createdAt')),
        'open': bool(m.get('acceptingOrders', True)),
    }


def _newest():
    """The newest open markets (Gamma only serves the first page with offset paging)."""
    for order in ('createdAt', 'startDate', 'id'):
        d = _get(f'{GAMMA}?closed=false&limit=500&order={order}&ascending=false')
        if isinstance(d, list) and d:
            print(f'  mentions: newest 500 by {order}')
            return d
    return []


def _by_tag():
    """Everything tagged as a mention market, via keyset paging."""
    out = []
    for slug in ('mentions', 'mention-markets'):
        t = _get('https://gamma-api.polymarket.com/tags/slug/' + slug)
        tid = (t or {}).get('id') if isinstance(t, dict) else None
        if not tid: continue
        cur, n = '', 0
        for _ in range(60):
            d = _get(f'{GAMMA}/keyset?closed=false&limit=100&tag_id={tid}' + (f'&after_cursor={urllib.parse.quote(cur)}' if cur else ''))
            if not isinstance(d, dict): break
            ms = d.get('markets') or []
            out += ms; n += len(ms)
            cur = d.get('next_cursor') or ''
            if not cur: break
        print(f'  mentions: tag {slug} (id {tid}): {n} open markets')
    return out


def _by_search():
    out = []
    for q in ('say', 'what will say', 'will say'):
        d = _get('https://gamma-api.polymarket.com/public-search?' + urllib.parse.urlencode({'q': q, 'events_status': 'active', 'limit_per_type': 100, 'keep_closed_markets': 0}))
        evs = (d or {}).get('events') or [] if isinstance(d, dict) else []
        for e in evs:
            for m in e.get('markets') or []:
                out.append((m, e))
    print(f'  mentions: search found {len(out)} markets')
    return out


def scan():
    t0, found = time.time(), {}
    def add(m, ev=None, src=''):
        r = _row(m, ev)
        if r: found[r['id']] = r
    for m in _newest(): add(m)
    try:
        for m in _by_tag(): add(m)
    except Exception as e: print('  mentions: tag scan failed', e)
    try:
        for m, e in _by_search(): add(m, e)
    except Exception as e: print('  mentions: search failed', e)
    # keep markets found on earlier builds (the newest-500 window moves on), drop ones that ended
    prev = _get(os.environ.get('SITE_URL', 'https://smartmoney-2ym.pages.dev') + '/mentions.json?t=' + str(int(time.time()))) or {}
    now = time.time(); kept = 0
    for r in (prev.get('m') or []) if isinstance(prev, dict) else []:
        if r.get('id') in found: continue
        if r.get('end') and r['end'] < now - 3600: continue
        found[r['id']] = r; kept += 1
    rows = sorted(found.values(), key=lambda r: -(r.get('new') or 0))
    print(f'  mentions: {len(rows)} "say" markets ({kept} carried over from the last build) in {int(time.time() - t0)}s')
    return {'built': int(time.time()), 'n': len(rows), 'scanned': len(rows), 'm': rows}


def main():
    out = scan()
    if not out['m']:
        print('  mentions: Gamma API returned nothing, keeping old file'); return None
    json.dump(out, open(os.path.join(HERE, 'mentions.json'), 'w', encoding='utf-8'), separators=(',', ':'), ensure_ascii=False)
    return out


if __name__ == '__main__':
    main()
