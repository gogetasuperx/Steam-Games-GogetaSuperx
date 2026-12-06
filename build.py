import os
import re
import json
import time
import zlib
import struct
import requests
import datetime
from collections import Counter
from email.utils import format_datetime
from xml.sax.saxutils import escape
from bs4 import BeautifulSoup
from jinja2 import Environment, FileSystemLoader

CURATOR_ID = "44917508"
CURATOR_URL = f"https://store.steampowered.com/curator/{CURATOR_ID}/"
SITE_URL = "https://gogetasuperx.github.io/Steam-Games-GogetaSuperx"
HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Accept-Language': 'en-US,en;q=0.9,zh-CN;q=0.8,zh-TW;q=0.7,zh;q=0.6,ja;q=0.5,ko;q=0.4,ru;q=0.3,de;q=0.2,fr;q=0.1,*;q=0.1',
}
DATA_DIR = "data"
OUTPUT_DIR = "public"
UNKNOWN_TS_BASE = 946684800  # 2000-01-01

os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(OUTPUT_DIR, exist_ok=True)

SW_SOURCE = r"""/* GogetaSuperx archive service worker */
const STATE_CACHE = 'gx-state-v1';
const SYNC_TAG = 'gx-feed';

const OFFLINE = `<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Offline · GogetaSuperx Steam Games</title>
<style>
body{margin:0;min-height:100vh;display:grid;place-items:center;font-family:system-ui,sans-serif;color:#eef2f8;
background:radial-gradient(120% 90% at 10% -8%,#16265c 0%,transparent 56%),radial-gradient(110% 80% at 92% 0%,#3a1050 0%,transparent 52%),linear-gradient(180deg,#070c1c,#04060d 60%,#06081a)}
.box{max-width:420px;padding:30px;text-align:center}
h1{margin:0 0 10px;font-size:1.4rem;letter-spacing:-.02em}
p{margin:0 0 20px;color:#93a3b8;line-height:1.6;font-size:.9rem}
a{display:inline-block;padding:11px 20px;border-radius:99px;text-decoration:none;font-weight:800;font-size:.85rem;
color:#04121c;background:linear-gradient(100deg,#22d3ee,#3b82f6)}
</style></head><body><div class="box">
<h1>You are offline</h1>
<p>The archive needs a connection to load the latest games. Reconnect and try again.</p>
<a href="./index.html">Try again</a>
</div></body></html>`;

function scopeUrl(path) {
  return new URL(path, self.registration.scope).href;
}

function decodeEntities(s) {
  return String(s || '')
    .replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, '$1')
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&apos;/g, "'")
    .trim();
}

function parseFeed(xml) {
  const out = [];
  const re = /<item\b[^>]*>([\s\S]*?)<\/item>/gi;
  let m;
  while ((m = re.exec(xml))) {
    const block = m[1];
    const link = (block.match(/<link\b[^>]*>([\s\S]*?)<\/link>/i) || [])[1] || '';
    const guid = (block.match(/<guid\b[^>]*>([\s\S]*?)<\/guid>/i) || [])[1] || '';
    const title = (block.match(/<title\b[^>]*>([\s\S]*?)<\/title>/i) || [])[1] || '';
    const id = decodeEntities(guid || link);
    if (!id) continue;
    out.push({ id: id, title: decodeEntities(title) || 'New game', link: decodeEntities(link) });
  }
  return out;
}

async function readState() {
  try {
    const cache = await caches.open(STATE_CACHE);
    const res = await cache.match(scopeUrl('__state.json'));
    if (!res) return { ids: [], last: 0, tracked: 0, lastFound: 0 };
    const data = await res.json();
    return {
      ids: Array.isArray(data.ids) ? data.ids : [],
      last: data.last || 0,
      tracked: data.tracked || 0,
      lastFound: data.lastFound || 0
    };
  } catch (e) {
    return { ids: [], last: 0, tracked: 0, lastFound: 0 };
  }
}

async function writeState(state) {
  const cache = await caches.open(STATE_CACHE);
  await cache.put(
    scopeUrl('__state.json'),
    new Response(JSON.stringify(state), { headers: { 'Content-Type': 'application/json' } })
  );
}

async function broadcast(msg) {
  const all = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
  all.forEach(function (c) { c.postMessage(msg); });
}

async function checkFeed(force) {
  const res = await fetch(scopeUrl('rss.xml'), { cache: 'no-store' });
  if (!res.ok) throw new Error('Feed HTTP ' + res.status);
  const items = parseFeed(await res.text());

  const state = await readState();
  const known = new Set(state.ids);
  const firstEver = known.size === 0;
  const fresh = [];

  items.forEach(function (it) {
    if (!known.has(it.id)) { known.add(it.id); fresh.push(it); }
  });

  state.ids = Array.from(known).slice(-4000);
  state.tracked = state.ids.length;
  state.last = Date.now();
  state.lastFound = fresh.length;
  await writeState(state);

  if (fresh.length && (!firstEver || force)) {
    const names = fresh.slice(0, 3).map(function (f) { return f.title; }).join(' · ');
    await self.registration.showNotification(
      fresh.length + ' new game' + (fresh.length > 1 ? 's' : '') + ' on GogetaSuperx',
      {
        body: names,
        tag: 'gx-new-games',
        icon: scopeUrl('icon-192.png'),
        badge: scopeUrl('icon-192.png'),
        data: { url: fresh[0].link || scopeUrl('index.html') }
      }
    );
    await broadcast({ type: 'gx-new-games', count: fresh.length });
  }

  return { ok: true, fresh: fresh.length, firstEver: firstEver, tracked: state.tracked, last: state.last };
}

self.addEventListener('install', function (event) {
  event.waitUntil(self.skipWaiting());
});

self.addEventListener('activate', function (event) {
  event.waitUntil(self.clients.claim());
});

self.addEventListener('fetch', function (event) {
  if (event.request.mode === 'navigate') {
    event.respondWith(
      fetch(event.request).catch(function () {
        return new Response(OFFLINE, { headers: { 'Content-Type': 'text/html; charset=utf-8' } });
      })
    );
  }
});

self.addEventListener('periodicsync', function (event) {
  if (event.tag === SYNC_TAG) {
    event.waitUntil(checkFeed(false).catch(function () {}));
  }
});

self.addEventListener('notificationclick', function (event) {
  event.notification.close();
  const target = (event.notification.data && event.notification.data.url) || scopeUrl('index.html');
  event.waitUntil((async function () {
    const all = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const client of all) {
      if (client.url.indexOf(self.registration.scope) === 0) {
        await client.navigate(target);
        return client.focus();
      }
    }
    return self.clients.openWindow(target);
  })());
});

self.addEventListener('message', function (event) {
  const msg = event.data || {};
  const port = event.ports && event.ports[0];

  const work = (async function () {
    if (msg.type === 'gx-check') {
      try { return await checkFeed(!!msg.force); }
      catch (e) { return { ok: false, error: e && e.message ? e.message : 'Check failed' }; }
    }
    if (msg.type === 'gx-state') {
      const s = await readState();
      return { ok: true, tracked: s.tracked, last: s.last, lastFound: s.lastFound };
    }
    if (msg.type === 'gx-test') {
      await self.registration.showNotification('Test alert · GogetaSuperx', {
        body: 'Notifications are working. Real alerts name the games that just landed.',
        tag: 'gx-test',
        icon: scopeUrl('icon-192.png'),
        badge: scopeUrl('icon-192.png'),
        data: { url: scopeUrl('index.html') }
      });
      return { ok: true };
    }
    return { ok: false, error: 'Unknown message' };
  })();

  event.waitUntil(work.then(function (result) { if (port) port.postMessage(result); }));
});
"""


