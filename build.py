import os
import re
import json
import time
import hashlib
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

GOOGLE_SITE_VERIFICATION = "4FQwxQ4pe52uWtTHgqQV_KCfBvFZPprCUDqDDGACkdo"

SITE_DESC = ("Steam curator archive of new free games, demos, playtests and early access titles, "
             "reviewed by GogetaSuperx.")

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Accept-Language': 'en-US,en;q=0.9,zh-CN;q=0.8,zh-TW;q=0.7,zh;q=0.6,ja;q=0.5,ko;q=0.4,ru;q=0.3,de;q=0.2,fr;q=0.1,*;q=0.1',
}
DATA_DIR = "data"
OUTPUT_DIR = "public"

UNKNOWN_TS_BASE = 946684800  # 2000-01-01

FP_VERSION = 3               # 3: name removed from editorial fingerprint
MISS_TOLERANCE = 3           # confirmations before a definite value may degrade
EMPTY_NOTE_ABORT = 0.5       # circuit breaker on a broken curator markup

STORE_REFRESH_DAYS = 7
STORE_REFRESH_MAX = 40
STORE_RETRY_DAYS = 1
STORE_DEAD_DAYS = 30
STORE_FAIL_MAX = 5

RSS_ITEMS = 50
CARD_NOTE_CHARS = 220
NOSCRIPT_LINKS = 150
UPDATED_GAP_DAYS = 30

OFFER_LABELS = {
    'free': 'Free', 'demo': 'Demo', 'request_access': 'Request Access',
    'free_limited_play': 'Free for limited time', 'free_limited_keep': 'Free to keep (limited)',
    'paid': 'Paid', 'coming_soon': 'Coming Soon', 'other': 'See Steam',
}

os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(OUTPUT_DIR, exist_ok=True)


def json_for_script(obj):
    s = json.dumps(obj, ensure_ascii=False, separators=(',', ':'))
    return s.replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')


def set_session_cookies(session):
    session.cookies.set('mature_content', '1', domain='store.steampowered.com', path='/')
    session.cookies.set('wants_mature_content', '1', domain='store.steampowered.com', path='/')
    session.cookies.set('birthtime', '283993200', domain='store.steampowered.com', path='/')
    session.cookies.set('lastagecheckage', '1-0-1979', domain='store.steampowered.com', path='/')
    return session


def iso_date(ts):
    try:
        return datetime.datetime.fromtimestamp(float(ts)).astimezone().strftime('%Y-%m-%d')
    except Exception:
        return datetime.datetime.now().strftime('%Y-%m-%d')


def clip(text, limit=300):
    t = re.sub(r'\s+', ' ', (text or '')).strip()
    if len(t) <= limit:
        return t
    return t[:limit - 1].rsplit(' ', 1)[0] + '…'


def note_date_ts(desc):
    if not desc:
        return 0
    s = desc.replace('\u2013', '-').replace('\u2014', '-').strip()
    head = re.split(r'\s+-\s+', s, maxsplit=1)[0].strip()
    if not head:
        return 0
    fmts = ("%d %B %Y", "%d %b %Y", "%d %B, %Y", "%d %b, %Y",
            "%B %d, %Y", "%b %d, %Y", "%Y-%m-%d")
    for fmt in fmts:
        try:
            return datetime.datetime.strptime(head, fmt).timestamp()
        except Exception:
            pass
    m = re.search(r'(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})', head)
    if m:
        for fmt in ("%d %B %Y", "%d %b %Y"):
            try:
                return datetime.datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", fmt).timestamp()
            except Exception:
                pass
    m2 = re.search(r'([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})', head)
    if m2:
        for fmt in ("%B %d %Y", "%b %d %Y"):
            try:
                return datetime.datetime.strptime(f"{m2.group(1)} {m2.group(2)} {m2.group(3)}", fmt).timestamp()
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
    if any(sym in p for sym in ['$', '€', '£', '¥', '₽', '₩', '₹']) or re.search(r'\d', p): return 'paid'
    if 'free to play' in t or 'play game' in t: return 'free'
    if 'coming soon' in t: return 'coming_soon'
    return 'other'


def get_yt_id(url):
    if not url:
        return None
    if 'youtu.be/' in url:
        return url.split('youtu.be/')[1].split('?')[0]
    if 'youtube.com/watch?v=' in url:
        return url.split('v=')[1].split('&')[0]
    if 'youtube.com/embed/' in url:
        return url.split('youtube.com/embed/')[1].split('?')[0]
    return None


