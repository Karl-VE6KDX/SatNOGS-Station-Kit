#!/usr/bin/env python3
"""SatNOGS station dashboard and settings page.

A small web page on the station Pi:
  Dashboard: station health, upcoming passes, latest grade, grade history,
             signal % per satellite. Open to anyone on your home network.
  Settings:  change the station's SatNOGS settings and apply them (the same
             apply step as Exit in satnogs-setup). Log in with the Pi's own
             SSH user name and password (a user in the sudo group).

  Install / update:  sudo python3 satnogs-dash.py --install
  Remove:            sudo python3 /usr/local/sbin/satnogs-dash --uninstall
  Page:              http://<pi-address>:8080

Safety: tokens are never sent to the browser, only replaced; only known
settings keys can be changed and every value is checked; the old config.yml is
saved before each change (last 10 kept, Undo restores the newest); applying is
refused while an observation is running or about to start; the Settings page
only accepts requests from itself. Keep it on your home network: never forward
port 8080 on your router. Python standard library only.
"""
import calendar, json, os, re, shutil, subprocess, sys, threading, time, urllib.error, urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from statistics import median

PORT = int(os.environ.get("DASH_PORT", "8080"))
BIND = os.environ.get("DASH_BIND", "0.0.0.0")
BIND_ROOT = os.environ.get("DASH_BINDMOUNTS", "/var/lib/docker-bindmounts")
CONF = BIND_ROOT + "/ansible_ansible/etc/ansible/host_vars/ansible/config.yml"
GRADES = BIND_ROOT + "/satnogs_satnogs-client/opt/satnogs-non-free/grades"
STATE = os.environ.get("DASH_STATE", "/var/lib/satnogs-dash")
API = "https://network.satnogs.org/api"
UA = {"User-Agent": "satnogs-dash/1 (station dashboard)"}

lock = threading.Lock()
cache = {}          # key -> (time, value)
obs_cache = {}      # obs id -> observation details from the SatNOGS API


net = {"ok_at": None, "error": None, "error_at": None, "backoff_until": 0}


def cached(key, ttl, fn):
    """Return a cached value; refresh it after ttl seconds. If a refresh fails,
    keep showing the last good value, but record the failure so the page can say
    the data is out of date (and retry after ttl, not on every request)."""
    with lock:
        hit = cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    try:
        val = fn()
    except Exception as e:
        with lock:
            net["error"], net["error_at"] = str(e)[:200], time.time()
        val = hit[1] if hit else {"error": str(e)[:200]}
    with lock:
        cache[key] = (time.time(), val)
    return val


def run(cmd, timeout=10):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return ""


def fetch_json(url, timeout=15, fresh=False):
    """GET from SatNOGS Network. Shares one polite budget across the dashboard:
    after a 429 (too many requests) it stops asking until SatNOGS says it may."""
    if time.time() < net["backoff_until"]:
        raise RuntimeError("SatNOGS asked us to slow down; next try %s" %
                           time.strftime("%H:%M", time.localtime(net["backoff_until"])))
    hdrs = dict(UA)
    if fresh:
        # SatNOGS answers carry cache-control max-age=3600, so a CDN can hand back an
        # hour-old copy. For live data (station status, upcoming passes) ask for a
        # fresh one: a per-minute marker in the address plus no-cache headers.
        url += ("&" if "?" in url else "?") + "_t=%d" % (time.time() // 60)
        hdrs.update({"Cache-Control": "no-cache", "Pragma": "no-cache"})
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=hdrs), timeout=timeout) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 429:
            try:
                wait = int(e.headers.get("Retry-After", "600"))
            except ValueError:
                wait = 600
            net["backoff_until"] = time.time() + min(max(wait, 60), 3600)
            raise RuntimeError("SatNOGS rate limit (HTTP 429)")
        raise RuntimeError("SatNOGS HTTP %d" % e.code)
    with lock:
        net["ok_at"], net["error"] = time.time(), None
    return data


def station_id():
    try:
        with open(CONF) as f:
            for line in f:
                m = re.match(r"\s*satnogs_station_id\s*:\s*['\"]?(\d+)", line)
                if m:
                    return m.group(1)
    except OSError:
        pass
    return None


# ---------- health ----------
THROTTLE_BITS = {0: "under-voltage now", 1: "frequency capped now", 2: "throttled now",
                 3: "soft temperature limit now", 16: "under-voltage since boot",
                 17: "frequency capped since boot", 18: "throttled since boot",
                 19: "soft temperature limit since boot"}


def health():
    h = {}
    try:
        h["temp_c"] = round(int(open("/sys/class/thermal/thermal_zone0/temp").read()) / 1000, 1)
    except Exception:
        h["temp_c"] = None
    out = run(["vcgencmd", "get_throttled"])
    m = re.search(r"0x([0-9a-fA-F]+)", out)
    if m:
        v = int(m.group(1), 16)
        h["throttled"] = "0x%x" % v
        h["throttle_flags"] = [t for b, t in THROTTLE_BITS.items() if v & (1 << b)]
    du = shutil.disk_usage("/")
    h["disk_free_gb"] = round(du.free / 1e9, 1)
    h["disk_used_pct"] = round(100 * du.used / du.total)
    try:
        h["load"] = float(open("/proc/loadavg").read().split()[0])
        h["uptime_s"] = int(float(open("/proc/uptime").read().split()[0]))
        mem = dict(l.split(":", 1) for l in open("/proc/meminfo"))
        tot, avail = int(mem["MemTotal"].split()[0]), int(mem["MemAvailable"].split()[0])
        h["mem_used_pct"] = round(100 * (tot - avail) / tot)
        h["model"] = open("/proc/device-tree/model").read().strip("\x00\n")
    except Exception:
        pass
    cont = []
    for line in run(["docker", "ps", "-a", "--format", "{{.Names}}|{{.Status}}|{{.Image}}"]).splitlines():
        p = line.split("|")
        if len(p) == 3:
            cont.append({"name": p[0], "status": p[1], "image": p[2]})
    h["containers"] = cont
    st = run(["docker", "inspect", "-f", "{{.State.Status}} {{.RestartCount}}", "satnogs_satnogs-client"]).split()
    h["client"] = {"state": st[0], "restarts": int(st[1])} if len(st) == 2 else None
    return h


# ---------- SatNOGS Network ----------
def upcoming(sid):
    data = fetch_json(f"{API}/observations/?ground_station={sid}&status=future&format=json", fresh=True)
    keep = ("id", "start", "end", "tle0", "norad_cat_id", "max_altitude", "transmitter_mode",
            "transmitter_description")
    out = []
    for o in data:
        p = {k: o.get(k) for k in keep}
        p["sat"], p["max_altitude"] = sat_name(o), deg(o.get("max_altitude"))
        out.append(p)
    return sorted(out, key=lambda o: o["start"] or "")


def station_info(sid):
    d = fetch_json(f"{API}/stations/?id={sid}&format=json", fresh=True)
    d = d[0] if d else {}
    return {k: d.get(k) for k in ("id", "name", "status", "last_seen", "client_version",
                                  "is_connected", "is_available", "testing")}


