#!/usr/bin/env python3
"""签到: generic daily check-in framework. Stdlib only, zero token after deploy.

Config via env vars ONLY (never hardcode accounts/cookies in code or git):
  CHECKIN_TASKS  JSON array, e.g.
    [{"name":"example","url":"https://example.com/api/checkin","method":"POST",
      "cookie":"session=...","headers":{"Authorization":"Bearer ..."},
      "body":{},"success_contains":"ok","already_contains":"already",
      "hour":9,"minute":5}]
    Fields: name/url required; method default POST; cookie -> Cookie header;
    headers dict; body str, or dict/list (JSON-encoded); success_status
    (list, default any 2xx); success_contains / fail_contains /
    already_contains (body substring checks); hour/minute override global time.
    csrf_url: optional GET (same cookie) returning JSON; csrf_json_key
    (default "csrf") value sent as X-CSRF-Token on the main request.
  Single-task shortcut (if CHECKIN_TASKS unset):
    CHECKIN_NAME, CHECKIN_URL, CHECKIN_METHOD, CHECKIN_COOKIE,
    CHECKIN_HEADERS (JSON dict), CHECKIN_BODY
  CHECKIN_HOUR / CHECKIN_MINUTE   daily time, Asia/Shanghai (default 9:05)
  CHECKIN_TOKEN                   required for POST /checkin/api/run (manual
                                  trigger); unset = manual trigger disabled
  CHECKIN_PAGE_TOKEN              optional; if set, /checkin/ page + status
                                  API require ?token= or X-Token header
  CHECKIN_TIMEOUT (30s), CHECKIN_RETRIES (3 attempts per run),
  CHECKIN_RETRY_DELAY (10s, x attempt), CHECKIN_MAX_DAILY_ATTEMPTS (3),
  CHECKIN_RETRY_INTERVAL_MIN (60; failed task retried later same day)

History (JSON lines, no cookies/headers/full URLs) -> /data/checkin/history.jsonl
Status page /checkin/ shows name + host + last result only, never credentials.
"""
import html, json, os, threading, time
import urllib.request, urllib.error, urllib.parse
from datetime import datetime, timedelta, timezone
try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo(os.environ.get("TZ", "Asia/Shanghai"))
except Exception:
    TZ = timezone(timedelta(hours=8))

DATA_DIR = os.environ.get("DATA_DIR", "/data")
UA = "altare-combo-checkin/1.0"
_lock = threading.Lock()          # one run at a time (scheduler vs manual)
_running = threading.Event()

def log(*a): print("[checkin]", *a, flush=True)
def now(): return datetime.now(TZ)
def _dir(): return os.path.join(DATA_DIR, "checkin")
def _history_path(): return os.path.join(_dir(), "history.jsonl")
def _env_int(k, d):
    try: return int(os.environ.get(k, d))
    except ValueError: return d

def tasks():
    """Parse task config from env. Returns list of dicts (may be empty)."""
    raw = os.environ.get("CHECKIN_TASKS", "").strip()
    out = []
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict): data = [data]
            out = [t for t in data if isinstance(t, dict)]
        except Exception as e:
            log("CHECKIN_TASKS parse error:", e); return []
    elif os.environ.get("CHECKIN_URL"):
        t = {"name": os.environ.get("CHECKIN_NAME", "checkin"),
             "url": os.environ["CHECKIN_URL"],
             "method": os.environ.get("CHECKIN_METHOD", "POST")}
        if os.environ.get("CHECKIN_COOKIE"): t["cookie"] = os.environ["CHECKIN_COOKIE"]
        if os.environ.get("CHECKIN_HEADERS"):
            try: t["headers"] = json.loads(os.environ["CHECKIN_HEADERS"])
            except Exception as e: log("CHECKIN_HEADERS parse error:", e)
        if os.environ.get("CHECKIN_BODY"): t["body"] = os.environ["CHECKIN_BODY"]
        out = [t]
    valid = []
    for t in out:
        if t.get("name") and str(t.get("url", "")).startswith(("http://", "https://")):
            valid.append(t)
        else:
            log("skip invalid task (need name + http(s) url):", t.get("name"))
    return valid

def _host(url):
    try: return urllib.parse.urlsplit(url).netloc
    except Exception: return ""