def accept_nonempty(entry, key, new_val, miss_key):
    """Never let one empty scrape erase a good value. Returns True if deferred."""
    old = entry.get(key) or ''
    if new_val:
        entry[key] = new_val
        entry[miss_key] = 0
        return False
    if not old:
        entry[key] = ''
        entry[miss_key] = 0
        return False
    n = (entry.get(miss_key) or 0) + 1
    entry[miss_key] = n
    if n >= MISS_TOLERANCE:
        entry[key] = ''
        entry[miss_key] = 0
        return False
    return True


def accept_verdict(entry, new_val):
    """A definite verdict may only fall back to Informational after confirmation."""
    old = entry.get('review_type') or ''
    if old in ('Recommended', 'Not Recommended') and new_val == 'Informational':
        n = (entry.get('_miss_verdict') or 0) + 1
        entry['_miss_verdict'] = n
        if n >= MISS_TOLERANCE:
            entry['review_type'] = new_val
            entry['_miss_verdict'] = 0
            return False
        return True
    entry['review_type'] = new_val
    entry['_miss_verdict'] = 0
    return False


def parse_recommendations(soup, start_index):
    entries = []
    for offset, rec in enumerate(soup.find_all('div', class_='recommendation')):
        a_tag = rec.find('a', attrs={'data-ds-appid': True})
        if not a_tag:
            continue
        appid = (a_tag.get('data-ds-appid') or '').strip()
        if not appid or not appid.isdigit():
            continue

        review_type = "Informational"
        if rec.find('span', class_='color_recommended'):
            review_type = "Recommended"
        elif rec.find('span', class_='color_not_recommended'):
            review_type = "Not Recommended"

        desc_div = rec.find('div', class_='recommendation_desc')
        curator_desc = desc_div.get_text(strip=True) if desc_div else ""

        review_date_ts = note_date_ts(curator_desc)
        if review_date_ts == 0:
            date_span = rec.find('span', class_='curator_review_date')
            if date_span:
                raw = date_span.get_text(strip=True)
                year = datetime.datetime.now().year
                for fmt in ("%d %B %Y", "%d %b %Y"):
                    try:
                        review_date_ts = datetime.datetime.strptime(f"{raw} {year}", fmt).timestamp()
                        break
                    except Exception:
                        pass

        yt_link = ""
        readmore = rec.find('div', class_='recommendation_readmore')
        if readmore:
            for yt_a in readmore.find_all('a', href=True):
                if 'youtu' in yt_a['href']:
                    yt_link = yt_a['href']
                    break

        entries.append({
            'appid': appid,
            'review_type': review_type,
            'curator_desc': curator_desc,
            'yt_link': yt_link,
            'review_date_ts': review_date_ts,
            'review_rank': start_index + offset,
        })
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
        session.get(CURATOR_URL, headers=HEADERS, timeout=20)
    except Exception as e:
        print(f"Warning: Could not load main curator page: {e}")

    ajax_url = f"{CURATOR_URL}ajaxgetfilteredrecommendations/render/"
    start = 0
    count = 50
    max_reviews = 2000

    while start < max_reviews:
        entries = None
        stop = False

        for attempt in (1, 2):
            try:
                params = {'query': '', 'start': start, 'count': count, 'sort': 'recent'}
                res = session.get(ajax_url, params=params, headers=HEADERS, timeout=25)

                if res.status_code != 200:
                    print(f"AJAX start={start} attempt {attempt}: status {res.status_code}")
                    if attempt == 1:
                        time.sleep(3)
                        continue
                    stop = True
                    break

                data = res.json()
                if start == 0 and attempt == 1:
                    print(f"AJAX metadata: success={data.get('success')}, total_count={data.get('total_count')}, pagesize={data.get('pagesize')}")

                html = data.get('results_html', '') or ''
                if not html.strip():
                    print("End of reviews reached (empty HTML).")
                    stop = True
                    break

                parsed = parse_recommendations(BeautifulSoup(html, 'html.parser'), start)
                if not parsed:
                    print("End of reviews reached (no entries parsed).")
                    stop = True
                    break

                entries = parsed
                break

            except Exception as e:
                print(f"AJAX start={start} attempt {attempt} error: {e}")
                if attempt == 1:
                    time.sleep(3)
                else:
                    stop = True

        if stop or entries is None:
            break

        add_entries(entries, f"AJAX start={start}")
        start += count
        time.sleep(0.75)

    print("Merging HTML fallback pages 1-5...")
    for page in range(1, 6):
        try:
            url = f"{CURATOR_URL}?p={page}&numperpage=100"
            res = session.get(url, headers=HEADERS, timeout=25)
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