def load_obs_cache():
    try:
        obs_cache.update(json.load(open(STATE + "/obs-cache.json")))
    except Exception:
        pass


def save_obs_cache():
    try:
        os.makedirs(STATE, exist_ok=True)
        tmp = STATE + "/obs-cache.json.tmp"
        json.dump(obs_cache, open(tmp, "w"))
        os.replace(tmp, STATE + "/obs-cache.json")
    except Exception:
        pass


last_lookup = [0.0]


def obs_details(ids, budget=5):
    """Fill in satellite, mode and timing for graded observations (a few per request)."""
    if time.time() - last_lookup[0] < 60:
        return
    last_lookup[0] = time.time()
    changed = False
    for oid in ids:
        if str(oid) in obs_cache or budget <= 0:
            continue
        budget -= 1
        try:
            o = fetch_json(f"{API}/observations/{oid}/?format=json")
            obs_cache[str(oid)] = {k: o.get(k) for k in
                                   ("tle0", "norad_cat_id", "start", "end", "max_altitude",
                                    "transmitter_mode", "status")}
            changed = True
        except Exception:
            break  # network trouble: try again on the next refresh
    if changed:
        save_obs_cache()


# ---------- grades ----------
def read_grades(limit=200):
    files = []
    for d in (GRADES, GRADES + "/sent"):
        try:
            files += [os.path.join(d, f) for f in os.listdir(d) if f.endswith(".json")]
        except OSError:
            pass
    if not files and not os.path.isdir(GRADES):
        return None  # grader not installed on this station
    files.sort(key=os.path.getmtime, reverse=True)
    out, seen = [], set()
    for f in files:
        try:
            g = json.load(open(f))
        except Exception:
            continue
        if g.get("obs_id") in seen:
            continue
        seen.add(g.get("obs_id"))
        out.append(g)
        if len(out) >= limit:
            break
    return out


# Satellite names as SatNOGS DB has them (e.g. "HOD-HOD"), looked up once per
# satellite and refreshed weekly. Until looked up, the tracking-data name is used.
DB_API = "https://db.satnogs.org/api"
sat_names = {}          # norad id (str) -> [name, fetched_at]
last_name_lookup = [0.0]


def load_sat_names():
    try:
        sat_names.update(json.load(open(STATE + "/sat-names.json")))
    except Exception:
        pass


def resolve_names(norads, budget=5):
    if time.time() - last_name_lookup[0] < 60:
        return
    last_name_lookup[0] = time.time()
    changed = False
    for n in norads:
        n = str(n)
        hit = sat_names.get(n)
        if (hit and time.time() - hit[1] < 7 * 86400) or budget <= 0 or not n.isdigit():
            continue
        budget -= 1
        try:
            d = fetch_json(f"{DB_API}/satellites/?norad_cat_id={n}&format=json")
            name = (d[0].get("name") or "").strip() if d else ""
            sat_names[n] = [name, time.time()]
            changed = True
        except Exception:
            break
    if changed:
        try:
            os.makedirs(STATE, exist_ok=True)
            tmp = STATE + "/sat-names.json.tmp"
            json.dump(sat_names, open(tmp, "w"))
            os.replace(tmp, STATE + "/sat-names.json")
        except Exception:
            pass


def sat_name(o):
    hit = sat_names.get(str(o.get("norad_cat_id") or ""))
    if hit and hit[0]:
        return hit[0]
    n = (o.get("tle0") or "").strip()
    n = re.sub(r"^0\s+", "", n)          # TLE line-0 names start with "0 "
    if n:
        return n
    return ("NORAD %s" % o["norad_cat_id"]) if o.get("norad_cat_id") else None


def deg(v):
    try:
        return round(float(v))
    except (TypeError, ValueError):
        return None


def iso_s(t):
    return calendar.timegm(time.strptime(t[:19], "%Y-%m-%dT%H:%M:%S")) if t else None


def enrich(g):
    o = obs_cache.get(str(g.get("obs_id")), {})
    ch = g.get("checks", {}) or {}
    dur = None
    if o.get("start") and o.get("end"):
        dur = iso_s(o["end"]) - iso_s(o["start"])
    # waterfall rows -> fraction of the pass (time runs bottom to top, plot y 10..1590)
    pos = lambda y: max(0.0, min(1.0, (1590 - y) / 1580))
    packets = [round(pos(p[0]), 4) for p in ch.get("both", []) if p]
    bursts = [round(pos(b[0]), 4) for b in ch.get("wide_bursts", []) if b]
    note = ""
    if dur and len(bursts) >= 3:
        secs = sorted(b * dur for b in bursts)
        gaps = [b - a for a, b in zip(secs, secs[1:])]
        if gaps and 14 <= median(gaps) <= 20:
            note = "Bursts every ~%.0f s: likely a local 433 MHz sensor" % median(gaps)
    return {"obs_id": g.get("obs_id"), "url": g.get("url"), "verdict": g.get("verdict"),
            "confidence": g.get("confidence"), "graded_at": g.get("graded_at"),
            "sat": sat_name(o), "mode": o.get("transmitter_mode"), "max_alt": deg(o.get("max_altitude")),
            "start": o.get("start"), "duration_s": dur, "packets": packets, "bursts": bursts,
            "note": note}


def status():
    sid = station_id()
    grades = read_grades()
    if grades:
        obs_details([g.get("obs_id") for g in grades[:100] if g.get("obs_id")])
    ups = cached("upcoming", 900, lambda: upcoming(sid)) if sid else []
    if isinstance(ups, list):
        norads = [p.get("norad_cat_id") for p in ups]
        norads += [obs_cache.get(str(g.get("obs_id")), {}).get("norad_cat_id") for g in (grades or [])[:100]]
        resolve_names(list(dict.fromkeys(n for n in norads if n)))
        ups = [dict(p, sat=sat_name(p)) for p in ups]
    return {
        "now": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "station_id": sid,
        "station": cached("station", 60, lambda: station_info(sid)) if sid else None,
        "health": cached("health", 20, health),
        "upcoming": ups,
        "grades": [enrich(g) for g in grades] if grades is not None else None,
        "network": {"ok_at": net["ok_at"], "error": net["error"], "error_at": net["error_at"]},
    }


# ---------- web ----------
# ---------- settings: login with the Pi's own password ----------
import ctypes, grp, hmac, secrets

SESSION_MIN = 30
sessions = {}       # token -> (user, expires)
fails = {}          # client ip -> [count, locked_until]
SHADOW = os.environ.get("DASH_SHADOW", "/etc/shadow")
ADMIN_GROUP = os.environ.get("DASH_GROUP", "sudo")


def _crypt(pw, salt):
    try:
        lib = ctypes.CDLL("libcrypt.so.1")
    except OSError:
        lib = ctypes.CDLL("libcrypt.so.2")
    lib.crypt.restype = ctypes.c_char_p
    lib.crypt.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    r = lib.crypt(pw.encode(), salt.encode())
    return r.decode() if r else ""