def _attempt(t):
    """One HTTP attempt. Returns (ok, status_code_or_None, detail)."""
    headers = {"User-Agent": UA, "Accept": "application/json, text/plain, */*"}
    if isinstance(t.get("headers"), dict):
        headers.update({str(k): str(v) for k, v in t["headers"].items()})
    if t.get("cookie"): headers["Cookie"] = str(t["cookie"])
    body = t.get("body")
    data = None
    if body is not None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode()
            headers.setdefault("Content-Type", "application/json")
        else:
            data = str(body).encode()
    if t.get("csrf_url"):
        creq = urllib.request.Request(str(t["csrf_url"]), headers=dict(headers), method="GET")
        try:
            with urllib.request.urlopen(creq, timeout=_env_int("CHECKIN_TIMEOUT", 30)) as r:
                cdata = json.loads(r.read(65536).decode("utf-8", "replace"))
            token = cdata.get(str(t.get("csrf_json_key", "csrf")))
            if not token: return False, None, "csrf token missing in session response"
            headers["X-CSRF-Token"] = str(token)
        except Exception as e:
            return False, None, f"csrf fetch {type(e).__name__}: {e}"[:200]
    method = str(t.get("method", "POST")).upper()
    req = urllib.request.Request(t["url"], data=data, headers=headers, method=method)
    code, text = None, ""
    try:
        with urllib.request.urlopen(req, timeout=_env_int("CHECKIN_TIMEOUT", 30)) as r:
            code, text = r.status, r.read(65536).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:      # non-2xx still has a body to judge
        code, text = e.code, e.read(65536).decode("utf-8", "replace")
    except Exception as e:
        return False, None, f"{type(e).__name__}: {e}"[:200]
    snippet = " ".join(text.split())[:200]
    if t.get("already_contains") and str(t["already_contains"]) in text:
        return True, code, "already checked in: " + snippet
    if t.get("fail_contains") and str(t["fail_contains"]) in text:
        return False, code, "fail_contains matched: " + snippet
    want = t.get("success_status")
    code_ok = code in want if isinstance(want, list) and want else 200 <= (code or 0) < 300
    if not code_ok:
        return False, code, f"HTTP {code}: " + snippet
    if t.get("success_contains") and str(t["success_contains"]) not in text:
        return False, code, "success_contains not found: " + snippet
    return True, code, snippet or f"HTTP {code}"

