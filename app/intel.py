#!/usr/bin/env python3
"""情报站: collect AI news / GitHub hot / freebies, dedupe, classify, serve 早报. Stdlib only."""
import hashlib, html, json, os, re, sqlite3, threading, time
import urllib.request, urllib.parse, xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo(os.environ.get("TZ", "Asia/Shanghai"))
except Exception:
    TZ = timezone(timedelta(hours=8))

DATA_DIR = os.environ.get("DATA_DIR", "/data")
DB = os.path.join(DATA_DIR, "intel", "intel.db")
UA = {"User-Agent": "altare-combo-intel/1.0"}
CATS = {"ai": "🤖 AI 新闻", "github": "⭐ GitHub 热门", "free": "🎁 免费/限免福利"}
FREE_KW = ("free", "免费", "限免", "白嫖", "credits", "额度", "trial", "giveaway", "0元", "open source")
AI_KW = ("ai", "llm", "gpt", "claude", "gemini", "model", "agent", "openai", "anthropic", "人工智能", "大模型")

def log(*a): print("[intel]", *a, flush=True)
def now(): return datetime.now(TZ)

def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

def db():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB)
    c.execute("""CREATE TABLE IF NOT EXISTS items(
        id TEXT PRIMARY KEY, cat TEXT, title TEXT, url TEXT, source TEXT,
        summary TEXT, score REAL DEFAULT 0, seen_at TEXT, day TEXT)""")
    c.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
    cols=[r[1] for r in c.execute("PRAGMA table_info(items)")]
    if "title_zh" not in cols: c.execute("ALTER TABLE items ADD COLUMN title_zh TEXT DEFAULT ''")
    if "summary_zh" not in cols: c.execute("ALTER TABLE items ADD COLUMN summary_zh TEXT DEFAULT ''")
    return c

def norm_url(u):
    p = urllib.parse.urlsplit(u.strip())
    q = [(k, v) for k, v in urllib.parse.parse_qsl(p.query) if not k.startswith("utm_")]
    return urllib.parse.urlunsplit((p.scheme, p.netloc.lower(), p.path.rstrip("/"), urllib.parse.urlencode(q), ""))

def is_zh(t):
    zh=sum(1 for ch in t if '\u4e00'<=ch<='\u9fff')
    return zh>=max(2,len(t)*0.2)

def translate(text):
    """Google 免费非官方接口 (沉浸式翻译同款思路), 失败返回 ''"""
    if not text or is_zh(text): return ""
    try:
        q=urllib.parse.urlencode({"client":"gtx","sl":"auto","tl":"zh-CN","dt":"t","q":text[:500]})
        d=json.loads(fetch("https://translate.googleapis.com/translate_a/single?"+q,timeout=10))
        out="".join(seg[0] for seg in d[0] if seg and seg[0])
        return out.strip() if out.strip() and out.strip()!=text.strip() else ""
    except Exception as e:
        log("translate",e); return ""

def backfill_translate(limit=100):
    c=db(); n=0
    rows=c.execute("SELECT id,title,summary,title_zh,summary_zh FROM items WHERE (title_zh IS NULL OR title_zh='') OR (summary IS NOT NULL AND summary!='' AND (summary_zh IS NULL OR summary_zh='')) ORDER BY seen_at DESC LIMIT ?",(limit,)).fetchall()
    for i,t,summ,tzh,szh in rows:
        if not tzh:
            zh=translate(t)
            if zh: c.execute("UPDATE items SET title_zh=? WHERE id=?",(zh,i)); n+=1
            time.sleep(0.2)
        if summ and not szh:
            zh=translate(summ[:500])
            if zh: c.execute("UPDATE items SET summary_zh=? WHERE id=?",(zh,i)); n+=1
            time.sleep(0.2)
    c.commit(); c.close()
    if n: log("translated",n)
    return n