def set_session_cookies(session):
    session.cookies.set('mature_content', '1', domain='store.steampowered.com', path='/')
    session.cookies.set('wants_mature_content', '1', domain='store.steampowered.com', path='/')
    session.cookies.set('birthtime', '283993200', domain='store.steampowered.com', path='/')
    session.cookies.set('lastagecheckage', '1-0-1979', domain='store.steampowered.com', path='/')
    return session


def note_date_ts(desc):
    if not desc: return 0
    head = desc.split(' - ')[0].strip()
    for fmt in ("%d %B %Y", "%d %b %Y"):
        try:
            return datetime.datetime.strptime(head, fmt).timestamp()
        except Exception:
            pass
    return 0


def classify_offer(price, purchase_text='', curator_desc=''):
    d = (curator_desc or '').lower()
    p = (price or '').lower()
    t = (purchase_text or '').lower()

    if 'request access' in d: return 'request_access'
    if 'free to keep' in d: return 'free_limited_keep'
    if 'play for free' in d or 'free weekend' in d or 'free until' in d or 'free for limited' in d: return 'free_limited_play'
    if 'demo' in d: return 'demo'
    if 'coming soon' in d: return 'coming_soon'
    if 'free to play' in d or ' - free' in d or d.endswith('free'): return 'free'

    if 'request access' in t or 'request access' in p: return 'request_access'
    if 'free to keep' in t or 'free to keep' in p: return 'free_limited_keep'
    if 'play for free' in t or 'free weekend' in t or 'free until' in t: return 'free_limited_play'
    if 'demo' in p or 'download demo' in t: return 'demo'
    if 'coming soon' in p or 'not yet available' in p: return 'coming_soon'
    if p in ('free', 'free to play', 'play game') or p.startswith('free'): return 'free'
    if any(sym in p for sym in ['$','€','£','¥','₽','₩','₹']) or re.search(r'\d', p): return 'paid'
    if 'free to play' in t or 'play game' in t: return 'free'
    if 'coming soon' in t: return 'coming_soon'
    return 'other'


