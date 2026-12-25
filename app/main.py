#!/usr/bin/env python3
"""PID1: supervise Sub-Store (node bundle, internal port) only.
Public port = SERVER_PORT (Altare) or PORT or 3001. Everything else -> Sub-Store."""
import http.client, json, os, signal, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

PUBLIC_PORT = int(os.environ.get("SERVER_PORT") or os.environ.get("PORT") or 3001)
SUB_PORT = int(os.environ.get("SUB_STORE_INTERNAL_PORT", "13001"))
DATA_DIR = os.environ.get("DATA_DIR", "/data")
stop = threading.Event()

def log(*a): print("[combo]", *a, flush=True)

def prepare_data():
    global DATA_DIR
    try:
        os.makedirs(os.path.join(DATA_DIR, "sub-store"), exist_ok=True)
        with open(os.path.join(DATA_DIR, ".w"), "w") as f: f.write("1")
    except OSError as e:
        log("DATA_DIR not writable, fallback /tmp/data:", e)
        DATA_DIR = "/tmp/data"; os.environ["DATA_DIR"] = DATA_DIR
        os.makedirs(os.path.join(DATA_DIR, "sub-store"), exist_ok=True)
    # Sub-Store default data dir /opt/app/data -> persistent data folder
    link = "/opt/app/data"
    try:
        if os.path.islink(link) or not os.path.exists(link):
            if os.path.islink(link): os.unlink(link)
            os.symlink(os.path.join(DATA_DIR, "sub-store"), link)
    except OSError as e: log("data symlink skipped:", e)

def substore_env():
    env = dict(os.environ)
    env.update({
        "SUB_STORE_BACKEND_API_HOST": "127.0.0.1",
        "SUB_STORE_BACKEND_API_PORT": str(SUB_PORT),
        "SUB_STORE_BACKEND_MERGE": "true",
        "SUB_STORE_FRONTEND_PATH": os.environ.get("SUB_STORE_FRONTEND_PATH", "/opt/app/frontend"),
        "SUB_STORE_DATA_BASE_PATH": os.path.join(DATA_DIR, "sub-store"),
    })
    return env

def supervise():
    cmd = os.environ.get("SUB_STORE_CMD", "node /opt/app/sub-store.bundle.js").split()
    delay = 2
    while not stop.is_set():
        log("starting sub-store:", " ".join(cmd))
        p = subprocess.Popen(cmd, env=substore_env(), cwd="/opt/app" if os.path.isdir("/opt/app") else None)
        supervise.proc = p
        rc = p.wait()
        if stop.is_set(): break
        log(f"sub-store exited rc={rc}, restart in {delay}s")
        stop.wait(delay); delay = min(delay * 2, 60)
supervise.proc = None

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, fmt, *args): log(self.address_string(), fmt % args)
    def _send(self, code, body, ctype="application/json; charset=utf-8", headers=None):
        if isinstance(body, (dict, list)): body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str): body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        for k, v in (headers or {}).items(): self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD": self.wfile.write(body)
    NO_STORE = {"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"}
    def _proxy(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items()
                   if k.lower() not in ("host", "connection", "content-length")}
        headers["X-Forwarded-For"] = self.client_address[0]
        headers["X-Forwarded-Proto"] = "https"
        conn = http.client.HTTPConnection("127.0.0.1", SUB_PORT, timeout=120)
        try:
            conn.request(self.command, self.path, body=body, headers=headers)
            r = conn.getresponse(); data = r.read()
            self.send_response(r.status)
            for k, v in r.getheaders():
                if k.lower() not in ("connection", "transfer-encoding", "content-length"):
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD": self.wfile.write(data)
        except OSError as e:
            self._send(502, {"error": "sub-store unavailable", "detail": str(e)})
        finally: conn.close()
    def _route(self):
        self._proxy()
    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _route

def main():
    prepare_data()
    threading.Thread(target=supervise, daemon=True, name="substore").start()
    srv = ThreadingHTTPServer(("0.0.0.0", PUBLIC_PORT), Handler)
    def shutdown(*_):
        stop.set()
        if supervise.proc: supervise.proc.terminate()
        threading.Thread(target=srv.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, shutdown); signal.signal(signal.SIGINT, shutdown)
    log(f"listening :{PUBLIC_PORT}  /* -> sub-store :{SUB_PORT}, data={DATA_DIR}")
    srv.serve_forever()

if __name__ == "__main__":
    main()