def _record(rec):
    try:
        os.makedirs(_dir(), exist_ok=True)
        with open(_history_path(), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError as e:
        log("history write failed:", e)

def history(limit=200):
    try:
        with open(_history_path(), encoding="utf-8") as f:
            lines = f.readlines()[-limit:]
    except OSError:
        return []
    out = []
    for ln in lines:
        try: out.append(json.loads(ln))
        except Exception: pass
    return out

def run_task(t):
    """Run one task with retries, record result. Returns record dict."""
    retries = max(1, _env_int("CHECKIN_RETRIES", 3))
    delay = _env_int("CHECKIN_RETRY_DELAY", 10)
    ok, code, detail, tries = False, None, "", 0
    for i in range(1, retries + 1):
        tries = i
        ok, code, detail = _attempt(t)
        if ok: break
        if i < retries and delay > 0: time.sleep(delay * i)
    rec = {"ts": now().isoformat(), "day": now().strftime("%Y-%m-%d"),
           "name": t["name"], "host": _host(t["url"]), "ok": ok,
           "status": code, "tries": tries, "detail": detail}
    _record(rec)
    log(t["name"], "OK" if ok else "FAIL", code, detail[:120])
    return rec

def run_all(only=None):
    """Run all configured tasks (or one by name). Serialized; returns records."""
    if not _lock.acquire(blocking=False):
        log("run already in progress, skipped"); return []
    _running.set()
    try:
        ts = [t for t in tasks() if only is None or t["name"] == only]
        return [run_task(t) for t in ts]
    finally:
        _running.clear(); _lock.release()

def status():
    """Redacted status: name/host/last result. Never cookie/header/full URL."""
    hist = history()
    today = now().strftime("%Y-%m-%d")
    items = []
    for t in tasks():
        mine = [r for r in hist if r.get("name") == t["name"]]
        last = mine[-1] if mine else None
        items.append({
            "name": t["name"], "host": _host(t["url"]),
            "time": "%02d:%02d" % (_env_int("CHECKIN_HOUR", 9) if t.get("hour") is None else int(t["hour"]),
                                   _env_int("CHECKIN_MINUTE", 5) if t.get("minute") is None else int(t["minute"])),
            "today_ok": bool(last and last.get("day") == today and last.get("ok")),
            "attempts_today": sum(1 for r in mine if r.get("day") == today),
            "last": last,
        })
    return {"date": today, "now": now().isoformat(), "running": _running.is_set(),
            "configured": len(items), "tasks": items,
            "recent": hist[-30:][::-1]}

def _due(t, hist):
    """Due = past today's scheduled time, not yet ok, attempts/interval allow."""
    n = now()
    hour = _env_int("CHECKIN_HOUR", 9) if t.get("hour") is None else int(t["hour"])
    minute = _env_int("CHECKIN_MINUTE", 5) if t.get("minute") is None else int(t["minute"])
    if (n.hour, n.minute) < (hour, minute): return False
    today = n.strftime("%Y-%m-%d")
    mine = [r for r in hist if r.get("name") == t["name"] and r.get("day") == today]
    if any(r.get("ok") for r in mine): return False
    if len(mine) >= max(1, _env_int("CHECKIN_MAX_DAILY_ATTEMPTS", 3)): return False
    if mine:  # failed earlier today: wait before retrying
        try:
            last = datetime.fromisoformat(mine[-1]["ts"])
            if (n - last).total_seconds() < _env_int("CHECKIN_RETRY_INTERVAL_MIN", 60) * 60:
                return False
        except Exception: pass
    return True

def scheduler():
    while True:
        try:
            ts = tasks()
            if ts:
                hist = history()
                due = [t for t in ts if _due(t, hist)]
                for t in due: run_all(only=t["name"])
        except Exception as e:
            log("scheduler", e)
        time.sleep(60)

def start_scheduler():
    n = len(tasks())
    log(f"{n} task(s) configured, daily {_env_int('CHECKIN_HOUR', 9):02d}:{_env_int('CHECKIN_MINUTE', 5):02d} {TZ}")
    threading.Thread(target=scheduler, daemon=True, name="checkin-scheduler").start()

def page():
    s = status()
    if not s["tasks"]:
        body = ("<p>未配置签到任务。在 Altare Variables 里设置 <code>CHECKIN_TASKS</code>"
                "（JSON 数组，含 name/url/cookie/headers），重启后生效。"
                "凭据只放环境变量，不要写进代码或 git。</p>")
    else:
        rows = ""
        for t in s["tasks"]:
            last = t["last"]
            state = "✅ 今日已签" if t["today_ok"] else ("❌ 今日失败" if t["attempts_today"] else "⏳ 今日待签")
            last_txt = (f"{html.escape(last['ts'][:19].replace('T', ' '))} · "
                        f"{'成功' if last['ok'] else '失败'} · HTTP {last['status']}"
                        f"<br><small>{html.escape(last['detail'][:160])}</small>") if last else "暂无记录"
            rows += (f"<tr><td><b>{html.escape(t['name'])}</b><br><small>{html.escape(t['host'])}</small></td>"
                     f"<td>{t['time']}</td><td>{state}<br><small>今日尝试 {t['attempts_today']} 次</small></td>"
                     f"<td>{last_txt}</td></tr>")
        body = (f"<table><tr><th>任务</th><th>时间</th><th>状态</th><th>最近一次</th></tr>{rows}</table>"
                f"<p><small>手动触发:POST /checkin/api/run（需 CHECKIN_TOKEN，X-Token 头）"
                f" · API: /checkin/api/status.json</small></p>")
    return (f"<!doctype html><html lang=zh><meta charset=utf-8>"
            f"<meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>签到状态 {s['date']}</title><style>body{{font-family:system-ui;max-width:820px;"
            f"margin:auto;padding:20px;line-height:1.6;background:#0f1115;color:#e6e6e6}}"
            f"table{{width:100%;border-collapse:collapse}}th,td{{text-align:left;padding:10px 8px;"
            f"border-bottom:1px solid #2a2f3a;vertical-align:top}}small{{color:#888}}"
            f"code{{background:#1b1f28;padding:2px 6px;border-radius:4px}}</style>"
            f"<h1>✅ 签到状态 {s['date']}</h1>{body}")