def classify(title, default):
    t = title.lower()
    if any(k in t for k in FREE_KW): return "free"
    if default: return default
    return "ai" if any(k in t for k in AI_KW) else "ai"

def add(c, cat, title, url, source, summary="", score=0):
    title, url = title.strip(), norm_url(url)
    if not title or not url.startswith("http"): return 0
    i = hashlib.sha1(url.encode()).hexdigest()[:16]
    summ=re.sub(r"<[^>]+>", "", summary).strip()[:500]
    cur = c.execute("INSERT OR IGNORE INTO items(id,cat,title,url,source,summary,score,seen_at,day,title_zh,summary_zh) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (i, classify(title, cat), title[:300], url, source, summ,
         score, now().isoformat(), now().strftime("%Y-%m-%d"), translate(title[:300]), translate(summ)))
    return cur.rowcount

def src_hn(c):
    n = 0
    for q in ("AI", "LLM", "free API"):
        try:
            since = int(time.time()) - 48 * 3600
            d = json.loads(fetch("https://hn.algolia.com/api/v1/search_by_date?tags=story&hitsPerPage=20"
                                 f"&numericFilters=created_at_i>{since},points>10&query="
                                 + urllib.parse.quote(q)))
            for h in d.get("hits", []):
                if h.get("url"):
                    n += add(c, "ai", h["title"], h["url"], "Hacker News", score=h.get("points", 0))
        except Exception as e: log("hn", q, e)
    return n

def src_github(c):
    since = (now() - timedelta(days=7)).strftime("%Y-%m-%d")
    q = urllib.parse.quote(f"created:>{since} stars:>100")
    try:
        d = json.loads(fetch(f"https://api.github.com/search/repositories?q={q}&sort=stars&order=desc&per_page=25"))
        return sum(add(c, "github", f"{r['full_name']} ⭐{r['stargazers_count']}", r["html_url"],
                       "GitHub", r.get("description") or "", r["stargazers_count"])
                   for r in d.get("items", []))
    except Exception as e:
        log("github", e); return 0

DEFAULT_FEEDS = [
    ("ai", "https://hnrss.org/frontpage?points=100"),
    ("ai", "https://www.technologyreview.com/feed/"),
    ("free", "https://hnrss.org/newest?q=free+credits+OR+free+tier&points=20"),
]

def src_rss(c):
    feeds = DEFAULT_FEEDS
    if os.environ.get("INTEL_FEEDS"):  # JSON: [["ai","https://..."],...]
        try: feeds = [tuple(x) for x in json.loads(os.environ["INTEL_FEEDS"])]
        except Exception as e: log("INTEL_FEEDS parse", e)
    n = 0
    for cat, url in feeds:
        try:
            root = ET.fromstring(fetch(url))
            for it in root.iter("item"):
                g = lambda t: (it.findtext(t) or "").strip()
                n += add(c, cat, g("title"), g("link"), urllib.parse.urlsplit(url).netloc, g("description"))
            for it in root.iter("{http://www.w3.org/2005/Atom}entry"):
                link = it.find("{http://www.w3.org/2005/Atom}link")
                n += add(c, cat, it.findtext("{http://www.w3.org/2005/Atom}title") or "",
                         link.get("href", "") if link is not None else "", urllib.parse.urlsplit(url).netloc)
        except Exception as e: log("rss", url, e)
    return n

def collect():
    c = db(); total = 0
    for fn in (src_hn, src_github, src_rss):
        try: total += fn(c)
        except Exception as e: log(fn.__name__, e)
    c.execute("INSERT OR REPLACE INTO meta VALUES ('last_collect',?)", (now().isoformat(),))
    c.execute("DELETE FROM items WHERE day < date('now','-14 day')")
    c.commit(); c.close()
    try: backfill_translate(50)
    except Exception as e: log("backfill",e)
    log("collect done, new items:", total)
    if total: push_telegram()
    return total