def clean_title(raw):
    t = (raw or '').strip()
    t = re.sub(r'^Save\s+\d+%\s+on\s+', '', t, flags=re.I)
    t = re.sub(r'\s+on\s+Steam\s*$', '', t, flags=re.I)
    return t.strip() or "Unknown Game"


def extract_screenshots(soup, limit=4):
    shots = []
    seen_keys = set()

    def add(u):
        if not u:
            return
        u = u.split('?')[0]
        if '/ss_' not in u:
            return
        u = re.sub(r'\.\d+x\d+(?=\.(?:jpg|jpeg|png|webp))', '.1920x1080', u, flags=re.I)
        key = u.rsplit('/', 1)[-1].split('.')[0]
        if key in seen_keys:
            return
        seen_keys.add(key)
        shots.append(u)

    for im in soup.find_all('img'):
        add(im.get('src') or '')
        add(im.get('data-src') or '')
    for a in soup.find_all('a', href=True):
        add(a['href'])

    return shots[:limit]


def extract_people(soup, kind):
    wanted = kind.lower()
    for row in soup.find_all('div', class_='dev_row'):
        sub = row.find('div', class_='subtitle')
        summ = row.find('div', class_='summary')
        if not sub or not summ:
            continue
        if wanted in sub.get_text(strip=True).lower():
            names = [a.get_text(strip=True) for a in summ.find_all('a') if a.get_text(strip=True)]
            if not names:
                txt = summ.get_text(strip=True)
                if txt:
                    names = [txt]
            if names:
                return ', '.join(dict.fromkeys(names))

    if kind == 'developer':
        dev_div = soup.find('div', id='developers_list')
        if dev_div:
            names = [a.get_text(strip=True) for a in dev_div.find_all('a') if a.get_text(strip=True)]
            if names:
                return ', '.join(dict.fromkeys(names))

    links = []
    for a in soup.find_all('a', href=re.compile(r'/' + wanted + r'/')):
        txt = a.get_text(strip=True)
        if txt:
            links.append(txt)
    if links:
        return ', '.join(list(dict.fromkeys(links))[:3])
    return ''


STORE_FIELDS = ('name', 'description', 'short_desc', 'header_image', 'screenshots',
                'tags', 'developers', 'publishers', 'release_date', 'price')