def get_yt_id(url):
    if not url: return None
    if 'youtu.be/' in url: return url.split('youtu.be/')[1].split('?')[0]
    elif 'youtube.com/watch?v=' in url: return url.split('v=')[1].split('&')[0]
    return None


def _png_write(path, size, rgba):
    raw = bytearray()
    stride = size * 4
    for y in range(size):
        raw.append(0)
        raw.extend(rgba[y * stride:(y + 1) * stride])

    def chunk(tag, data):
        return (struct.pack('>I', len(data)) + tag + data +
                struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff))

    ihdr = struct.pack('>IIBBBBB', size, size, 8, 6, 0, 0, 0)
    png = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) +
           chunk(b'IDAT', zlib.compress(bytes(raw), 9)) + chunk(b'IEND', b''))
    with open(path, 'wb') as f:
        f.write(png)


def _icon_rgba(size, maskable=False):
    buf = bytearray(size * size * 4)
    radius = 0 if maskable else int(size * 0.22)
    scale = (size / 24.0) * (0.66 if maskable else 0.84)
    off = (size - 24 * scale) / 2.0
    poly = [(13, 2), (4.5, 13), (10.5, 13), (9, 22), (19, 10), (13, 10), (14, 2)]
    pts = [(off + x * scale, off + y * scale) for x, y in poly]
    xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
    bx0, bx1 = min(xs), max(xs)
    by0, by1 = min(ys), max(ys)
    n = len(pts)
    inv = 1.0 / (2.0 * size)

    for y in range(size):
        row = y * size * 4
        for x in range(size):
            if radius:
                cx = radius if x < radius else (size - 1 - radius if x > size - 1 - radius else x)
                cy = radius if y < radius else (size - 1 - radius if y > size - 1 - radius else y)
                dx = x - cx; dy = y - cy
                if dx * dx + dy * dy > radius * radius:
                    continue

            t = (x + y) * inv
            if t < 0.5:
                u = t * 2.0
                r0, g0, b0 = 59, 130, 246
                r1, g1, b1 = 139, 92, 246
            else:
                u = (t - 0.5) * 2.0
                r0, g0, b0 = 139, 92, 246
                r1, g1, b1 = 217, 70, 239
            R = r0 + (r1 - r0) * u
            G = g0 + (g1 - g0) * u
            B = b0 + (b1 - b0) * u

            gx = (x - size * 0.24) / (size * 0.55)
            gy = (y - size * 0.16) / (size * 0.55)
            glow = 1.0 - (gx * gx + gy * gy)
            if glow > 0:
                R += 30 * glow; G += 150 * glow; B += 170 * glow

            if bx0 <= x <= bx1 and by0 <= y <= by1:
                inside = False
                j = n - 1
                px = x + 0.5; py = y + 0.5
                for i in range(n):
                    xi, yi = pts[i]; xj, yj = pts[j]
                    if (yi > py) != (yj > py):
                        xin = (xj - xi) * (py - yi) / (yj - yi) + xi
                        if px < xin:
                            inside = not inside
                    j = i
                if inside:
                    R = G = B = 255

            i = row + x * 4
            buf[i] = int(max(0, min(255, R)))
            buf[i + 1] = int(max(0, min(255, G)))
            buf[i + 2] = int(max(0, min(255, B)))
            buf[i + 3] = 255
    return buf