def check_password(user, pw):
    """True if pw is user's login password and user may use sudo (like the pi account)."""
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user or "") or not pw:
        return False
    try:
        if user not in grp.getgrnam(ADMIN_GROUP).gr_mem:
            return False
    except KeyError:
        return False
    try:
        for line in open(SHADOW):
            p = line.split(":")
            if p[0] == user:
                h = p[1]
                if not h or h[0] in "!*":
                    return False
                return hmac.compare_digest(_crypt(pw, h), h)
    except OSError:
        pass
    return False


def new_session(user):
    tok = secrets.token_urlsafe(32)
    with lock:
        now = time.time()
        for t in [t for t, (_, e) in sessions.items() if e < now]:
            del sessions[t]
        sessions[tok] = (user, now + SESSION_MIN * 60)
    return tok


def session_user(cookie_header):
    m = re.search(r"(?:^|;\s*)sdsess=([A-Za-z0-9_-]+)", cookie_header or "")
    if not m:
        return None
    with lock:
        s = sessions.get(m.group(1))
        if not s or s[1] < time.time():
            return None
        sessions[m.group(1)] = (s[0], time.time() + SESSION_MIN * 60)   # sliding expiry
        return s[0]


# ---------- settings: config.yml ----------
# Only keys seen on working SatNOGS stations are editable here. Anything else in
# config.yml is kept exactly as it is.
FIELDS = [
    # key, label, kind, group, help
    ("satnogs_station_id", "Station ID", "int", "Station", "Number from your station page on network.satnogs.org"),
    ("satnogs_station_lat", "Latitude", "num", "Station", "Decimal degrees, north +"),
    ("satnogs_station_lon", "Longitude", "num", "Station", "Decimal degrees, east +"),
    ("satnogs_station_elev", "Elevation (m)", "num", "Station", "Metres above sea level"),
    ("satnogs_api_token", "Network API token", "token", "Station", "network.satnogs.org: avatar, Dashboard, API key"),
    ("satnogs_soapy_rx_device", "SDR device", "device", "Radio", "e.g. driver=rtlsdr"),
    ("satnogs_rx_samp_rate", "Sample rate", "rate", "Radio", "e.g. 2.048e6 (1.024e6 on a Pi 3 with RTL-SDR)"),
    ("satnogs_antenna", "Antenna port", "word", "Radio", "e.g. RX for RTL-SDR"),
    ("satnogs_rf_gain", "Gain", "num", "Radio", "e.g. 32.8"),
    ("satnogs_rot_enabled", "Rotator in use", "bool", "Rotator", "Off for a fixed antenna"),
    ("hamlib_utils_rot_enabled", "Start the rotator helper (rotctld)", "bool", "Rotator", "Normally the same as above"),
    ("satnogs_rot_model", "Rotator model", "rotmodel", "Rotator", "e.g. ROT_MODEL_NETROTCTL"),
    ("satnogs_rot_port", "Rotator port", "port", "Rotator", "e.g. 192.168.0.100:4533 or /dev/ttyUSB0"),
    ("satnogs_rot_flip", "Flip (for 180° elevation rotators)", "bool", "Rotator", ""),
    ("hamlib_utils_rot_opts", "rotctld options", "opts", "Rotator", "e.g. -m 2 -r 192.168.0.100:4533"),
    ("satnogs_artifacts_enabled", "Upload artifacts (raw waterfall data)", "bool", "Artifacts", "Needs the SatNOGS DB token"),
    ("satnogs_artifacts_api_token", "SatNOGS DB API token", "token", "Artifacts", "db.satnogs.org: avatar, Settings, API Token"),
    ("satnogs_keep_artifacts", "Keep artifact files on the station", "bool", "Artifacts", ""),
]
KINDS = {f[0]: f[2] for f in FIELDS}
PATTERNS = {
    "int": r"\d{1,6}", "num": r"-?\d+(\.\d+)?", "rate": r"\d+(\.\d+)?([eE]\d+)?",
    "token": r"[0-9a-fA-F]{40}", "device": r"[A-Za-z0-9_=,.:/ -]{1,120}",
    "word": r"[A-Za-z0-9_. -]{1,40}", "rotmodel": r"ROT_MODEL_[A-Z0-9_]+|\d{1,6}",
    "port": r"[A-Za-z0-9_.:/-]{1,120}", "opts": r"[A-Za-z0-9_.:/= -]{1,200}",
}
RANGES = {"satnogs_station_lat": (-90, 90), "satnogs_station_lon": (-180, 180),
          "satnogs_station_elev": (-500, 9000)}


def yaml_value(raw):
    raw = raw.strip()
    if raw[:1] == "'" and raw[-1:] == "'" and len(raw) >= 2:
        return raw[1:-1].replace("''", "'")
    if raw[:1] == '"' and raw[-1:] == '"' and len(raw) >= 2:
        return raw[1:-1]
    return raw.split(" #", 1)[0].strip()


def read_config():
    vals, lines = {}, []
    try:
        lines = open(CONF).read().splitlines()
    except OSError:
        pass
    for l in lines:
        m = re.match(r"([a-z0-9_]+)\s*:\s*(.*)$", l)
        if m:
            vals[m.group(1)] = yaml_value(m.group(2))
    return vals, lines


def as_bool(v):
    return str(v).strip().lower() in ("true", "yes", "on", "1")


def validate(changes):
    """changes: {key: value or None (= remove)}. Returns (clean, errors)."""
    clean, errors = {}, {}
    for k, v in changes.items():
        kind = KINDS.get(k)
        if not kind:
            errors[k] = "not editable here"
            continue
        if kind == "bool":
            clean[k] = "true" if (v is True or as_bool(v)) else "false"
            continue
        if v is None or str(v).strip() == "":
            if k in ("satnogs_station_id", "satnogs_station_lat", "satnogs_station_lon",
                     "satnogs_station_elev", "satnogs_soapy_rx_device", "satnogs_rx_samp_rate"):
                errors[k] = "needed"
            else:
                clean[k] = None
            continue
        v = str(v).strip()
        if not re.fullmatch(PATTERNS[kind], v):
            errors[k] = "invalid value"
            continue
        if k in RANGES and not (RANGES[k][0] <= float(v) <= RANGES[k][1]):
            errors[k] = "out of range"
            continue
        clean[k] = v
    return clean, errors


def write_config(clean):
    _, lines = read_config()
    out, done = [], set()
    for l in lines:
        m = re.match(r"([a-z0-9_]+)\s*:", l)
        k = m.group(1) if m else None
        if k in clean:
            done.add(k)
            if clean[k] is None:
                continue
            l = "%s: %s" % (k, fmt(k, clean[k]))
        out.append(l)
    for k, v in clean.items():
        if k not in done and v is not None:
            out.append("%s: %s" % (k, fmt(k, v)))
    d = os.path.dirname(CONF)
    os.makedirs(STATE + "/backups", exist_ok=True)
    if os.path.exists(CONF):
        bk = STATE + "/backups/config-%s.yml" % time.strftime("%Y%m%d-%H%M%S")
        shutil.copy2(CONF, bk)
        os.chmod(bk, 0o600)
        old = sorted(os.listdir(STATE + "/backups"))
        for f in old[:-10]:                                   # keep the last 10
            os.remove(os.path.join(STATE + "/backups", f))
    tmp = os.path.join(d, ".config.yml.dash")
    with open(tmp, "w") as f:
        f.write("\n".join(out) + "\n")
    try:
        os.chown(tmp, 500, 500)
    except (PermissionError, OSError):
        pass
    os.chmod(tmp, 0o640)
    os.replace(tmp, CONF)