def fetch_steam_data(appid):
    session = requests.Session()
    session = set_session_cookies(session)
    url = f"https://store.steampowered.com/app/{appid}/"

    for attempt in (1, 2):
        try:
            res = session.get(url, headers=HEADERS, timeout=25)
            res.raise_for_status()
            soup = BeautifulSoup(res.text, 'html.parser')

            name_el = (soup.find('div', class_='apphub_AppName')
                       or soup.find('div', id='appHubTitle')
                       or soup.find('title'))
            name = clean_title(name_el.get_text(strip=True) if name_el else '')

            if name == "Unknown Game" and attempt == 1:
                time.sleep(2)
                continue

            header_img = None
            img_el = soup.find('img', class_='game_header_image_full')
            if img_el and img_el.get('src'):
                header_img = img_el['src']
            if not header_img:
                og = soup.find('meta', property='og:image')
                if og and og.get('content'):
                    header_img = og['content']
            if not header_img:
                header_img = f"https://cdn.akamai.steamstatic.com/steam/apps/{appid}/header.jpg"

            screenshots = extract_screenshots(soup, 4)

            tags = []
            tags_div = soup.find('div', class_='popular_tags')
            if tags_div:
                tags = [a.get_text(strip=True) for a in tags_div.find_all('a') if a.get_text(strip=True)]
            if not tags:
                tags = [a.get_text(strip=True) for a in soup.find_all('a', class_='app_tag') if a.get_text(strip=True)]
            tags = list(dict.fromkeys(tags))[:6]

            short_desc_el = soup.find('div', class_='game_description_snippet')
            short_desc = short_desc_el.get_text(strip=True) if short_desc_el else ""

            desc_div = soup.find('div', id='game_area_description')
            desc_html = str(desc_div) if desc_div else f"<p>{short_desc}</p>"

            developers = extract_people(soup, 'developer') or "Unknown"
            publishers = extract_people(soup, 'publisher') or developers

            date_div = soup.find('div', class_='date')
            release_date = date_div.get_text(strip=True) if date_div else "Unknown"

            purchase = soup.find('div', class_='game_area_purchase')
            purchase_text = purchase.get_text(' ', strip=True).lower() if purchase else ''

            price_el = soup.find('div', class_='game_purchase_price')
            if not price_el:
                price_el = soup.find('div', class_='discount_final_price')

            if price_el:
                price = price_el.get_text(strip=True)
            else:
                if 'request access' in purchase_text:
                    price = 'Request Access'
                elif 'free to keep' in purchase_text:
                    price = 'Free to keep (limited time)'
                elif 'play for free' in purchase_text or 'free weekend' in purchase_text:
                    price = 'Free for limited time'
                elif 'coming soon' in purchase_text or 'not yet available' in purchase_text:
                    price = 'Coming Soon'
                elif 'free to play' in purchase_text or 'play game' in purchase_text:
                    price = 'Free'
                elif 'download demo' in purchase_text:
                    price = 'Demo Available'
                else:
                    price = 'See Steam'

            return {
                'name': name,
                'description': desc_html,
                'short_desc': short_desc,
                'header_image': header_img,
                'screenshots': screenshots,
                'tags': tags,
                'developers': developers,
                'publishers': publishers,
                'release_date': release_date,
                'price': price,
                'offer_type': classify_offer(price, purchase_text),
            }

        except Exception as e:
            print(f"Error scraping {appid} (attempt {attempt}): {e}")
            if attempt == 1:
                time.sleep(2)

    return None


def load_saved_games():
    saved = {}
    corrupt = []
    if os.path.exists(DATA_DIR):
        for fname in sorted(os.listdir(DATA_DIR)):
            if not fname.endswith('.json'):
                continue
            path = os.path.join(DATA_DIR, fname)
            try:
                with open(path, encoding='utf-8') as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    saved[fname[:-5]] = data
                else:
                    corrupt.append(fname)
            except Exception as e:
                corrupt.append(f"{fname} ({e})")
    if corrupt:
        print(f"WARNING: {len(corrupt)} unreadable data file(s) will be rebuilt: {corrupt[:10]}")
    print(f"Loaded {len(saved)} saved games from {DATA_DIR}/")
    return saved


def content_fingerprint(d):
    """Everything on the page. Drives sitemap lastmod."""
    parts = [
        d.get('name', ''), d.get('curator_desc', ''), d.get('yt_link', ''),
        d.get('review_type', ''), d.get('price', ''),
        d.get('developers', ''), d.get('publishers', ''), d.get('release_date', ''),
        d.get('header_image', ''), d.get('short_desc', ''), d.get('description', ''),
        '|'.join(d.get('tags') or []), '|'.join(d.get('screenshots') or []),
    ]
    blob = '\u0001'.join(str(p) for p in parts)
    return hashlib.sha256(blob.encode('utf-8')).hexdigest()[:16]


def editorial_fingerprint(d):
    """Only what YOU wrote. A Steam-side rename is deliberately NOT here."""
    parts = [
        d.get('curator_desc', ''), d.get('yt_link', ''), d.get('review_type', ''),
    ]
    blob = '\u0001'.join(str(p) for p in parts)
    return hashlib.sha256(blob.encode('utf-8')).hexdigest()[:16]