def items(day=None, cat=None, limit=200):
    c = db(); c.row_factory = sqlite3.Row
    q, args = "SELECT * FROM items WHERE day=?", [day or now().strftime("%Y-%m-%d")]
    if cat: q += " AND cat=?"; args.append(cat)
    rows = [dict(r) for r in c.execute(q + " ORDER BY score DESC, seen_at DESC LIMIT ?", args + [limit])]
    if not rows:  # 早报未生成时回退最近一天
        r = c.execute("SELECT MAX(day) d FROM items").fetchone()
        if r and r["d"] and r["d"] != args[0]:
            return items(r["d"], cat, limit)
    c.close(); return rows

def report():
    rows, day = items(), now().strftime("%Y-%m-%d")
    if rows: day = rows[0]["day"]
    out = {"date": day, "generated_at": now().isoformat(), "categories": {}}
    for cat, label in CATS.items():
        out["categories"][cat] = {"label": label, "items": [r for r in rows if r["cat"] == cat][:20]}
    return out

def push_telegram():
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (tok and chat): return
    r, lines = report(), [f"📰 情报早报 {report()['date']}"]
    for cat in CATS.values(): pass
    for v in r["categories"].values():
        lines.append("\n" + v["label"])
        lines += [f"• {i.get('title_zh') or i['title']}\n{i['url']}" for i in v["items"][:5]]
    try:
        data = urllib.parse.urlencode({"chat_id": chat, "text": "\n".join(lines)[:4000]}).encode()
        urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data, timeout=15)
    except Exception as e: log("telegram", e)

def page():
    r = report()
    sec = ""
    for v in r["categories"].values():
        def li(i):
            zh=i.get("title_zh") or ""
            main=zh or i["title"]
            orig=f'<div class=orig>{html.escape(i["title"])}</div>' if zh else ""
            szh=i.get("summary_zh") or ""
            summ=""
            if szh: summ=f'<p>{html.escape(szh[:200])}</p>'
            if i["summary"]: summ+=f'<div class=orig>{html.escape(i["summary"][:160])}</div>' if szh else f'<p>{html.escape(i["summary"][:160])}</p>' 
            return (f'<li><a href="{html.escape(i["url"])}" target="_blank" rel="noopener">'
                    f'{html.escape(main)}</a> <small>{html.escape(i["source"])}</small>{orig}{summ}</li>')
        lis = "".join(li(i) for i in v["items"]) or "<li>暂无</li>"
        sec += f"<h2>{v['label']}</h2><ul>{lis}</ul>"
    return (f"<!doctype html><html lang=zh><meta charset=utf-8>"
            f"<meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>情报早报 {r['date']}</title><style>body{{font-family:system-ui;max-width:820px;"
            f"margin:auto;padding:20px;line-height:1.6;background:#0f1115;color:#e6e6e6}}a{{color:#7cc4ff}}"
            f"small{{color:#888}}p{{color:#aaa;margin:2px 0 10px}}.orig{{color:#777;font-size:.85em;margin:1px 0 6px}}</style>"
            f"<h1>📰 情报早报 {r['date']}</h1>{sec}<footer><small>API: /intel/api/today.json</small></footer>")

def scheduler():
    hour = int(os.environ.get("INTEL_HOUR", "8"))
    while True:
        try:
            c = db(); row = c.execute("SELECT v FROM meta WHERE k='last_collect'").fetchone(); c.close()
            stale = not row or (now() - datetime.fromisoformat(row[0])).total_seconds() > 20 * 3600
            if stale or now().hour == hour and (not row or row[0][:10] != now().strftime("%Y-%m-%d")):
                collect()
        except Exception as e: log("scheduler", e)
        time.sleep(600)

def start_scheduler():
    threading.Thread(target=lambda: backfill_translate(100), daemon=True, name="intel-translate").start()
    threading.Thread(target=scheduler, daemon=True, name="intel-scheduler").start()
