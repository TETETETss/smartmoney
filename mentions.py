"""Mention markets: every open Polymarket market whose question has the word "say" / "says"
(e.g. "Will Trump say 'crypto' during ...?"). Writes mentions.json for the Mentions menu.

Called from build.py. Scans the open markets on the Gamma API in parallel pages; takes ~10-30s.
"""
import json, os, re, time, urllib.request, urllib.error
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


def _page(off):
    d = _get(f'{GAMMA}?closed=false&active=true&limit={PAGE}&offset={off}')
    return d if isinstance(d, list) else ([] if d is not None else None)


def scan():
    t0, rows, seen, total = time.time(), [], set(), 0
    off, done = 0, False
    with cf.ThreadPoolExecutor(8) as ex:
        while not done and off < MAX_PAGES * PAGE:
            offs = [off + i * PAGE for i in range(8)]
            for page in ex.map(_page, offs):
                if page is None: continue
                total += len(page)
                if len(page) < PAGE: done = True
                for m in page:
                    q = m.get('question') or ''
                    if not WORD.search(q) or m.get('closed'): continue
                    mid = str(m.get('id') or m.get('conditionId') or '')
                    if not mid or mid in seen: continue
                    seen.add(mid)
                    ev = (m.get('events') or [{}])[0] or {}
                    try: px = [float(x) for x in json.loads(m.get('outcomePrices') or '[]')]
                    except Exception: px = []
                    ba, bb = _num(m.get('bestAsk')), _num(m.get('bestBid'))
                    yes = ba if 0 < ba < 1 else (px[0] if px else None)
                    rows.append({
                        'id': mid, 'q': q, 'w': _word(q),
                        'ev': ev.get('title') or '', 'es': ev.get('slug') or '', 'eid': str(ev.get('id') or ''),
                        'url': 'https://polymarket.com/event/' + (ev.get('slug') or m.get('slug') or ''),
                        'img': m.get('icon') or m.get('image') or ev.get('icon') or '',
                        'yes': round(yes, 3) if yes is not None else None,
                        'no': round(1 - bb, 3) if 0 < bb < 1 else (round(px[1], 3) if len(px) > 1 else None),
                        'vol': round(_num(m.get('volumeNum') or m.get('volume'))),
                        'v24': round(_num(m.get('volume24hr'))),
                        'liq': round(_num(m.get('liquidityNum') or m.get('liquidity'))),
                        'end': _ts(m.get('endDate') or ev.get('endDate')),
                        'new': _ts(m.get('createdAt') or m.get('startDate')),
                        'open': bool(m.get('acceptingOrders', True)),
                    })
            off += 8 * PAGE
    rows.sort(key=lambda r: -r['new'])
    print(f'  mentions: {len(rows)} "say" markets out of {total} open markets ({int(time.time() - t0)}s)')
    return {'built': int(time.time()), 'n': len(rows), 'scanned': total, 'm': rows}


def main():
    out = scan()
    if not out['m'] and out['scanned'] == 0:
        print('  mentions: Gamma API returned nothing, keeping old file'); return None
    json.dump(out, open(os.path.join(HERE, 'mentions.json'), 'w', encoding='utf-8'), separators=(',', ':'), ensure_ascii=False)
    return out


if __name__ == '__main__':
    main()