def generate_rss(site_games):
    ordered = sorted(site_games,
                     key=lambda g: -(g.get('editorial_ts') or g.get('updated_ts') or 0))
    items = []
    for g in ordered[:RSS_ITEMS]:
        ts = g.get('editorial_ts') or g.get('updated_ts') or g.get('first_seen') or 0
        dt = datetime.datetime.fromtimestamp(ts).astimezone()
        pub = format_datetime(dt)
        title = escape(g.get('name') or 'Unknown Game')
        link = f"{SITE_URL}/game_{g['appid']}.html"
        note = g.get('curator_desc') or ''
        is_update = bool(g.get('has_date')) and (ts - (g.get('first_seen') or 0)) > UPDATED_GAP_DAYS * 86400
        kind = 'Updated' if is_update else 'New'
        desc_text = f"{kind} · {g.get('review_type', 'Informational')} review. {note}".strip()
        desc = escape(desc_text)
        rev = g.get('guid_rev') or '1'
        guid = escape(f"{link}#r{rev}")
        items.append("    <item>\n"
            f"      <title>{title}</title>\n"
            f"      <link>{link}</link>\n"
            f"      <guid isPermaLink=\"false\">{guid}</guid>\n"
            f"      <pubDate>{pub}</pubDate>\n"
            f"      <description>{desc}</description>\n"
            "    </item>")

    now_pub = format_datetime(datetime.datetime.now().astimezone())
    rss = ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
        "<rss version=\"2.0\" xmlns:atom=\"http://www.w3.org/2005/Atom\">\n"
        "  <channel>\n"
        "    <title>GogetaSuperx Steam Games</title>\n"
        f"    <link>{SITE_URL}/</link>\n"
        f"    <description>{escape(SITE_DESC)}</description>\n"
        "    <language>en</language>\n"
        f"    <lastBuildDate>{now_pub}</lastBuildDate>\n"
        f"    <atom:link href=\"{SITE_URL}/rss.xml\" rel=\"self\" type=\"application/rss+xml\"/>\n"
        + "\n".join(items) + "\n"
        "  </channel>\n"
        "</rss>\n")

    with open(os.path.join(OUTPUT_DIR, "rss.xml"), "w", encoding="utf-8") as f:
        f.write(rss)
    print(f"RSS feed generated with {len(items)} items (ordered by last editorial change).")


def generate_sitemap(site_games, build_ts):
    rows = []
    rows.append((SITE_URL + "/", iso_date(build_ts), "daily", "1.0"))
    for g in site_games:
        loc = f"{SITE_URL}/game_{g['appid']}.html"
        lm = iso_date(g.get('updated_ts') or g.get('first_seen') or build_ts)
        rows.append((loc, lm, "monthly", "0.6"))

    parts = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for loc, lm, freq, prio in rows:
        parts.append("  <url>")
        parts.append(f"    <loc>{escape(loc)}</loc>")
        parts.append(f"    <lastmod>{lm}</lastmod>")
        parts.append(f"    <changefreq>{freq}</changefreq>")
        parts.append(f"    <priority>{prio}</priority>")
        parts.append("  </url>")
    parts.append("</urlset>")

    with open(os.path.join(OUTPUT_DIR, "sitemap.xml"), "w", encoding="utf-8") as f:
        f.write("\n".join(parts) + "\n")
    print(f"Sitemap generated with {len(rows)} URLs.")


def generate_robots():
    txt = ("User-agent: *\n"
           "Allow: /\n"
           "\n"
           f"Sitemap: {SITE_URL}/sitemap.xml\n")
    with open(os.path.join(OUTPUT_DIR, "robots.txt"), "w", encoding="utf-8") as f:
        f.write(txt)
    print("robots.txt generated.")