def fmt(k, v):
    if KINDS.get(k) == "bool":
        return v
    return "'" + str(v).replace("'", "''") + "'"


def backups():
    try:
        return sorted(os.listdir(STATE + "/backups"), reverse=True)
    except OSError:
        return []


def settings_view():
    vals, _ = read_config()
    fields = []
    for k, label, kind, group, hlp in FIELDS:
        f = {"key": k, "label": label, "kind": kind, "group": group, "help": hlp}
        if kind == "token":
            f["set"] = bool(vals.get(k))            # never send the token itself
        elif kind == "bool":
            f["value"] = as_bool(vals.get(k, "false"))
        else:
            f["value"] = vals.get(k, "")
        fields.append(f)
    other = sorted(k for k in vals if k not in KINDS and not re.search(r"token|pass|secret|api_key|private", k))
    return {"fields": fields, "other_keys": other, "backups": backups()[:10], "apply": apply_state()}


# ---------- settings: apply (same step as Exit in satnogs-setup) ----------
APPLY_CMD = "cd /root/.ansible/pull/ansible && ansible-playbook -i /etc/ansible -t config local.yml"
apply = {"running": False, "lines": [], "rc": None, "started": None, "finished": None, "what": ""}


def apply_state():
    with lock:
        return dict(apply, lines=apply["lines"][-300:])