def write_app_assets():
    _png_write(os.path.join(OUTPUT_DIR, 'icon-192.png'), 192, _icon_rgba(192))
    _png_write(os.path.join(OUTPUT_DIR, 'icon-512.png'), 512, _icon_rgba(512))
    _png_write(os.path.join(OUTPUT_DIR, 'icon-maskable-512.png'), 512, _icon_rgba(512, True))

    manifest = {
        "name": "GogetaSuperx Steam Games",
        "short_name": "GSX Games",
        "description": "New free games, demos and early access — Steam curator reviews by GogetaSuperx.",
        "id": "./",
        "start_url": "./index.html",
        "scope": "./",
        "display": "standalone",
        "orientation": "any",
        "background_color": "#04060d",
        "theme_color": "#04060d",
        "categories": ["games", "entertainment", "news"],
        "icons": [
            {"src": "icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}
        ]
    }
    with open(os.path.join(OUTPUT_DIR, 'manifest.webmanifest'), 'w', encoding='utf-8') as f:
        json.dump(manifest, f, indent=2)

    with open(os.path.join(OUTPUT_DIR, 'sw.js'), 'w', encoding='utf-8') as f:
        f.write(SW_SOURCE)

    print("App assets written: manifest, service worker, 3 icons.")


def parse_recommendations(soup, start_index):
    entries = []
    for offset, rec in enumerate(soup.find_all('div', class_='recommendation')):
        a_tag = rec.find('a', attrs={'data-ds-appid': True})
        if not a_tag: continue
        appid = a_tag.get('data-ds-appid')
        review_type = "Informational"
        if rec.find('span', class_='color_recommended'): review_type = "Recommended"
        elif rec.find('span', class_='color_not_recommended'): review_type = "Not Recommended"
        desc_div = rec.find('div', class_='recommendation_desc')
        curator_desc = desc_div.get_text(strip=True) if desc_div else ""

        review_date_ts = note_date_ts(curator_desc)
        if review_date_ts == 0:
            date_span = rec.find('span', class_='curator_review_date')
            if date_span:
                try:
                    ds = date_span.get_text(strip=True)
                    dt = datetime.datetime.strptime(f"{ds} {datetime.datetime.now().year}", "%d %B %Y")
                    review_date_ts = dt.timestamp()
                except Exception:
                    pass

        yt_link = ""
        readmore = rec.find('div', class_='recommendation_readmore')
        if readmore:
            yt_a = readmore.find('a')
            if yt_a and 'youtu' in yt_a.get('href', ''): yt_link = yt_a.get('href')

        entries.append({'appid': appid, 'review_type': review_type,
                        'curator_desc': curator_desc, 'yt_link': yt_link,
                        'review_date_ts': review_date_ts,
                        'review_rank': start_index + offset})
    return entries


def fetch_curator_reviews():
    seen = {}
    ordered = []

    def add_entries(entries, source_name):
        added = 0
        for e in entries:
            appid = e['appid']
            if appid not in seen:
                seen[appid] = e
                ordered.append(appid)
                added += 1
        print(f"{source_name}: parsed {len(entries)} entries, added {added} new. Total unique: {len(ordered)}")
        return added

    session = requests.Session()
    session = set_session_cookies(session)
    try:
        print("Establishing Steam session...")
        session.get(CURATOR_URL, headers=HEADERS, timeout=15)
    except Exception as e:
        print(f"Warning: Could not load main curator page: {e}")

    ajax_url = f"{CURATOR_URL}ajaxgetfilteredrecommendations/render/"
    start = 0
    count = 50
    max_reviews = 2000
    while start < max_reviews:
        try:
            params = {'query': '', 'start': start, 'count': count, 'sort': 'recent'}
            res = session.get(ajax_url, params=params, headers=HEADERS, timeout=20)
            if res.status_code != 200:
                print(f"AJAX failed with status {res.status_code}, stopping.")
                break
            data = res.json()
            if start == 0:
                print(f"AJAX metadata: success={data.get('success')}, total_count={data.get('total_count')}, pagesize={data.get('pagesize')}")
            html = data.get('results_html', '')
            if not html:
                print("End of reviews reached (empty HTML).")
                break
            entries = parse_recommendations(BeautifulSoup(html, 'html.parser'), start)
            if not entries:
                print("End of reviews reached (no entries parsed).")
                break
            add_entries(entries, f"AJAX start={start}")
            start += count
            time.sleep(0.75)
        except Exception as e:
            print(f"AJAX page start={start} error: {e}")
            break

    print("Merging HTML fallback pages 1-5...")
    for page in range(1, 6):
        try:
            url = f"{CURATOR_URL}?p={page}&numperpage=100"
            res = session.get(url, headers=HEADERS, timeout=20)
            if res.status_code != 200:
                print(f"HTML page {page} status {res.status_code}")
                break
            entries = parse_recommendations(BeautifulSoup(res.text, 'html.parser'), (page - 1) * 100)
            if not entries:
                print(f"HTML page {page} had no entries.")
                break
            add_entries(entries, f"HTML page={page}")
            time.sleep(1)
        except Exception as e:
            print(f"HTML page {page} error: {e}")
            break

    print(f"Collected {len(ordered)} unique reviews this run")
    return [seen[a] for a in ordered]


def fetch_steam_data(appid):
    session = requests.Session()
    session = set_session_cookies(session)
    url = f"https://store.steampowered.com/app/{appid}/"
    try:
        res = session.get(url, headers=HEADERS, timeout=15)
        res.raise_for_status()
        soup = BeautifulSoup(res.text, 'html.parser')
        name_el = soup.find('div', class_='apphub_AppName') or soup.find('div', id='appHubTitle') or soup.find('title')
        name = name_el.get_text(strip=True) if name_el else "Unknown Game"
        if "on Steam" in name: name = name.replace("on Steam", "").strip()
        header_img = None
        img_el = soup.find('img', class_='game_header_image_full')
        if img_el and img_el.get('src'): header_img = img_el.get('src')
        if not header_img:
            og = soup.find('meta', property='og:image')
            if og and og.get('content'): header_img = og.get('content')
        if not header_img:
            header_img = f"https://cdn.akamai.steamstatic.com/steam/apps/{appid}/header.jpg"
        screenshots = []
        for s in soup.find_all('img', class_='highlight_screenshot_image')[:4]:
            if s.get('src'): screenshots.append(s.get('src'))
        tags = []
        tags_div = soup.find('div', class_='popular_tags')
        if tags_div: tags = [a.get_text(strip=True) for a in tags_div.find_all('a') if a.get_text(strip=True)][:6]
        short_desc_el = soup.find('div', class_='game_description_snippet')
        short_desc = short_desc_el.get_text(strip=True) if short_desc_el else ""
        desc_div = soup.find('div', id='game_area_description')
        desc_html = str(desc_div) if desc_div else f"<p>{short_desc}</p>"
        dev_div = soup.find('div', id='developers_list')
        developers = ', '.join([a.get_text(strip=True) for a in dev_div.find_all('a')]) if dev_div else "Unknown"
        date_div = soup.find('div', class_='date')
        release_date = date_div.get_text(strip=True) if date_div else "Unknown"

        purchase = soup.find('div', class_='game_area_purchase')
        purchase_text = purchase.get_text(' ', strip=True).lower() if purchase else ''
        price = ""
        price_el = soup.find('div', class_='game_purchase_price')
        if not price_el: price_el = soup.find('div', class_='discount_final_price')
        if price_el:
            price = price_el.get_text(strip=True)
        else:
            if 'request access' in purchase_text: price = 'Request Access'
            elif 'free to keep' in purchase_text: price = 'Free to keep (limited time)'
            elif 'play for free' in purchase_text or 'free weekend' in purchase_text: price = 'Free for limited time'
            elif 'coming soon' in purchase_text or 'not yet available' in purchase_text: price = 'Coming Soon'
            elif 'free to play' in purchase_text or 'play game' in purchase_text: price = 'Free'
            elif 'download demo' in purchase_text: price = 'Demo Available'
            else: price = 'See Steam'
        offer_type = classify_offer(price, purchase_text)

        return {'name': name, 'description': desc_html, 'short_desc': short_desc,
                'header_image': header_img, 'screenshots': screenshots, 'tags': tags,
                'developers': developers, 'publishers': developers,
                'release_date': release_date, 'price': price, 'offer_type': offer_type}
    except Exception as e:
        print(f"Error scraping {appid}: {e}")
        return None


def load_saved_games():
    saved = {}
    if os.path.exists(DATA_DIR):
        for fname in os.listdir(DATA_DIR):
            if fname.endswith('.json'):
                try:
                    with open(os.path.join(DATA_DIR, fname)) as f:
                        saved[fname[:-5]] = json.load(f)
                except Exception:
                    pass
    return saved


def generate_rss(site_games):
    items = []
    for g in site_games[:50]:
        ts = g.get('first_seen') or 0
        dt = datetime.datetime.fromtimestamp(ts).astimezone()
        pub = format_datetime(dt)
        title = escape(g.get('name') or 'Unknown Game')
        link = f"{SITE_URL}/game_{g['appid']}.html"
        note = g.get('curator_desc') or ''
        desc_text = f"{g.get('review_type', 'Informational')} review. {note}".strip()
        desc = escape(desc_text)
        items.append("    <item>\n"
            f"      <title>{title}</title>\n"
            f"      <link>{link}</link>\n"
            f"      <guid isPermaLink=\"true\">{link}</guid>\n"
            f"      <pubDate>{pub}</pubDate>\n"
            f"      <description>{desc}</description>\n"
            "    </item>")
    now_pub = format_datetime(datetime.datetime.now().astimezone())
    rss = ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
        "<rss version=\"2.0\" xmlns:atom=\"http://www.w3.org/2005/Atom\">\n"
        "  <channel>\n"
        f"    <title>GogetaSuperx Steam Games</title>\n"
        f"    <link>{SITE_URL}/</link>\n"
        "    <description>New Free Games Demos Early Access - latest Steam curator reviews by GogetaSuperx</description>\n"
        "    <language>en</language>\n"
        f"    <lastBuildDate>{now_pub}</lastBuildDate>\n"
        f"    <atom:link href=\"{SITE_URL}/rss.xml\" rel=\"self\" type=\"application/rss+xml\"/>\n"
        + "\n".join(items) + "\n"
        "  </channel>\n"
        "</rss>\n")
    with open(os.path.join(OUTPUT_DIR, "rss.xml"), "w", encoding="utf-8") as f:
        f.write(rss)
    print(f"RSS feed generated with {len(items)} items.")