def build_site(reviews):
    saved = load_saved_games()
    env = Environment(loader=FileSystemLoader('.'))
    index_tpl = env.get_template('index_tpl.html')
    game_tpl = env.get_template('game_tpl.html')
    now_ts = int(time.time())
    new_count = 0
    deferred = 0

    pre_editorial = {
        a: (d.get('curator_desc') or '', d.get('yt_link') or '', d.get('review_type') or '')
        for a, d in saved.items()
    }

    # Circuit breaker: a broken curator markup must not rewrite the archive.
    if reviews:
        empty = sum(1 for r in reviews if not (r.get('curator_desc') or '').strip())
        ratio = empty / len(reviews)
        if ratio > EMPTY_NOTE_ABORT:
            print(f"WARNING: {ratio:.0%} of fetched notes are empty — run declared unreliable. "
                  f"Editorial fields and new additions skipped; pages rebuilt from saved data.")
            reviews = []
        else:
            print(f"Note coverage: {len(reviews) - empty}/{len(reviews)} fetched reviews carry a note.")
    else:
        print("WARNING: no reviews fetched this run; pages rebuilt from saved data.")

    for idx, r in enumerate(reviews):
        appid = r['appid']
        rank = r.get('review_rank', idx)
        note_ts = r.get('review_date_ts', 0) or note_date_ts(r.get('curator_desc', ''))
        sort_ts = note_ts if note_ts > 0 else (UNKNOWN_TS_BASE - rank)

        if appid in saved:
            entry = saved[appid]
            if accept_verdict(entry, r['review_type']):
                deferred += 1
            if accept_nonempty(entry, 'curator_desc', r['curator_desc'], '_miss_desc'):
                deferred += 1
            if accept_nonempty(entry, 'yt_link', r['yt_link'], '_miss_yt'):
                deferred += 1
            entry['review_rank'] = rank

            eff_note_ts = note_ts or note_date_ts(entry.get('curator_desc', ''))
            entry['note_ts'] = eff_note_ts
            entry['first_seen'] = eff_note_ts if eff_note_ts > 0 else (UNKNOWN_TS_BASE - rank)

            if entry.get('name') in ('Unknown Game (Fetch Failed)', 'Unknown Game', None, ''):
                print(f"Retrying fetch for previously failed game {appid}...")
                steam = fetch_steam_data(appid)
                if steam:
                    keep = {k: entry.get(k) for k in
                            ('review_type', 'curator_desc', 'yt_link', 'review_rank',
                             'note_ts', 'first_seen', 'editorial_ts', 'editorial_hash',
                             'guid_rev', 'content_hash', 'fp_v', 'updated_ts')}
                    steam.update({k: v for k, v in keep.items() if v is not None})
                    steam['appid'] = appid
                    steam['store_ts'] = now_ts
                    steam['store_fail'] = 0
                    saved[appid] = steam
                time.sleep(1.5)
        else:
            print(f"Fetching NEW game {appid}...")
            steam = fetch_steam_data(appid)
            if not steam:
                print(f"WARNING: Could not fetch Steam data for {appid}. Saving basic info anyway!")
                steam = {
                    'appid': appid,
                    'name': 'Unknown Game (Fetch Failed)',
                    'description': '<p>Could not load details from Steam.</p>',
                    'short_desc': '',
                    'header_image': f"https://cdn.akamai.steamstatic.com/steam/apps/{appid}/header.jpg",
                    'screenshots': [],
                    'tags': [],
                    'developers': 'Unknown',
                    'publishers': 'Unknown',
                    'release_date': 'Unknown',
                    'price': 'See Steam',
                    'offer_type': 'other',
                }
            steam['appid'] = appid
            steam['review_type'] = r['review_type']
            steam['curator_desc'] = r['curator_desc']
            steam['yt_link'] = r['yt_link']
            steam['review_rank'] = rank
            steam['note_ts'] = note_ts
            steam['first_seen'] = sort_ts
            steam['store_ts'] = now_ts
            steam['store_fail'] = 0
            saved[appid] = steam
            new_count += 1
            time.sleep(1.5)

    cutoff = now_ts - STORE_REFRESH_DAYS * 86400
    stale = sorted(
        ((d.get('store_ts') or 0), appid)
        for appid, d in saved.items()
        if (d.get('store_ts') or 0) < cutoff
        and d.get('name') != 'Unknown Game (Fetch Failed)'
    )
    refreshed = 0
    failed = 0
    for _, appid in stale[:STORE_REFRESH_MAX]:
        steam = fetch_steam_data(appid)
        d = saved[appid]
        if steam:
            for k in STORE_FIELDS:
                d[k] = steam[k]
            d['store_ts'] = now_ts
            d['store_fail'] = 0
            refreshed += 1
        else:
            fails = (d.get('store_fail') or 0) + 1
            d['store_fail'] = fails
            back = STORE_DEAD_DAYS if fails >= STORE_FAIL_MAX else STORE_RETRY_DAYS
            d['store_ts'] = now_ts - (STORE_REFRESH_DAYS - back) * 86400
            failed += 1
        time.sleep(1.2)
    print(f"Store pages refreshed: {refreshed} (stale backlog: {max(0, len(stale) - STORE_REFRESH_MAX)})")
    if failed:
        print(f"Store refresh failures: {failed} (retry in {STORE_RETRY_DAYS}d, {STORE_DEAD_DAYS}d after {STORE_FAIL_MAX} fails)")
    if deferred:
        print(f"Editorial guards: {deferred} weak/empty values deferred (need {MISS_TOLERANCE} confirmations)")

    repaired = 0
    changed = 0
    editorial_changed = 0
    editorial_log = []
    for appid, d in saved.items():
        nts = d.get('note_ts') or note_date_ts(d.get('curator_desc', ''))
        rank = d.get('review_rank', 999999)
        target = nts if nts > 0 else (UNKNOWN_TS_BASE - rank)
        if abs((d.get('first_seen') or 0) - target) > 1:
            repaired += 1
        d['note_ts'] = nts
        d['first_seen'] = target
        d['offer_type'] = classify_offer(d.get('price', ''), '', d.get('curator_desc', ''))

        recipe_changed = (d.get('fp_v', 1) != FP_VERSION)
        cprev = d.get('content_hash')
        eprev = d.get('editorial_hash')
        cfp = content_fingerprint(d)
        efp = editorial_fingerprint(d)

        # GUID suffix is independent of the fingerprint recipe, so changing the
        # recipe can never make existing feed items look new to a reader.
        if not d.get('guid_rev'):
            d['guid_rev'] = (eprev or efp)[:8] or '1'

        if cprev is None:
            d['updated_ts'] = now_ts
        elif not recipe_changed and cprev != cfp:
            d['updated_ts'] = now_ts
            changed += 1

        if eprev is None:
            d['editorial_ts'] = int(d.get('updated_ts') or now_ts)
        elif not recipe_changed and eprev != efp:
            d['editorial_ts'] = now_ts
            d['guid_rev'] = efp[:8]
            editorial_changed += 1
            old = pre_editorial.get(appid)
            if old:
                fields = []
                if old[0] != (d.get('curator_desc') or ''): fields.append('note')
                if old[1] != (d.get('yt_link') or ''): fields.append('link')
                if old[2] != (d.get('review_type') or ''): fields.append('verdict')
                editorial_log.append(f"{appid}({','.join(fields) or '?'})")

        d['content_hash'] = cfp
        d['editorial_hash'] = efp
        d['fp_v'] = FP_VERSION
        if not d.get('updated_ts'):
            d['updated_ts'] = int(d.get('first_seen') or now_ts)
        if not d.get('editorial_ts'):
            d['editorial_ts'] = int(d.get('updated_ts') or now_ts)
        if not d.get('store_ts'):
            d['store_ts'] = int(d.get('updated_ts') or now_ts)

        with open(os.path.join(DATA_DIR, f"{appid}.json"), 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False)

    print(f"Added {new_count} new games. Total saved: {len(saved)}. Timestamps repaired: {repaired}")
    print(f"Content changed on {changed} pages (sitemap lastmod advanced).")
    print(f"Editorial changes: {editorial_changed} (these enter the RSS feed).")
    if editorial_log:
        print("Editorial audit: " + ", ".join(editorial_log[:15]) +
              (f" … +{len(editorial_log) - 15} more" if len(editorial_log) > 15 else ""))

    site_games = []
    for appid, d in saved.items():
        offer = d.get('offer_type') or classify_offer(d.get('price', ''), '', d.get('curator_desc', ''))
        name = d.get('name') or 'Unknown Game'
        canonical = f"{SITE_URL}/game_{appid}.html"
        seo_desc = clip(d.get('short_desc') or d.get('curator_desc') or SITE_DESC, 300)
        published_iso = iso_date(d.get('note_ts') or d.get('first_seen') or now_ts)
        updated_iso = iso_date(d.get('updated_ts') or now_ts)

        game_info = {
            'appid': appid,
            'name': name,
            'header_image': d.get('header_image'),
            'screenshots': d.get('screenshots', []),
            'tags': d.get('tags', []),
            'price': d.get('price', ''),
            'offer_type': offer,
            'short_desc': d.get('short_desc', ''),
            'description': d.get('description'),
            'developers': d.get('developers'),
            'publishers': d.get('publishers') or d.get('developers'),
            'release_date': d.get('release_date'),
            'review_type': d.get('review_type'),
            'curator_desc': d.get('curator_desc'),
            'yt_id': get_yt_id(d.get('yt_link')),
            'first_seen': d.get('first_seen', 0),
            'updated_ts': d.get('updated_ts') or d.get('first_seen', 0),
            'editorial_ts': d.get('editorial_ts') or d.get('updated_ts') or 0,
            'guid_rev': d.get('guid_rev') or '1',
            'has_date': 1 if (d.get('note_ts') or 0) > 0 else 0,
            'review_rank': d.get('review_rank', 999999),
            'canonical': canonical,
            'seo_desc': seo_desc,
            'published_iso': published_iso,
            'updated_iso': updated_iso,
            'offer_label': OFFER_LABELS.get(offer, 'See Steam'),
        }

        graph = [
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "All Reviews", "item": SITE_URL + "/"},
                    {"@type": "ListItem", "position": 2, "name": name, "item": canonical},
                ],
            },
            {
                "@type": "VideoGame",
                "name": name,
                "url": canonical,
                "image": d.get('header_image'),
                "description": seo_desc,
                "datePublished": published_iso,
                "genre": d.get('tags') or [],
                "author": {"@type": "Organization", "name": "GogetaSuperx", "url": CURATOR_URL},
            },
        ]
        if game_info['publishers'] and game_info['publishers'] != 'Unknown':
            graph[1]["publisher"] = {"@type": "Organization", "name": game_info['publishers']}

        game_jsonld = json_for_script({"@context": "https://schema.org", "@graph": graph})

        site_games.append(game_info)
        game_tpl.stream(game=game_info,
                        game_jsonld=game_jsonld,
                        verification=GOOGLE_SITE_VERIFICATION).dump(
            os.path.join(OUTPUT_DIR, f"game_{appid}.html"))

    site_games.sort(key=lambda g: (-(g.get('first_seen') or 0), g.get('review_rank', 999999)))

    tag_counter = Counter()
    for g in site_games:
        for t in (g.get('tags') or []):
            if t:
                tag_counter[t] += 1
    popular_tags = [t for t, _ in tag_counter.most_common(30)]
    print(f"Popular tags for filter bar: {popular_tags}")

    offer_counter = Counter(g.get('offer_type') or 'other' for g in site_games)
    print(f"Offer breakdown: {dict(offer_counter)}")

    index_graph = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "WebSite",
                "name": "GogetaSuperx Steam Games",
                "url": SITE_URL + "/",
                "description": SITE_DESC,
                "inLanguage": "en",
            },
            {
                "@type": "CollectionPage",
                "name": "GogetaSuperx Steam Games",
                "url": SITE_URL + "/",
                "description": SITE_DESC,
                "isPartOf": {"@type": "WebSite", "url": SITE_URL + "/"},
                "mainEntity": {
                    "@type": "ItemList",
                    "numberOfItems": len(site_games),
                    "itemListOrder": "https://schema.org/ItemListOrderDescending",
                    "itemListElement": [
                        {"@type": "ListItem", "position": i + 1,
                         "url": f"{SITE_URL}/game_{g['appid']}.html", "name": g['name']}
                        for i, g in enumerate(site_games[:25])
                    ],
                },
            },
        ],
    }

    card_payload = [{
        'i': g['appid'],
        'n': g['name'],
        'h': g['header_image'],
        't': (g.get('tags') or [])[:6],
        'p': g.get('price') or '',
        'o': g.get('offer_type') or 'other',
        'r': g.get('review_type') or 'Informational',
        'd': clip(g.get('curator_desc') or '', CARD_NOTE_CHARS),
        'rd': g.get('release_date') or '',
        'fs': int(g.get('first_seen') or 0),
        'et': int(g.get('editorial_ts') or 0),
        'hd': 1 if g.get('has_date') else 0,
    } for g in site_games]

    hero_image = site_games[0]['header_image'] if site_games else ''

    index_tpl.stream(
        games=site_games,
        games_json=json_for_script(card_payload),
        noscript_games=site_games[:NOSCRIPT_LINKS],
        tags=popular_tags,
        build_ts=now_ts,
        canonical=SITE_URL + "/",
        site_desc=SITE_DESC,
        game_count=len(site_games),
        hero_image=hero_image,
        index_jsonld=json_for_script(index_graph),
        verification=GOOGLE_SITE_VERIFICATION,
    ).dump(os.path.join(OUTPUT_DIR, "index.html"))

    generate_rss(site_games)
    generate_sitemap(site_games, now_ts)
    generate_robots()
    print(f"Site generation complete. Total games on site: {len(site_games)}")


if __name__ == "__main__":
    reviews = fetch_curator_reviews()
    build_site(reviews)