def _apply_worker(what):
    def go(extra):
        p = subprocess.Popen(["docker", "exec", "ansible_ansible", "sh", "-c", APPLY_CMD + extra],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for line in p.stdout:
            with lock:
                apply["lines"].append(line.rstrip())
        return p.wait()
    rc = go(" -e docker_pull_policy=never")
    if rc != 0:
        with lock:
            apply["lines"].append("--- retrying with image downloads allowed ---")
        rc = go("")
    with lock:
        apply.update(running=False, rc=rc, finished=time.time())


def start_apply(what):
    with lock:
        if apply["running"]:
            return False
        apply.update(running=True, lines=[], rc=None, started=time.time(), finished=None, what=what)
    threading.Thread(target=_apply_worker, args=(what,), daemon=True).start()
    return True


def pass_now(sid):
    """(busy, reason). Busy if an observation is running or starts within 5 minutes."""
    try:
        ups = upcoming(sid)
    except Exception as e:
        return None, "couldn't check the schedule (%s)" % e
    now = time.time()
    for p in ups:
        s, e = iso_s(p.get("start")), iso_s(p.get("end"))
        if s and e and s - 300 < now < e:
            return True, "%s pass %s" % (p.get("sat") or "a", "in progress" if s <= now else "starts in under 5 minutes")
    return False, ""


class Handler(BaseHTTPRequestHandler):
    server_version = "satnogs-dash/2"

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json", cookie=None):
        if not isinstance(body, (str, bytes)):
            body = json.dumps(body)
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(b)

    def user(self):
        return session_user(self.headers.get("Cookie"))

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/":
            self.send(200, PAGE, "text/html; charset=utf-8")
        elif path == "/api/status":
            self.send(200, status())
        elif path == "/api/session":
            self.send(200, {"user": self.user()})
        elif path == "/api/settings":
            if not self.user():
                return self.send(401, {"error": "log in first"})
            self.send(200, settings_view())
        elif path == "/api/apply":
            if not self.user():
                return self.send(401, {"error": "log in first"})
            self.send(200, apply_state())
        else:
            self.send(404, "Not found", "text/plain")

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        # Only the page itself can post: it sends a custom header and JSON, which a
        # form on another website can't do without a preflight this server never answers.
        if self.headers.get("X-Dash") != "1" or not (self.headers.get("Content-Type") or "").startswith("application/json"):
            return self.send(403, {"error": "forbidden"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(n, 65536)) or b"{}")
        except Exception:
            return self.send(400, {"error": "bad request"})
        ip = self.client_address[0]

        if path == "/api/login":
            with lock:
                f = fails.get(ip, [0, 0])
            if f[1] > time.time():
                return self.send(429, {"error": "Too many wrong passwords. Try again in %d minutes." % (1 + (f[1] - time.time()) // 60)})
            user, pw = str(body.get("user", "")), str(body.get("password", ""))
            if check_password(user, pw):
                with lock:
                    fails.pop(ip, None)
                return self.send(200, {"user": user},
                                 cookie="sdsess=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d" % (new_session(user), SESSION_MIN * 60))
            time.sleep(1)
            with lock:
                f = fails.get(ip, [0, 0])
                f[0] += 1
                if f[0] >= 5:
                    f = [0, time.time() + 300]
                fails[ip] = f
            return self.send(401, {"error": "Wrong user name or password (use the Pi's SSH login)."})

        if path == "/api/logout":
            m = re.search(r"(?:^|;\s*)sdsess=([A-Za-z0-9_-]+)", self.headers.get("Cookie") or "")
            if m:
                with lock:
                    sessions.pop(m.group(1), None)
            return self.send(200, {"ok": True}, cookie="sdsess=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0")

        if not self.user():
            return self.send(401, {"error": "log in first"})

        if path in ("/api/settings", "/api/undo"):
            if apply_state()["running"]:
                return self.send(409, {"error": "An apply is already running."})
            if not body.get("force"):
                busy, why = pass_now(station_id())
                if busy:
                    return self.send(409, {"error": "Not now: " + why + ". Applying restarts the client and would spoil it.", "can_force": False})
                if busy is None:
                    return self.send(409, {"error": "Couldn't check for a pass in progress: " + why + ".", "can_force": True})
            if path == "/api/settings":
                clean, errors = validate(body.get("changes") or {})
                if errors:
                    return self.send(400, {"error": "Please fix the marked fields.", "fields": errors})
                if not clean:
                    return self.send(400, {"error": "Nothing changed."})
                write_config(clean)
                what = "Changed: " + ", ".join(sorted(clean))
            else:
                b = backups()
                if not b:
                    return self.send(400, {"error": "No earlier settings saved yet."})
                d = os.path.dirname(CONF)
                tmp = os.path.join(d, ".config.yml.dash")
                shutil.copy2(os.path.join(STATE, "backups", b[0]), tmp)
                try:
                    os.chown(tmp, 500, 500)
                except OSError:
                    pass
                os.chmod(tmp, 0o640)
                os.replace(tmp, CONF)
                os.remove(os.path.join(STATE, "backups", b[0]))
                what = "Undo: restored settings from " + b[0][7:-4]
            start_apply(what)
            with lock:
                cache.pop("station", None)
            return self.send(200, {"ok": True, "what": what})

        self.send(404, {"error": "not found"})


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>SatNOGS station</title>
<style>
:root{color-scheme:light dark;--bg:light-dark(#f6f4f1,#120d0b);--card:light-dark(#fff,#1b1411);--ink:light-dark(#111,#f3eee9);
--mute:light-dark(#6b645f,#b3aaa3);--line:light-dark(#e3ded9,#2e2622);--acc:#ff4a1c;--ok:light-dark(#11713a,#5fd38d);
--warn:light-dark(#9a5300,#ffb35c);--bad:light-dark(#b3001b,#ff7b8a)}
*{box-sizing:border-box}[hidden]{display:none!important}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,sans-serif}
header{display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 16px;padding:18px 22px 6px}
h1{font-size:24px;margin:0}h2{font-size:15px;margin:0 0 10px;text-transform:uppercase;letter-spacing:.06em;color:var(--mute)}
.sub{color:var(--mute)}main{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:16px;padding:12px 22px 28px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px 18px;min-width:0}
.wide{grid-column:1/-1}.kv{display:grid;grid-template-columns:auto 1fr;gap:4px 14px}.kv dt{color:var(--mute)}.kv dd{margin:0}
.ok{color:var(--ok)}.warn{color:var(--warn)}.bad{color:var(--bad)}.pill{display:inline-block;padding:1px 9px;border-radius:999px;font-size:13px;font-weight:600;border:1px solid currentColor}
table{width:100%;border-collapse:collapse;font-size:14px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--mute);font-weight:600}tr.now td{background:color-mix(in srgb,var(--warn) 14%,transparent)}.hi{color:var(--ok);font-weight:600}
.strip{position:relative;height:28px;border-radius:8px;background:color-mix(in srgb,var(--mute) 14%,transparent);margin:10px 0 4px}
.tick{position:absolute;top:3px;bottom:3px;width:3px;border-radius:2px}.tick.p{background:var(--ok)}.tick.b{background:var(--warn);top:14px}
.legend{font-size:13px;color:var(--mute)}.bar{display:grid;grid-template-columns:minmax(120px,190px) 1fr 110px;gap:10px;align-items:center;margin:5px 0;font-size:14px}
.bar div{height:12px;border-radius:6px;background:color-mix(in srgb,var(--mute) 14%,transparent)}.bar i{display:block;height:12px;border-radius:6px;background:var(--ok)}.bar span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.scroll{max-height:420px;overflow:auto}a{color:inherit}button{font:inherit;padding:6px 16px;border-radius:999px;border:1px solid var(--line);background:var(--card);color:var(--ink);cursor:pointer}
.empty{color:var(--mute)}
.net{display:inline-block;padding:2px 10px;border-radius:6px;font-size:13px;font-weight:700;color:#fff}
.net.online{background:#28a745}.net.testing{background:#fd7e14}.net.offline{background:#dc3545}.net.na{background:#343a40;border:1px solid #6c757d}
nav{margin-left:auto;display:flex;gap:6px}.tab.on{background:var(--ink);color:var(--bg);border-color:var(--ink)}
#settings{padding:12px 22px 28px;display:grid;gap:16px}.narrow{max-width:440px}
label{display:block;margin:10px 0 4px;font-weight:600;font-size:14px}label small{font-weight:400;color:var(--mute);display:block}
input:not([type=checkbox]),select{width:100%;font:inherit;padding:8px 10px;border-radius:10px;border:1px solid var(--line);background:var(--bg);color:var(--ink)}
input.err{border-color:var(--bad)}.ferr{color:var(--bad);font-size:13px}.chk{display:flex;gap:8px;align-items:center;font-weight:600}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:16px}.bar2{display:flex;flex-wrap:wrap;gap:10px;align-items:center}
.sticky{position:sticky;bottom:0;background:var(--bg);padding:10px 0}button.primary{background:var(--acc);color:#fff;border-color:var(--acc);font-weight:600}
#alog{max-height:360px;overflow:auto;font-size:12px;background:var(--bg);padding:10px;border-radius:10px;white-space:pre-wrap}.small{font-size:13px}
.chg{font-weight:600}
.stale{margin:6px 22px 0;padding:10px 14px;border-radius:10px;border-left:4px solid var(--warn);background:color-mix(in srgb,var(--warn) 12%,transparent);font-size:14px}
</style></head><body>
<header><h1 id="title">SatNOGS station</h1><span class="sub" id="net"></span><span class="sub" id="upd"></span>
<button id="refresh" type="button">Refresh</button>
<nav><button type="button" id="tab_dash" class="tab on">Dashboard</button><button type="button" id="tab_set" class="tab">Settings</button></nav></header>
<div id="stale" class="stale" hidden></div>
<main id="dash">
<section class="card"><h2>Station health</h2><dl class="kv" id="health"></dl></section>
<section class="card"><h2>Latest grade</h2><div id="latest" class="empty">Loading…</div></section>
<section class="card wide"><h2>Upcoming passes</h2><div class="scroll" id="passes"></div></section>
<section class="card wide"><h2>Grade history</h2><div class="scroll" id="history"></div></section>
<section class="card wide"><h2>Signal % by satellite</h2><div id="bysat"></div></section>
</main>
<section id="settings" hidden>
  <div id="login" class="card narrow" hidden>
    <h2>Log in to change settings</h2>
    <p class="sub">Use the same user name and password as SSH on this Pi.</p>
    <form id="loginf" autocomplete="on">
      <label>User name<input id="lu" autocomplete="username" value="pi"></label>
      <label>Password<input id="lp" type="password" autocomplete="current-password"></label>
      <button type="submit" class="primary">Log in</button> <span id="lmsg" class="bad"></span>
    </form>
    <p class="sub small">Keep this page on your home network: never forward port 8080 on your router. The password crosses your network unencrypted, like a router's own settings page.</p>
  </div>
  <div id="editor" hidden>
    <div class="bar2"><span class="sub">Logged in as <b id="who"></b></span>
      <button type="button" id="undo">Undo last change</button><button type="button" id="logout">Log out</button></div>
    <div id="groups" class="grid2"></div>
    <div class="card"><h2>Other settings in config.yml</h2><p class="sub" id="other"></p></div>
    <div class="bar2 sticky"><button type="button" id="review" class="primary">Review changes</button><span id="emsg" class="bad"></span></div>
    <div id="diff" class="card" hidden><h2>About to change</h2><ul id="difflist"></ul>
      <p class="sub">Applying restarts the SatNOGS client for a few seconds. The old settings are saved, so Undo can put them back.</p>
      <button type="button" id="go" class="primary">Apply now</button> <button type="button" id="cancel">Cancel</button>
      <label class="chk" id="forcebox" hidden><input type="checkbox" id="force"> I've checked no observation is running</label></div>
    <div id="applybox" class="card" hidden><h2>Applying</h2><div id="astatus"></div><pre id="alog"></pre></div>
  </div>
</section>
<script>
const $ = i => document.getElementById(i);
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let data = null;
const fmtT = t => t ? new Date(t).toLocaleString([], {month:'short', day:'numeric', hour:'2-digit', minute:'2-digit'}) : '';
function countdown(start, end) {
  const now = Date.now(), s = new Date(start).getTime(), e = new Date(end).getTime();
  if (now >= s && now < e) return {txt: 'in progress, ' + Math.ceil((e - now) / 60000) + ' min left', now: true};
  let m = Math.round((s - now) / 60000); const h = Math.floor(m / 60); m %= 60;
  return {txt: 'in ' + (h ? h + ' h ' : '') + m + ' min', now: false};
}
const vcls = v => v === 'signal' ? 'ok' : v === 'possible' ? 'warn' : 'mute';
const vtxt = v => v === 'signal' ? 'Signal' : v === 'possible' ? 'Possible' : v === 'no_signal' ? 'No signal' : (v || '?');
function strip(g) {
  return '<div class="strip">' + g.packets.map(p => `<span class="tick p" style="left:calc(${(p*100).toFixed(2)}% - 1px)"></span>`).join('')
    + g.bursts.map(p => `<span class="tick b" style="left:calc(${(p*100).toFixed(2)}% - 1px)"></span>`).join('') + '</div>'
    + '<div class="legend"><span class="ok">■</span> packet at centre &nbsp; <span class="warn">■</span> full-width burst &nbsp; (pass start → end)</div>';
}
function render() {
  if (!data) return;
  const st = data.station || {}, h = data.health || {};
  $('title').textContent = 'SatNOGS station ' + (data.station_id || '?') + (st.name ? ' · ' + st.name : '');
  document.title = 'SatNOGS station ' + (data.station_id || '?');
  let pill = '';
  if (st.status) {
    // SatNOGS says "Offline" both when the station isn't checking in and when "Available" is unticked
    const notAvail = st.status === 'Offline' && st.is_connected === true && st.is_available === false;
    const txt = notAvail ? 'Connected, not available' : st.status;
    // same colours as SatNOGS Network: green online, orange testing, red offline, black not available
    const cls = notAvail ? 'na' : st.status === 'Online' ? 'online' : st.status === 'Testing' ? 'testing' : 'offline';
    pill = 'Network: <span class="net ' + cls + '"' + (notAvail ? ' title="The station is checking in, but Available is unticked on its SatNOGS page, so it takes no observations."' : '') + '>' + esc(txt) + '</span>';
  }
  $('net').innerHTML = pill;
  $('upd').textContent = 'Updated ' + new Date(data.now).toLocaleTimeString();
  const n = data.network || {};
  const stale = n.error && (!n.ok_at || n.error_at > n.ok_at);
  $('stale').hidden = !stale;
  if (stale) $('stale').textContent = 'SatNOGS Network data may be out of date: ' + n.error + (n.ok_at ? '. Last good update ' + new Date(n.ok_at * 1000).toLocaleTimeString() + '.' : '.') + ' Station health is live.';
  const rows = [];
  if (h.model) rows.push(['Board', esc(h.model)]);
  if (h.temp_c != null) rows.push(['CPU temp', `<span class="${h.temp_c >= 80 ? 'bad' : h.temp_c >= 70 ? 'warn' : 'ok'}">${h.temp_c} °C</span>`]);
  if (h.throttled) rows.push(['Power', h.throttle_flags.length ? `<span class="${h.throttle_flags.some(f => f.includes('now')) ? 'bad' : 'warn'}">${esc(h.throttle_flags.join(', '))}</span>` : '<span class="ok">OK (' + esc(h.throttled) + ')</span>']);
  if (h.disk_free_gb != null) rows.push(['Disk', `<span class="${h.disk_free_gb < 2 ? 'bad' : h.disk_free_gb < 5 ? 'warn' : ''}">${h.disk_free_gb} GB free (${h.disk_used_pct}% used)</span>`]);
  if (h.mem_used_pct != null) rows.push(['Memory', h.mem_used_pct + '% used']);
  if (h.load != null) rows.push(['Load', h.load]);
  if (h.uptime_s != null) rows.push(['Uptime', Math.floor(h.uptime_s / 86400) + ' d ' + Math.floor(h.uptime_s % 86400 / 3600) + ' h']);
  if (h.client) rows.push(['Client', h.client.state === 'running' && !h.client.restarts ? '<span class="ok">running</span>' : `<span class="bad">${esc(h.client.state)}, ${h.client.restarts} restarts</span>`]);
  const img = (h.containers || []).find(c => c.name === 'satnogs_satnogs-client');
  if (img) rows.push(['Client image', esc(img.image.replace(/^librespace\/satnogs-client:/, ''))]);
  if (st.status === 'Offline' && st.is_connected === true && st.is_available === false)
    rows.push(['SatNOGS', '<span class="warn">Connected, but <b>Available</b> is unticked on the station\'s SatNOGS page, so it takes no observations.</span>']);
  if (st.client_version || st.last_seen) rows.push(['SatNOGS sees', esc(st.client_version || '?') + (st.last_seen ? ', last heard ' + esc(fmtT(st.last_seen)) : ', never heard from')]);
  rows.push(['Containers', (h.containers || []).map(c => `<div class="${/^Up/.test(c.status) && !/Restarting/.test(c.status) ? '' : 'bad'}">${esc(c.name.replace(/^(satnogs|ansible)_/, ''))} — ${esc(c.status)}</div>`).join('') || '<span class="empty">none</span>']);
  $('health').innerHTML = rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('');

  const G = data.grades;
  if (G === null) {
    $('latest').innerHTML = '<span class="empty">The station-side grader isn\'t installed on this station, so there are no grades to show.</span>';
    $('history').innerHTML = $('bysat').innerHTML = '<span class="empty">No grader installed.</span>';
  } else if (!G.length) {
    $('latest').innerHTML = '<span class="empty">No observations graded yet.</span>';
    $('history').innerHTML = $('bysat').innerHTML = '<span class="empty">Nothing yet.</span>';
  } else {
    const g = G[0];
    $('latest').innerHTML = `<div><b>${esc(g.sat || 'Observation ' + g.obs_id)}</b> · <a href="${esc(g.url || ('https://network.satnogs.org/observations/' + g.obs_id + '/'))}" target="_blank" rel="noopener">#${esc(g.obs_id)}</a></div>
      <div class="sub">${esc(fmtT(g.start))}${g.max_alt != null ? ' · max ' + esc(g.max_alt) + '°' : ''}${g.mode ? ' · ' + esc(g.mode) : ''}</div>
      <div style="margin-top:8px"><span class="pill ${vcls(g.verdict)}">${esc(vtxt(g.verdict))}</span> ${g.confidence ? '<span class="sub">' + esc(g.confidence) + ' confidence</span>' : ''} <span class="sub">· ${g.packets.length} packets</span></div>
      ${strip(g)}${g.note ? '<div class="warn" style="margin-top:6px">' + esc(g.note) + '</div>' : ''}`;
    $('history').innerHTML = '<table><thead><tr><th>When</th><th>Satellite</th><th>Max el</th><th>Verdict</th><th>Packets</th><th>Notes</th></tr></thead><tbody>'
      + G.map(g => `<tr><td>${esc(fmtT(g.start || g.graded_at))}</td><td><a href="https://network.satnogs.org/observations/${esc(g.obs_id)}/" target="_blank" rel="noopener">${esc(g.sat || '#' + g.obs_id)}</a></td><td>${g.max_alt != null ? esc(g.max_alt) + '°' : ''}</td><td class="${vcls(g.verdict)}">${esc(vtxt(g.verdict))}</td><td>${g.packets.length}</td><td>${esc(g.note)}</td></tr>`).join('') + '</tbody></table>';
    const by = {};
    G.filter(g => g.sat).forEach(g => { const k = g.sat; (by[k] = by[k] || {n: 0, s: 0}).n++; if (g.verdict === 'signal') by[k].s++; });
    const pend = G.filter(g => !g.sat).length;
    $('bysat').innerHTML = (pend ? `<div class="sub" style="margin-bottom:6px">${pend} observation${pend > 1 ? 's' : ''} still being looked up; they'll appear after the next refresh or two.</div>` : '') + Object.entries(by).sort((a, b) => b[1].s / b[1].n - a[1].s / a[1].n || b[1].n - a[1].n)
      .map(([k, v]) => { const p = Math.round(100 * v.s / v.n); return `<div class="bar"><span title="${esc(k)}">${esc(k)}</span><div><i style="width:${p}%"></i></div><span>${p}% <span class="sub">(${v.s}/${v.n})</span></span></div>`; }).join('');
  }
  renderPasses();
}
function renderPasses() {
  const U = (data.upcoming || []).filter(p => new Date(p.end).getTime() > Date.now());
  if (data.upcoming && data.upcoming.error) { $('passes').innerHTML = '<span class="empty">Couldn\'t reach SatNOGS Network: ' + esc(data.upcoming.error) + '</span>'; return; }
  $('passes').innerHTML = U.length ? '<table><thead><tr><th>Start</th><th>Countdown</th><th>Satellite</th><th>Max el</th><th>Mode</th></tr></thead><tbody>'
    + U.map(p => { const c = countdown(p.start, p.end); return `<tr class="${c.now ? 'now' : ''}"><td>${esc(fmtT(p.start))}</td><td>${esc(c.txt)}</td><td><a href="https://network.satnogs.org/observations/${esc(p.id)}/" target="_blank" rel="noopener">${esc(p.sat || '#' + p.id)}</a></td><td class="${p.max_altitude >= 35 ? 'hi' : ''}">${esc(p.max_altitude)}°</td><td>${esc(p.transmitter_mode)}</td></tr>`; }).join('') + '</tbody></table>'
    : '<span class="empty">No passes scheduled.</span>';
}
async function load() {
  try { const r = await fetch('/api/status', {cache: 'no-store'}); data = await r.json(); render(); }
  catch (e) { $('upd').textContent = 'Can\'t reach the station page server'; }
}
$('refresh').addEventListener('click', load);

// ---------- settings ----------
const post = (u, b) => fetch(u, {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Dash': '1'}, body: JSON.stringify(b || {})}).then(async r => ({ok: r.ok, status: r.status, j: await r.json().catch(() => ({}))}));
const PAT = {int: /^\d{1,6}$/, num: /^-?\d+(\.\d+)?$/, rate: /^\d+(\.\d+)?([eE]\d+)?$/, token: /^[0-9a-fA-F]{40}$/, device: /^[A-Za-z0-9_=,.:\/ -]{1,120}$/, word: /^[A-Za-z0-9_. -]{1,40}$/, rotmodel: /^(ROT_MODEL_[A-Z0-9_]+|\d{1,6})$/, port: /^[A-Za-z0-9_.:\/-]{1,120}$/, opts: /^[A-Za-z0-9_.:\/= -]{1,200}$/};
const PRESETS = [['', 'SDR presets…'], ['rtl', 'RTL-SDR', 'driver=rtlsdr', '2.048e6', 'RX', '42'], ['rtl3', 'RTL-SDR on a Pi 3', 'driver=rtlsdr', '1.024e6', 'RX', '42'], ['airspyr2', 'Airspy R2', 'driver=airspy', '2.5e6', '', '43'], ['airspymini', 'Airspy Mini', 'driver=airspy', '3e6', '', '43'], ['lime', 'LimeSDR Mini', 'driver=lime', '2.048e6', 'LNAW', '20'], ['pluto', 'PlutoSDR', 'driver=plutosdr', '2e6', 'A_BALANCED', '50'], ['sdrplay', 'SDRplay', 'driver=sdrplay', '2e6', 'Tuner 1 50 ohm', '34'], ['usrp', 'USRP B200/B210', 'driver=uhd', '2e6', 'RX2', '50']];
let S = null, applyTimer = null;
function showTab(set) {
  $('tab_dash').classList.toggle('on', !set); $('tab_set').classList.toggle('on', set);
  $('dash').hidden = set; $('settings').hidden = !set; $('refresh').hidden = set;
  if (set) openSettings();
}
$('tab_dash').addEventListener('click', () => showTab(false));
$('tab_set').addEventListener('click', () => showTab(true));
async function openSettings() {
  const r = await fetch('/api/settings', {cache: 'no-store'});
  if (r.status === 401) { $('login').hidden = false; $('editor').hidden = true; $('lp').focus(); return; }
  S = await r.json(); $('login').hidden = true; $('editor').hidden = false;
  const who = await (await fetch('/api/session')).json(); $('who').textContent = who.user || '';
  drawFields(); $('diff').hidden = true; $('emsg').textContent = '';
  if (S.apply && (S.apply.running || S.apply.started)) showApply(S.apply);
  $('undo').disabled = !S.backups.length; $('undo').title = S.backups.length ? 'Restore the settings from before the last change' : 'Nothing to undo yet';
}
$('loginf').addEventListener('submit', async e => {
  e.preventDefault(); $('lmsg').textContent = '';
  const r = await post('/api/login', {user: $('lu').value.trim(), password: $('lp').value});
  $('lp').value = '';
  if (r.ok) openSettings(); else $('lmsg').textContent = r.j.error || 'Login failed';
});
$('logout').addEventListener('click', async () => { await post('/api/logout'); openSettings(); });
function drawFields() {
  const groups = {};
  S.fields.forEach(f => (groups[f.group] = groups[f.group] || []).push(f));
  $('groups').innerHTML = Object.entries(groups).map(([g, fs]) => `<div class="card"><h2>${esc(g)}</h2>`
    + (g === 'Radio' ? `<label>Fill in from a preset<select id="preset">${PRESETS.map(p => `<option value="${p[0]}">${esc(p[1])}</option>`).join('')}</select></label>` : '')
    + fs.map(f => f.kind === 'bool'
      ? `<label class="chk"><input type="checkbox" data-k="${f.key}" ${f.value ? 'checked' : ''}> ${esc(f.label)}</label>${f.help ? '<small class="sub">' + esc(f.help) + '</small>' : ''}`
      : `<label for="f_${f.key}">${esc(f.label)}<small>${esc(f.help)}</small></label>`
        + (f.kind === 'token'
          ? `<input id="f_${f.key}" data-k="${f.key}" type="password" autocomplete="off" placeholder="${f.set ? 'Set. Leave blank to keep it' : 'Not set'}">`
          : `<input id="f_${f.key}" data-k="${f.key}" value="${esc(f.value)}" spellcheck="false">`) + `<div class="ferr" id="e_${f.key}"></div>`).join('') + '</div>').join('');
  $('other').textContent = S.other_keys.length ? S.other_keys.join(', ') + ' (kept as they are)' : 'None.';
  $('preset').addEventListener('change', e => {
    const p = PRESETS.find(x => x[0] === e.target.value); if (!p || !p[0]) return;
    [['satnogs_soapy_rx_device', p[2]], ['satnogs_rx_samp_rate', p[3]], ['satnogs_antenna', p[4]], ['satnogs_rf_gain', p[5]]].forEach(([k, v]) => { const i = document.querySelector(`[data-k="${k}"]`); if (i) i.value = v; });
    $('emsg').textContent = 'Preset filled in device, sample rate, antenna and gain. Check the gain suits your setup before applying.';
  });
  const rot = document.querySelector('[data-k="satnogs_rot_enabled"]'), hl = document.querySelector('[data-k="hamlib_utils_rot_enabled"]');
  if (rot && hl) rot.addEventListener('change', () => { hl.checked = rot.checked; });
}
function changes() {
  const ch = {}, errs = {};
  S.fields.forEach(f => {
    const i = document.querySelector(`[data-k="${f.key}"]`); if (!i) return;
    $('e_' + f.key) && ($('e_' + f.key).textContent = ''); i.classList.remove('err');
    if (f.kind === 'bool') { if (i.checked !== f.value) ch[f.key] = i.checked; return; }
    const v = i.value.trim();
    if (f.kind === 'token') { if (!v) return; if (!PAT.token.test(v)) errs[f.key] = 'Tokens are 40 letters and digits.'; else ch[f.key] = v; return; }
    if (v === String(f.value)) return;
    if (v && !PAT[f.kind].test(v)) errs[f.key] = 'Use a plain value like the example.';
    ch[f.key] = v;
  });
  return {ch, errs};
}
function markErrs(errs) {
  Object.entries(errs).forEach(([k, m]) => { const i = document.querySelector(`[data-k="${k}"]`); if (i) i.classList.add('err'); if ($('e_' + k)) $('e_' + k).textContent = m; });
}
$('review').addEventListener('click', () => {
  const {ch, errs} = changes();
  if (Object.keys(errs).length) { markErrs(errs); $('emsg').textContent = 'Please fix the marked fields.'; return; }
  const keys = Object.keys(ch);
  if (!keys.length) { $('emsg').textContent = 'Nothing changed yet.'; return; }
  $('emsg').textContent = '';
  $('difflist').innerHTML = keys.map(k => { const f = S.fields.find(x => x.key === k);
    const from = f.kind === 'token' ? (f.set ? '(set)' : '(not set)') : f.kind === 'bool' ? (f.value ? 'on' : 'off') : (f.value || '(empty)');
    const to = f.kind === 'token' ? '(new token)' : f.kind === 'bool' ? (ch[k] ? 'on' : 'off') : (ch[k] || '(removed)');
    return `<li><span class="chg">${esc(f.label)}</span>: ${esc(from)} → ${esc(to)}</li>`; }).join('');
  $('diff').hidden = false; $('forcebox').hidden = true; $('force').checked = false; $('diff').scrollIntoView({behavior: 'smooth'});
});
$('cancel').addEventListener('click', () => { $('diff').hidden = true; });
$('go').addEventListener('click', () => doApply('/api/settings', {changes: changes().ch, force: $('force').checked}));
$('undo').addEventListener('click', async () => {
  if (!confirm('Put back the settings from before the last change, and apply them?')) return;
  let r = await post('/api/undo', {force: false});
  if (!r.ok && r.j.can_force && confirm(r.j.error + ' Undo anyway? Only do this if no observation is running.')) r = await post('/api/undo', {force: true});
  if (r.status === 401) return openSettings();
  if (!r.ok) { $('emsg').textContent = r.j.error || 'Failed'; return; }
  pollApply();
});
async function doApply(url, body) {
  $('go').disabled = true;
  const r = await post(url, body); $('go').disabled = false;
  if (r.status === 401) return openSettings();
  if (!r.ok) { $('emsg').textContent = r.j.error || 'Failed'; if (r.j.fields) markErrs(r.j.fields); if (r.j.can_force) { $('forcebox').hidden = false; $('diff').hidden = false; } return; }
  $('diff').hidden = true; $('emsg').textContent = '';
  pollApply();
}
function showApply(a) {
  $('applybox').hidden = false;
  $('alog').textContent = (a.lines || []).join('\n'); $('alog').scrollTop = $('alog').scrollHeight;
  $('astatus').innerHTML = a.running ? '<span class="warn">Running… ' + esc(a.what) + '</span>'
    : a.rc === 0 ? '<span class="ok">Applied. ' + esc(a.what) + '. The client restarts in a few seconds.</span>'
    : a.rc != null ? '<span class="bad">Apply failed (code ' + esc(a.rc) + '). Your old settings are saved: use Undo to put them back.</span>' : '';
}
async function pollApply() {
  clearTimeout(applyTimer);
  const r = await fetch('/api/apply', {cache: 'no-store'}); if (!r.ok) return;
  const a = await r.json(); showApply(a);
  if (a.running) applyTimer = setTimeout(pollApply, 2000); else openSettings();
}
load(); setInterval(load, 60000); setInterval(() => data && renderPasses(), 30000);
</script></body></html>
"""

UNIT = """[Unit]
Description=SatNOGS station dashboard and settings page
After=network-online.target docker.service
Wants=network-online.target

[Service]
ExecStart=/usr/bin/python3 /usr/local/sbin/satnogs-dash
Restart=always
RestartSec=10
Nice=10
IOSchedulingClass=idle

[Install]
WantedBy=multi-user.target
"""


def install():
    if os.geteuid() != 0:
        sys.exit("Run with sudo: sudo python3 satnogs-dash.py --install")
    if os.path.abspath(__file__) != "/usr/local/sbin/satnogs-dash":
        shutil.copy(os.path.abspath(__file__), "/usr/local/sbin/satnogs-dash")
    os.chmod("/usr/local/sbin/satnogs-dash", 0o755)
    open("/etc/systemd/system/satnogs-dash.service", "w").write(UNIT)
    for c in (["daemon-reload"], ["enable", "satnogs-dash"], ["restart", "satnogs-dash"]):
        subprocess.run(["systemctl"] + c, check=True)
    ip = run(["hostname", "-I"]).split()
    print("Dashboard running: http://%s:%d" % (ip[0] if ip else "<pi-address>", PORT))


def uninstall():
    subprocess.run(["systemctl", "disable", "--now", "satnogs-dash"])
    for f in ("/etc/systemd/system/satnogs-dash.service", "/usr/local/sbin/satnogs-dash"):
        try:
            os.remove(f)
        except OSError:
            pass
    shutil.rmtree(STATE, ignore_errors=True)
    subprocess.run(["systemctl", "daemon-reload"])
    print("Dashboard removed.")


if __name__ == "__main__":
    if "--install" in sys.argv:
        install()
    elif "--uninstall" in sys.argv:
        uninstall()
    else:
        load_obs_cache()
        load_sat_names()
        ThreadingHTTPServer((BIND, PORT), Handler).serve_forever()