def build_site(reviews):
    saved = load_saved_games()
    env = Environment(loader=FileSystemLoader('.'))
    index_tpl = env.get_template('index_tpl.html')
    game_tpl = env.get_template('game_tpl.html')
    new_count = 0

    for idx, r in enumerate(reviews):
        appid = r['appid']
        rank = r.get('review_rank', idx)
        note_ts = r.get('review_date_ts', 0)

        if appid in saved:
            saved[appid]['review_type'] = r['review_type']
            saved[appid]['curator_desc'] = r['curator_desc']
            saved[appid]['yt_link'] = r['yt_link']
            saved[appid]['review_rank'] = rank
            if note_ts > 0:
                saved[appid]['note_ts'] = note_ts
            elif 'note_ts' not in saved[appid]:
                saved[appid]['note_ts'] = note_date_ts(saved[appid].get('curator_desc', ''))

            if saved[appid].get('name') == 'Unknown Game (Fetch Failed)':
                print(f"Retrying fetch for previously failed game {appid}...")
                steam = fetch_steam_data(appid)
                if steam:
                    steam['appid'] = appid
                    steam['review_type'] = r['review_type']
                    steam['curator_desc'] = r['curator_desc']
                    steam['yt_link'] = r['yt_link']
                    steam['review_rank'] = rank
                    steam['note_ts'] = note_ts if note_ts > 0 else note_date_ts(r['curator_desc'])
                    saved[appid] = steam
        else:
            print(f"Fetching NEW game {appid}...")
            steam = fetch_steam_data(appid)
            if not steam:
                print(f"WARNING: Could not fetch Steam data for {appid}. Saving basic info anyway!")
                steam = {'appid': appid, 'name': 'Unknown Game (Fetch Failed)',
                    'description': '<p>Could not load details from Steam.</p>',
                    'short_desc': '', 'header_image': f"https://cdn.akamai.steamstatic.com/steam/apps/{appid}/header.jpg",
                    'screenshots': [], 'tags': [], 'developers': 'Unknown',
                    'publishers': 'Unknown', 'release_date': 'Unknown', 'price': 'See Steam', 'offer_type': 'other'}
            steam['appid'] = appid
            steam['review_type'] = r['review_type']
            steam['curator_desc'] = r['curator_desc']
            steam['yt_link'] = r['yt_link']
            steam['review_rank'] = rank
            steam['note_ts'] = note_ts if note_ts > 0 else note_date_ts(r['curator_desc'])
            saved[appid] = steam
            new_count += 1
            time.sleep(1.5)

        with open(os.path.join(DATA_DIR, f"{appid}.json"), 'w') as f:
            json.dump(saved[appid], f)

    repaired = 0
    for appid, d in saved.items():
        nts = d.get('note_ts') or note_date_ts(d.get('curator_desc', ''))
        rank = d.get('review_rank', 999999)
        target = nts if nts > 0 else (UNKNOWN_TS_BASE - rank)
        if abs((d.get('first_seen') or 0) - target) > 1:
            repaired += 1
        d['note_ts'] = nts
        d['first_seen'] = target
        with open(os.path.join(DATA_DIR, f"{appid}.json"), 'w') as f:
            json.dump(d, f)

    print(f"Added {new_count} new games. Total saved: {len(saved)}. Timestamps repaired: {repaired}")

    site_games = []
    for appid, d in saved.items():
        game_info = {'appid': appid, 'name': d.get('name'), 'header_image': d.get('header_image'),
            'screenshots': d.get('screenshots', []), 'tags': d.get('tags', []),
            'price': d.get('price', ''),
            'offer_type': classify_offer(d.get('price', ''), '', d.get('curator_desc', '')),
            'description': d.get('description'),
            'developers': d.get('developers'), 'publishers': d.get('publishers'),
            'release_date': d.get('release_date'), 'review_type': d.get('review_type'),
            'curator_desc': d.get('curator_desc'), 'yt_id': get_yt_id(d.get('yt_link')),
            'first_seen': d.get('first_seen', 0),
            'has_date': 1 if (d.get('note_ts') or 0) > 0 else 0,
            'review_rank': d.get('review_rank', 999999)}
        site_games.append(game_info)
        game_tpl.stream(game=game_info).dump(os.path.join(OUTPUT_DIR, f"game_{appid}.html"))

    site_games.sort(key=lambda g: (-(g.get('first_seen') or 0), g.get('review_rank', 999999)))

    tag_counter = Counter()
    for g in site_games:
        for t in (g.get('tags') or []):
            if t:
                tag_counter[t] += 1
    popular_tags = [t for t, _ in tag_counter.most_common(30)]
    print(f"Popular tags for filter bar: {popular_tags}")

    index_tpl.stream(games=site_games, tags=popular_tags, build_ts=int(time.time())).dump(os.path.join(OUTPUT_DIR, "index.html"))
    generate_rss(site_games)
    write_app_assets()
    print(f"Site generation complete. Total games on site: {len(site_games)}")


if __name__ == "__main__":
    reviews = fetch_curator_reviews()
    build_site(reviews)
