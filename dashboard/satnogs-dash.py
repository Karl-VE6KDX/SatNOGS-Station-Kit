#!/usr/bin/env python3
"""SatNOGS station dashboard and settings page.

A small web page on the station Pi:
  Dashboard: station health, upcoming passes, latest grade, grade history,
             signal % per satellite. Open to anyone on your home network.
  Scheduler: find passes and schedule them on SatNOGS Network by hand, and/or
             let it fill the next hours from a priority list every hour
             (needs python3-sgp4 and the SatNOGS DB token; login required).
  Settings:  change the station's SatNOGS settings and apply them (the same
             apply step as Exit in satnogs-setup). Log in with the Pi's own
             SSH user name and password (a user in the sudo group).
             Also turns MQTT publishing of grades on/off (station-side grader).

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
import calendar, gzip, hashlib, json, os, re, shutil, subprocess, sys, threading, time, urllib.error, urllib.parse, urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from statistics import median

KIT_VERSION = "2027.13.0"   # SatNOGS Station Kit version; VERSION in the GitHub repo is the latest
KIT_REPO = "https://raw.githubusercontent.com/Karl-VE6KDX/SatNOGS-Station-Kit/main"
# The daily version check reads KIT_VERSION attached to the latest GitHub release first. GitHub counts
# downloads of release files, so the count shows roughly how many stations run the kit. Nothing about
# the station is sent: it's an ordinary download, the same file for everyone.
KIT_RELEASE_FILE = "https://github.com/Karl-VE6KDX/SatNOGS-Station-Kit/releases/latest/download/KIT_VERSION"
def count_file():
    return STATE + "/count.json"                   # Settings > Kit user count


def counted():
    try:
        return bool(json.load(open(count_file())).get("count", True))
    except (OSError, ValueError, AttributeError):
        return True
# The image versions SatNOGS's own setup tool installs (what satnogs-setup > Update gives you)
SATNOGS_PINS = ("https://gitlab.com/api/v4/projects/3885102/repository/files/"
                "roles%2Fsatnogs%2Fdefaults%2Fmain.yml/raw?ref=stable")
SATNOGS_HUB = "https://hub.docker.com/v2/repositories/librespace/satnogs-client/tags?page_size=50&ordering=last_updated"
PORT = int(os.environ.get("DASH_PORT", "8080"))
BIND = os.environ.get("DASH_BIND", "0.0.0.0")
BIND_ROOT = os.environ.get("DASH_BINDMOUNTS", "/var/lib/docker-bindmounts")
CONF = BIND_ROOT + "/ansible_ansible/etc/ansible/host_vars/ansible/config.yml"
GRADES = BIND_ROOT + "/satnogs_satnogs-client/opt/satnogs-non-free/grades"
STATE = os.environ.get("DASH_STATE", "/var/lib/satnogs-dash")
WATERFALLS = os.environ.get("DASH_WATERFALLS", "/var/lib/satnogs-grader/waterfalls")   # kept by the grader
PICTURES = os.environ.get("DASH_PICTURES", "/var/lib/satnogs-grader/pictures")         # decoded pictures, kept by the grader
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


def fetch_json(url, timeout=15, fresh=False, want_next=False, marker=True):
    """GET from SatNOGS Network. Shares one polite budget across the dashboard:
    after a 429 (too many requests) it stops asking until SatNOGS says it may.
    With want_next, returns (data, url of the next page or None) from the Link header."""
    if time.time() < net["backoff_until"]:
        raise RuntimeError("SatNOGS asked us to slow down; next try %s" %
                           time.strftime("%H:%M", time.localtime(net["backoff_until"])))
    hdrs = dict(UA)
    nettok = net_token()
    if nettok and url.startswith(API + "/"):
        # SatNOGS Network allows 240 requests/hour with a token, only 60 without
        hdrs["Authorization"] = "Token " + nettok
    if fresh:
        # SatNOGS answers carry cache-control max-age=3600, so a CDN can hand back an
        # hour-old copy. For live data (station status, upcoming passes) ask for a
        # fresh one: a per-minute marker in the address plus no-cache headers.
        # (Next-page links from SatNOGS already carry the first page's marker.)
        if marker:
            url += ("&" if "?" in url else "?") + "_t=%d" % (time.time() // 60)
        hdrs.update({"Cache-Control": "no-cache", "Pragma": "no-cache"})
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=hdrs), timeout=timeout) as r:
            data = json.load(r)
            link = r.headers.get("Link") or ""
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
    if want_next:
        m = re.search(r'<([^>]+)>\s*;\s*rel="next"', link)
        nxt = m.group(1) if m else None
        if nxt and not nxt.startswith(API + "/"):      # only ever follow links back to SatNOGS Network
            raise RuntimeError("unexpected next-page link from SatNOGS")
        return data, nxt
    return data


def net_token():
    try:
        return (read_config()[0].get("satnogs_api_token") or "").strip()
    except Exception:
        return ""


def fetch_all(url, fresh=False, max_pages=40):
    """Every page of a SatNOGS Network list. The API gives 25 per page, newest
    (furthest in the future) first, so the nearest passes are on the LAST page.
    Any page that fails raises, so callers never act on a partial list."""
    out, page = [], 0
    while url:
        page += 1
        if page > max_pages:
            raise RuntimeError("SatNOGS list longer than %d pages" % max_pages)
        data, url = fetch_json(url, fresh=fresh, want_next=True, marker=(page == 1))
        if not isinstance(data, list):
            raise RuntimeError("SatNOGS sent an unexpected answer on page %d" % page)
        out.extend(data)
    return out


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
    h["wifi"] = wifi_report()
    if share_conf().get("mode") == "host":
        h["rotor_moves"] = moves_report()
    raw = run(["docker", "inspect", "-f", "{{.State.Status}} {{.RestartCount}} {{.State.ExitCode}}|{{.State.Error}}",
               "satnogs_satnogs-client"]).strip()
    st, _, err = raw.partition("|")
    st = st.split()
    h["client"] = {"state": st[0], "restarts": int(st[1]), "exit": int(st[2]), "error": err.strip()[:300]} \
        if len(st) == 3 and st[1].isdigit() and st[2].lstrip("-").isdigit() else None
    try:   # the grader's safety net restarts a client that failed to start (e.g. USB rotator not ready at boot)
        h["client_restart"] = json.load(open(GRADER_STATUS)).get("client_restart")
    except (OSError, ValueError, NameError):
        pass
    return h


# ---------- Wi-Fi signal (2026.45.0) ----------
# The driver keeps the signal level in /proc/net/wireless; `iw` adds the frequency. Sampled once a minute
# for the weakest reading of the day; drops come from wpa_supplicant's log (or the samples if there's no log).
WIFI_FILE = STATE + "/wifi.json"
wifi = {"samples": [], "drops": [], "drops_at": 0, "aos": None, "aos_id": None, "saved": 0, "prev_ok": None}


def default_iface():
    try:
        for line in open("/proc/net/route").read().splitlines()[1:]:
            p = line.split()
            if len(p) > 2 and p[1] == "00000000":
                return p[0]
    except OSError:
        pass
    return None


def wifi_now():
    """Wi-Fi link in use: {iface, ok, dbm, freq, band}; {'wired': iface} on Ethernet; None with no Wi-Fi."""
    dev = default_iface()
    if dev and not dev.startswith("wl"):
        return {"wired": dev} if dev.startswith(("eth", "en")) else None
    name, level = None, None
    try:
        for line in open("/proc/net/wireless").read().splitlines()[2:]:
            nm, _, rest = line.partition(":")
            nm = nm.strip()
            if dev and nm != dev:
                continue
            f = rest.split()
            name = nm
            try:
                level = float(f[2].rstrip("."))
            except (IndexError, ValueError):
                level = None
            break
    except OSError:
        pass
    name = name or dev
    if not name:
        return None
    out = {"iface": name, "ok": bool(dev), "dbm": None}
    if level:
        out["dbm"] = int(level if level < 0 else level - 256)   # some drivers count it unsigned
    link = run(["iw", "dev", name, "link"], timeout=5)
    if "Not connected" in link:
        out["ok"], out["dbm"] = False, None
    m = re.search(r"freq:\s*([\d.]+)", link)
    if m:
        f = float(m.group(1))
        out["freq"] = int(f)
        out["band"] = "2.4 GHz" if f < 3000 else "5 GHz" if f < 5925 else "6 GHz"
    m = re.search(r"signal:\s*(-?\d+)", link)
    if m and out["dbm"] is None and out["ok"]:
        out["dbm"] = int(m.group(1))
    return out


def wifi_drops():
    """Times of Wi-Fi disconnects in the last 24 h from wpa_supplicant's log, or None if there's no log."""
    out = run(["journalctl", "-q", "--no-pager", "-o", "short-unix", "--since", "-24h", "-t", "wpa_supplicant"], timeout=20)
    if not out:
        return None
    ts = []
    for line in out.splitlines():
        if "CTRL-EVENT-DISCONNECTED" in line:
            try:
                ts.append(int(float(line.split()[0])))
            except (ValueError, IndexError):
                pass
    return ts


def wifi_tick():
    now = time.time()
    w = wifi_now()
    if not w or "iface" not in w:
        return
    with lock:
        wifi["samples"] = [x for x in wifi["samples"] if x[0] > now - 86400] + [[int(now), w["dbm"] if w["ok"] else None]]
        if wifi["prev_ok"] and not w["ok"]:
            wifi.setdefault("seen_drops", []).append(int(now))
        wifi["prev_ok"] = w["ok"]
        ups = list(pass_check.get("ups") or [])
    for p in ups:                                             # the signal as a pass starts (AOS)
        a = iso_s(p.get("start") or "")
        if a and 0 <= now - a < 120 and wifi["aos_id"] != p.get("id"):
            wifi["aos"], wifi["aos_id"] = {"t": int(a), "dbm": w["dbm"] if w["ok"] else None, "sat": p.get("sat")}, p.get("id")
    if now - wifi["drops_at"] > 600:
        d = wifi_drops()
        wifi["drops"] = d if d is not None else [t for t in wifi.get("seen_drops", []) if t > now - 86400]
        wifi["drops_at"] = now
    if now - wifi["saved"] > 600:
        wifi["saved"] = now
        try:
            tmp = WIFI_FILE + ".tmp"
            with open(tmp, "w") as f:
                json.dump({k: wifi[k] for k in ("samples", "aos", "aos_id")}, f)
            os.replace(tmp, WIFI_FILE)
        except OSError:
            pass


def wifi_loop():
    try:
        d = json.load(open(WIFI_FILE))
        wifi.update({k: d[k] for k in ("samples", "aos", "aos_id") if k in d})
    except (OSError, ValueError):
        pass
    while True:
        try:
            wifi_tick()
        except Exception:
            pass
        time.sleep(60)


def wifi_report():
    w = wifi_now()
    if not w or "wired" in w:
        return w
    now = time.time()
    with lock:
        day = [x[1] for x in wifi["samples"] if x[0] > now - 86400 and x[1] is not None]
        drops = [t for t in wifi["drops"] if t > now - 86400]
        aos = wifi["aos"] if wifi["aos"] and wifi["aos"]["t"] > now - 86400 else None
    w.update(weakest=min(day) if len(day) >= 10 else None, drops=len(drops), last_drop=max(drops) if drops else None, aos=aos)
    return w


# ---------- Wi-Fi: scan and choose the network (Settings > Station, 2026.48) ----------
# Uses NetworkManager (nmcli), which Raspberry Pi OS bookworm and Debian 13 use. A new network's password
# goes straight into a NetworkManager profile file that only root can read (never into a command line, a
# log, or back to the browser). Changing networks runs detached (systemd-run) and puts the old network
# back by itself if the Pi isn't online on the new one within 2 minutes, so a wrong password can't strand
# a station on the mast.
WIFI_JOB = STATE + "/wifi-change.json"
WIFI_SH = STATE + "/wifi-change.sh"
NM_DIR = os.environ.get("DASH_NM_DIR", "/etc/NetworkManager/system-connections")
WIFI_WAIT = 120


def nm_ok():
    if not shutil.which("nmcli"):
        return False
    return run(["nmcli", "-t", "-f", "RUNNING", "general"], timeout=10).strip() == "running"


def nm_split(line):
    """nmcli -t output: fields split on ':' with '\\:' kept."""
    out, cur, esc = [], "", False
    for ch in line:
        if esc:
            cur += ch
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == ":":
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    return out


def wifi_iface():
    for line in run(["nmcli", "-t", "-f", "DEVICE,TYPE", "device"], timeout=10).splitlines():
        f = nm_split(line)
        if len(f) >= 2 and f[1] == "wifi":
            return f[0]
    return None


def wifi_saved():
    """Saved Wi-Fi profiles: {ssid: (name, uuid)}."""
    out = {}
    for line in run(["nmcli", "-t", "-f", "NAME,UUID,TYPE", "connection", "show"], timeout=10).splitlines():
        f = nm_split(line)
        if len(f) >= 3 and f[2] in ("802-11-wireless", "wifi"):
            ssid = run(["nmcli", "-g", "802-11-wireless.ssid", "connection", "show", f[1]], timeout=10).strip()
            if ssid:
                out.setdefault(ssid, (f[0], f[1]))
    return out


def wifi_scan():
    if not nm_ok():
        return {"error": "This Pi doesn't use NetworkManager, so Wi-Fi can't be changed from here (use raspi-config)."}
    dev = wifi_iface()
    if not dev:
        return {"error": "This Pi has no Wi-Fi."}
    raw = run(["nmcli", "-t", "-f", "IN-USE,SSID,BSSID,CHAN,FREQ,SIGNAL,SECURITY", "device", "wifi", "list",
               "ifname", dev, "--rescan", "yes"], timeout=40)
    nets = {}
    for line in raw.splitlines():
        f = nm_split(line)
        if len(f) < 7 or not f[1]:
            continue                             # hidden networks have no name
        use, ssid, bssid, chan, freq, sig, sec = f[:7]
        try:
            mhz = int(re.sub(r"\D", "", freq) or 0)
            sig = int(sig)
        except ValueError:
            continue
        band = "2.4 GHz" if mhz < 3000 else "5 GHz" if mhz < 5925 else "6 GHz"
        n = nets.setdefault(ssid, {"ssid": ssid, "signal": 0, "bands": [], "security": sec.strip() or "open", "in_use": False})
        if band not in n["bands"]:
            n["bands"].append(band)
        if use.strip() == "*":
            n["in_use"], n["band_now"] = True, band
        n["signal"] = max(n["signal"], sig)
    saved = wifi_saved()
    for n in nets.values():
        n["saved"] = n["ssid"] in saved
        n["enterprise"] = "802.1X" in n["security"]
        n["bands"].sort()
    active = next((n["ssid"] for n in nets.values() if n["in_use"]), None)
    band_pin = None
    if active and active in saved:
        band_pin = run(["nmcli", "-g", "802-11-wireless.band", "connection", "show", saved[active][1]], timeout=10).strip() or None
    return {"iface": dev, "networks": sorted(nets.values(), key=lambda n: (not n["in_use"], -n["signal"])),
            "active": active, "band_pin": band_pin, "job": wifi_job()}


def wifi_job():
    try:
        return json.load(open(WIFI_JOB))
    except (OSError, ValueError):
        return None


def keyfile_str(v):
    """A value for a NetworkManager keyfile (GKeyFile escaping)."""
    v = v.replace("\\", "\\\\")
    return "\\s" + v[1:] if v.startswith(" ") else v


WIFI_SCRIPT = r'''#!/bin/sh
# SatNOGS Station Kit: change Wi-Fi, and put the old network back if the Pi isn't online within WAIT seconds.
# $1 profile to bring up, $2 profile to go back to (may be empty), $3 new profile file to delete on failure (may be empty)
NEW="$1"; OLD="$2"; MADE="$3"; WAIT="${WAIT:-120}"; OUT="%(job)s"
say() { printf '{"state": "%%s", "msg": "%%s", "at": %%s}\n' "$1" "$2" "$(date +%%s)" > "$OUT.tmp" && mv "$OUT.tmp" "$OUT"; }
online() {
  gw=$(ip -4 route show default 2>/dev/null | awk '{print $3; exit}')
  [ -n "$gw" ] && ping -c 1 -W 2 "$gw" >/dev/null 2>&1
}
say trying "Connecting…"
sleep 2
if nmcli connection up uuid "$NEW" >/dev/null 2>&1; then
  i=0
  while [ $i -lt "$WAIT" ]; do
    if online; then say ok "Connected and online."; exit 0; fi
    sleep 5; i=$((i + 5))
  done
fi
say rollback "Not online on the new network: going back…"
[ -n "$OLD" ] && nmcli connection up uuid "$OLD" >/dev/null 2>&1
if [ -n "$MADE" ]; then
  nmcli connection delete uuid "$NEW" >/dev/null 2>&1
  rm -f "$MADE"
fi
sleep 5
if online; then say rolledback "Couldn't get online on the new network (wrong password, or out of range?), so the Pi went back to the one it was on."
else say failed "Couldn't get online on either network. The Pi keeps trying its saved networks; if it doesn't come back, connect a screen or a network cable."; fi
'''


def wifi_change(body):
    """Returns (status, reply)."""
    if not nm_ok():
        return 409, {"error": "This Pi doesn't use NetworkManager, so Wi-Fi can't be changed from here."}
    j = wifi_job()
    if j and j.get("state") in ("trying", "rollback") and time.time() - j.get("at", 0) < WIFI_WAIT + 60:
        return 409, {"error": "A Wi-Fi change is already running."}
    busy, why = pass_now(station_id(), 300)
    if busy or busy is None:
        return 409, {"error": "Not now: %s. Changing Wi-Fi drops the connection for a while." % why}
    ssid = str(body.get("ssid", ""))
    band = body.get("band") or ""
    pw = body.get("password")
    if not (0 < len(ssid.encode()) <= 32) or any(ord(c) < 32 for c in ssid):
        return 400, {"error": "Pick a network from the list."}
    if band not in ("", "bg", "a"):
        return 400, {"error": "bad band"}
    dev = wifi_iface()
    if not dev:
        return 409, {"error": "This Pi has no Wi-Fi."}
    saved = wifi_saved()
    active_uuid = None
    for line in run(["nmcli", "-t", "-f", "UUID,TYPE,DEVICE", "connection", "show", "--active"], timeout=10).splitlines():
        f = nm_split(line)
        if len(f) >= 3 and f[2] == dev:
            active_uuid = f[0]
    made = ""
    if ssid in saved and not pw:                 # a network it knows: use its saved password
        uuid = saved[ssid][1]
        cur_band = run(["nmcli", "-g", "802-11-wireless.band", "connection", "show", uuid], timeout=10).strip()
        if band != cur_band:
            r = subprocess.run(["nmcli", "connection", "modify", "uuid", uuid, "802-11-wireless.band", band],
                               capture_output=True, text=True, timeout=20)
            if r.returncode:
                return 409, {"error": "Couldn't set the band: " + (r.stderr or r.stdout).strip()[-200:]}
        if uuid == active_uuid and band == cur_band:
            return 200, {"ok": True, "msg": "Already connected to %s." % ssid}
    else:
        sec = str(body.get("security", ""))
        if "802.1X" in sec:
            return 400, {"error": "Enterprise (802.1X) networks need more than a password; set those up with nmtui."}
        open_net = sec in ("", "open", "--")
        if not open_net:
            if not isinstance(pw, str) or not (8 <= len(pw) <= 63 and all(32 <= ord(c) < 127 for c in pw)) and \
                    not re.fullmatch(r"[0-9a-fA-F]{64}", pw or ""):
                return 400, {"error": "Wi-Fi passwords are 8 to 63 characters."}
        import uuid as uuidmod
        uuid = str(uuidmod.uuid4())
        name = "kit-" + re.sub(r"[^A-Za-z0-9_.-]", "_", ssid)[:40]
        lines = ["[connection]", "id=%s" % name, "uuid=%s" % uuid, "type=wifi", "interface-name=%s" % dev,
                 "autoconnect=true", "autoconnect-priority=10", "", "[wifi]", "mode=infrastructure",
                 "ssid=" + ";".join(str(b) for b in ssid.encode()) + ";"]
        if band:
            lines.append("band=%s" % band)
        if not open_net:
            km = "sae" if "WPA3" in sec and "WPA2" not in sec else "wpa-psk"
            lines += ["", "[wifi-security]", "key-mgmt=%s" % km, "psk=%s" % keyfile_str(pw)]
        lines += ["", "[ipv4]", "method=auto", "", "[ipv6]", "addr-gen-mode=default", "method=auto", ""]
        made = os.path.join(NM_DIR, name + ".nmconnection")
        old = os.umask(0o077)
        try:
            with open(made, "w") as f:
                f.write("\n".join(lines))
            os.chmod(made, 0o600)
        finally:
            os.umask(old)
        r = subprocess.run(["nmcli", "connection", "load", made], capture_output=True, text=True, timeout=20)
        if r.returncode:
            os.remove(made)
            return 409, {"error": "NetworkManager didn't accept the new network: " + (r.stderr or r.stdout).strip()[-200:]}
    os.makedirs(STATE, exist_ok=True)
    with open(WIFI_SH, "w") as f:
        f.write(WIFI_SCRIPT % {"job": WIFI_JOB})
    with open(WIFI_JOB, "w") as f:
        json.dump({"state": "trying", "msg": "Starting…", "at": int(time.time()), "ssid": ssid}, f)
    cmd = ["systemd-run", "--unit=kit-wifi-%d" % int(time.time()), "--collect", "--setenv=WAIT=%d" % WIFI_WAIT,
           "/bin/sh", WIFI_SH, uuid, active_uuid or "", made]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if r.returncode:
        return 409, {"error": "Couldn't start the change: " + (r.stderr or r.stdout).strip()[-200:]}
    slog("Wi-Fi: changing to %s%s" % (ssid, {"bg": " (2.4 GHz only)", "a": " (5 GHz only)"}.get(band, "")))
    return 200, {"ok": True, "msg": "Changing to %s. The dashboard may drop off for up to 2 minutes; if the new network doesn't "
                                    "work, the Pi goes back to the old one by itself." % ssid}


# ---------- SatNOGS Network ----------
def upcoming(sid):
    # all pages: with more than 25 future observations the nearest ones are on the last page
    data = fetch_all(f"{API}/observations/?ground_station={sid}&status=future&format=json", fresh=True)
    keep = ("id", "start", "end", "tle0", "tle1", "tle2", "norad_cat_id", "max_altitude", "transmitter_mode",
            "transmitter_description", "transmitter_downlink_low", "observer")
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
                                  "is_connected", "is_available", "testing", "owner")}


# ---------- who uses this station: finished observations kept on the Pi ----------
# SatNOGS lists observations 25 at a time, newest first. A year on a busy station is
# ~220 pages, so the history is filled in slowly in the background (USAGE_PAGES per
# round, a round every USAGE_EVERY seconds) and then topped up with the newest pages.
USAGE_FILE = STATE + "/usage.json"
USAGE_DAYS, USAGE_PAGES, USAGE_EVERY, USAGE_RECENT = 366, 8, 1200, 2 * 86400
USAGE_V = 2                                 # 2: also keeps decoded pictures (SSTV etc.) per observation
usage = {"v": USAGE_V, "sid": None, "obs": {}, "pics": {}, "next": None, "done": False, "err": None, "at": 0}
PIC_EXT = re.compile(r"\.(png|jpe?g|gif|bmp)$", re.I)


def iso_ts(t):
    try:
        return calendar.timegm(time.strptime(t[:19], "%Y-%m-%dT%H:%M:%S"))
    except Exception:
        return None


def load_usage():
    try:
        u = json.load(open(USAGE_FILE))
        if isinstance(u.get("obs"), dict) and u.get("v") == USAGE_V:
            usage.update(u)                 # an older file is collected again (it has no pictures)
    except Exception:
        pass


def save_usage():
    try:
        os.makedirs(STATE, exist_ok=True)
        tmp = USAGE_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump({k: usage[k] for k in ("v", "sid", "obs", "pics", "next", "done")}, f, separators=(",", ":"))
        os.replace(tmp, USAGE_FILE)
    except Exception:
        pass


def usage_take(rows, now):
    """Store finished observations: id -> [start, end, observer, status]. Returns the
    oldest start seen on the page."""
    oldest = None
    for o in rows:
        a, b = iso_ts(o.get("start") or ""), iso_ts(o.get("end") or "")
        if a is None or b is None:
            continue
        oldest = a if oldest is None else min(oldest, a)
        if b <= now and (o.get("status") or "") != "future":
            usage["obs"][str(o["id"])] = [int(a), int(b), str(o.get("observer") or "?")[:40], str(o.get("status") or "")[:10]]
            img = [d.get("payload_demod") for d in (o.get("demoddata") or [])
                   if isinstance(d, dict) and str(d.get("payload_demod") or "").startswith(PIC_HOST + "/")
                   and PIC_EXT.search(str(d.get("payload_demod")))]
            if img:
                usage["pics"][str(o["id"])] = {"t": int(a), "sat": (sat_name(o) or "")[:60], "who": str(o.get("observer") or "")[:40], "img": img[:12]}
            dg = o.get("norad_cat_id") in digi["norads"] and digi_conf()["on"]
            tl = str(o.get("norad_cat_id")) in (catalog.get("dec") or {}) and digi_conf()["tlm"]
            if (dg or tl) and b > now - 7 * 86400:
                fr = [d.get("payload_demod") for d in (o.get("demoddata") or [])
                      if isinstance(d, dict) and str(d.get("payload_demod") or "").startswith(PIC_HOST + "/")
                      and not PIC_EXT.search(str(d.get("payload_demod")))]
                if fr:
                    e = {"t": int(a), "urls": fr[:300], "norad": o.get("norad_cat_id"), "sat": (sat_name(o) or "")[:60]}
                    if dg:
                        usage.setdefault("frames", {})[str(o["id"])] = e
                    if tl:                               # telemetry keeps its own list: these aren't digipeater packets
                        usage.setdefault("tframes", {})[str(o["id"])] = e
    return oldest


def usage_round():
    sid = station_id()
    if not sid:
        return
    if usage["sid"] != sid:                 # station changed: start again
        usage.update(sid=sid, obs={}, pics={}, next=None, done=False)
    now, cut = time.time(), time.time() - USAGE_DAYS * 86400
    first = f"{API}/observations/?ground_station={sid}&format=json"
    # 1. newest pages until two days back: new passes, and grades that changed recently
    url, pages = first, 0
    while url and pages < 6:
        rows, nxt = fetch_json(url, fresh=True, want_next=True, marker=url == first)
        pages += 1
        oldest = usage_take(rows, now)
        if oldest is None or oldest < now - USAGE_RECENT:
            break
        url = nxt
    if usage["next"] is None and not usage["done"]:
        usage["next"] = nxt                 # first run: the backfill carries on from here
        if not nxt:
            usage["done"] = True
    # 2. a few older pages, until a year back
    n = 0
    while usage["next"] and not usage["done"] and n < USAGE_PAGES:
        rows, nxt = fetch_json(usage["next"], want_next=True)
        n += 1
        oldest = usage_take(rows, now)
        usage["next"] = nxt
        if not nxt or (oldest is not None and oldest < cut):
            usage["done"], usage["next"] = True, None
    for k in [k for k, v in usage["obs"].items() if v[1] < cut]:
        del usage["obs"][k]
        usage["pics"].pop(k, None)
    for key in ("frames", "tframes"):                  # frame lists are only used for the last week
        for k in [k for k, v in usage.get(key, {}).items() if v["t"] < now - 8 * 86400]:
            del usage[key][k]
    usage["at"], usage["err"] = time.time(), None
    save_usage()


def usage_loop():
    load_usage()
    time.sleep(30)
    while True:
        try:
            usage_round()
        except Exception as e:
            usage["err"] = str(e)[:200]
        # quicker while the year is still being filled in, then hourly
        time.sleep(USAGE_EVERY if not usage["done"] else 3600)


PIC_HOST = "https://s3.eu-central-1.wasabisys.com"   # where SatNOGS keeps observation files


def pictures_report(limit=30):
    """Newest decoded pictures for this station: copies the grader kept on the Pi, plus pictures
    attached to the station's observations on SatNOGS (also ones uploaded by someone else)."""
    by = {}
    try:
        for f in os.listdir(PICTURES):
            m = re.fullmatch(r"data_(\d+)_[A-Za-z0-9._-]*\.(png|jpg)", f)
            if m:
                by.setdefault(m.group(1), {"obs": int(m.group(1)), "local": [], "img": [],
                                           "t": int(os.path.getmtime(os.path.join(PICTURES, f)))})["local"].append(f)
    except OSError:
        pass
    for k, v in usage.get("pics", {}).items():
        e = by.setdefault(k, {"obs": int(k), "local": [], "img": [], "t": v["t"]})
        e.update(sat=v.get("sat"), who=v.get("who"), img=v.get("img", []), t=v["t"])
    out = []
    for e in sorted(by.values(), key=lambda e: e["t"], reverse=True):
        local = sorted(e["local"])
        # a picture kept on the Pi is shown from the Pi; SatNOGS copies cover the rest
        names = {u.rsplit("/", 1)[-1] for u in e["img"]}
        urls = ["/picture/" + f for f in local] + [u for u in e["img"] if u.rsplit("/", 1)[-1] not in set(local)]
        if not local and not names:
            continue
        if not e.get("sat"):                # picture kept on the Pi before SatNOGS lists it: name from the grades
            c = obs_cache.get(str(e["obs"]))
            if c:
                e["sat"] = sat_name(c) or ""
                t = iso_ts(c.get("start") or "")
                e["t"] = int(t) if t else e["t"]
        for u in urls:
            out.append({"obs": e["obs"], "t": e["t"], "sat": e.get("sat") or "", "who": e.get("who") or "", "url": u})
        if len(out) >= limit:
            break
    return {"pictures": out[:limit]}


TO_GRADE = {"res": None, "err": None, "at": 0}


def to_grade(sid):
    """Finished observations on this station that SatNOGS still lists as not graded (only ones
    with a waterfall: without one they can't be graded). Read at most 8 pages. SatNOGS can take
    a long time to answer this question, so it runs in the background (to_grade_loop)."""
    if not sid:
        return None
    n, pages, url, now = 0, 0, f"{API}/observations/?ground_station={sid}&status=unknown&format=json", time.time()
    first = url
    while url and pages < 8:
        rows, url = fetch_json(url, timeout=90, fresh=True, want_next=True, marker=url == first)
        pages += 1
        for o in rows:
            e = iso_ts(o.get("end") or "")
            if o.get("waterfall") and e and e < now:
                n += 1
    return {"n": n, "more": bool(url),
            "link": f"https://network.satnogs.org/observations/?station={sid}&future=0&good=0&bad=0&failed=0"}


def to_grade_loop():
    time.sleep(45)
    while True:
        try:
            TO_GRADE.update(res=to_grade(station_id()), err=None, at=time.time())
        except Exception as e:
            TO_GRADE.update(err=str(e)[:160], at=time.time())     # keep the last good count
        time.sleep(1800)


def to_grade_state():
    r = dict(TO_GRADE["res"] or {})
    if TO_GRADE["err"]:
        r["error"] = TO_GRADE["err"]
    if not r:
        return None                                  # not checked yet
    r["at"] = TO_GRADE["at"]
    return r


def usage_report():
    now = time.time()
    obs = list(usage["obs"].values())
    first = min((o[0] for o in obs), default=None)
    out = {"periods": {}, "done": usage["done"], "since": first, "err": usage["err"], "at": usage["at"]}
    for name, days in (("week", 7), ("month", 30), ("year", 365)):
        t0 = now - days * 86400
        by = {}
        busy = 0
        for a, b, who, st in obs:
            if a < t0:
                continue
            r = by.setdefault(who, {"user": who, "passes": 0, "secs": 0, "good": 0, "rated": 0})
            r["passes"] += 1
            r["secs"] += b - a
            busy += b - a
            if st in ("good", "bad", "failed"):
                r["rated"] += 1
                r["good"] += st == "good"
        rows = sorted(by.values(), key=lambda r: (-r["secs"], -r["passes"], r["user"]))
        complete = usage["done"] or (first is not None and first <= t0)
        out["periods"][name] = {"rows": rows, "busy": busy, "span": days * 86400, "complete": complete,
                                "have_days": round((now - first) / 86400) if first else 0}
    return out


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


def obs_details(ids, budget=2):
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


# The whole SatNOGS DB satellite list, read once a day in the background (about 1.6 MB) and kept
# compactly: norad -> [name, [other names]]. Space-Track's orbit data often still calls a new
# satellite "OBJECT F"; this gives it its real name (JAMX01) everywhere.
CATALOG_FILE = STATE + "/sat-catalog.json"
catalog = {"at": 0, "names": {}}


def load_catalog():
    try:
        c = json.load(open(CATALOG_FILE))
        if isinstance(c.get("names"), dict):
            catalog.update(c)
    except Exception:
        pass


def refresh_catalog():
    d = fetch_json(f"{DB_API}/satellites/?format=json", timeout=120)
    names, decs = {}, {}
    for x in d if isinstance(d, list) else []:
        n, nm = x.get("norad_cat_id"), (x.get("name") or "").strip()
        if not n or not nm:
            continue
        alt = [a.strip() for a in re.split(r"[,;\n]", x.get("names") or "") if a.strip() and a.strip() != nm][:6]
        names[str(n)] = [nm[:60], alt]
        dec = [t.get("decoder") for t in (x.get("telemetries") or []) if isinstance(t, dict) and t.get("decoder")]
        if dec:
            decs[str(n)] = [str(dec[0])[:40], str(x.get("sat_id") or "")[:40]]
    if len(names) < 100:                       # something odd came back: keep what we have
        raise RuntimeError("satellite list looks incomplete (%d)" % len(names))
    catalog.update(at=time.time(), names=names, dec=decs)
    try:
        os.makedirs(STATE, exist_ok=True)
        with open(CATALOG_FILE + ".tmp", "w") as f:
            json.dump(catalog, f, separators=(",", ":"))
        os.replace(CATALOG_FILE + ".tmp", CATALOG_FILE)
    except Exception:
        pass


def catalog_loop():
    load_catalog()
    time.sleep(20)
    while True:
        wait = 3600
        if time.time() - catalog["at"] > 24 * 3600 or "dec" not in catalog:   # older copies lack the decoder names
            try:
                refresh_catalog()
            except Exception:
                wait = 3600                    # try again in an hour
        time.sleep(wait)


def sat_name(o):
    c = catalog["names"].get(str(o.get("norad_cat_id") or ""))
    if c:
        return c[0]
    hit = sat_names.get(str(o.get("norad_cat_id") or ""))
    if hit and hit[0]:
        return hit[0]
    n = (o.get("tle0") or "").strip()
    n = re.sub(r"^0\s+", "", n)          # TLE line-0 names start with "0 "
    if n:
        return n
    return ("NORAD %s" % o["norad_cat_id"]) if o.get("norad_cat_id") else None


def sat_aka(norad, tle0=None):
    """Other names a satellite goes by: DB alternative names and the orbit data's name."""
    c = catalog["names"].get(str(norad))
    out = list(c[1]) if c else []
    t = re.sub(r"^0\s+", "", (tle0 or "").strip())
    if t and c and t not in out and t != c[0]:      # without a DB name, the orbit-data name is the name
        out.append(t)
    return out[:6]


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
    packets = [round(pos(p[0]), 4) for p in (ch.get("both", []) + ch.get("cw", [])) if p]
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


def waterfall_ids():
    """Observation ids whose waterfall picture the grader kept (newest first)."""
    try:
        fs = [f for f in os.listdir(WATERFALLS) if re.fullmatch(r"\d+\.png", f)]
    except OSError:
        return []
    fs.sort(key=lambda f: os.path.getmtime(os.path.join(WATERFALLS, f)), reverse=True)
    return [int(f[:-4]) for f in fs]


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
        "station": cached("station", 300, lambda: station_info(sid)) if sid else None,
        "health": cached("health", 20, health),
        "grader": cached("grader", 15, grader_status),
        "versions": versions(),
        "grsat": grsat_state(),
        "waterfalls": waterfall_ids(),
        "to_grade": to_grade_state(),
        "upcoming": ups,
        "grades": [enrich(g) for g in grades] if grades is not None else None,
        "network": {"ok_at": net["ok_at"], "error": net["error"], "error_at": net["error_at"]},
        "share": share_pill(),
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
    ("satnogs_rot_model", "Rotator model", "rotmodel", "Rotator",
     "Hamlib name: ROT_MODEL_GS232A, ROT_MODEL_GS232B, ROT_MODEL_EASYCOMM2, ROT_MODEL_SPID_ROT2PROG, "
     "or ROT_MODEL_NETROTCTL for a rotctld on the network"),
    ("satnogs_rot_port", "Rotator port", "port", "Rotator", "USB/serial controller: its device, e.g. /dev/ttyUSB0 (the client drives it itself). Network rotctld: host:port, e.g. 192.168.0.100:4533"),
    ("satnogs_rot_baud", "Rotator baud", "baud", "Rotator",
     "Serial speed: must match the controller (it shows it at start-up). Not set: the client uses 19200. Not used for a network rotctld"),
    ("satnogs_rot_flip", "Flip (for 180° elevation rotators)", "bool", "Rotator", ""),
    ("satnogs_rot_threshold", "Tracking step", "rotstep", "Rotator",
     "How far the satellite moves before the rotator follows it. Bigger means fewer motor starts but more pointing "
     "error: just before each move the antenna is up to a whole step behind. Worst-case loss is about 12 x (step / beamwidth)² dB: "
     "on a 70 cm yagi about 40° wide, 6° costs 0.3 dB and 10° 0.75 dB; on a 2 m yagi about 50° wide, 8° costs 0.3 dB. "
     "Not set: the client uses 4°"),
    ("satnogs_artifacts_enabled", "Upload artifacts (raw waterfall data)", "bool", "Artifacts", "Needs the SatNOGS DB token"),
    ("satnogs_artifacts_api_token", "SatNOGS DB API token", "token", "Artifacts", "db.satnogs.org: avatar, Settings, API Token"),
    ("satnogs_keep_artifacts", "Keep artifact files on the station", "bool", "Artifacts", ""),
    ("docker_satnogs_client_image", "SatNOGS client version", "image", "SatNOGS software",
     "Same as satnogs-setup > Advanced > Development > DOCKER_SATNOGS_CLIENT_IMAGE"),
    ("gr_satellites_enabled", "Decode with gr-satellites", "bool", "SatNOGS software",
     "Decodes extra satellites during each pass and uploads the frames to SatNOGS "
     "(satnogs-setup > Advanced > Addons, plus the signal feed it needs)."),
]
# Hamlib model numbers people type, and the names the SatNOGS client needs
ROT_NAMES = {1: "ROT_MODEL_DUMMY", 2: "ROT_MODEL_NETROTCTL", 202: "ROT_MODEL_EASYCOMM2", 204: "ROT_MODEL_EASYCOMM3",
             601: "ROT_MODEL_GS232A", 602: "ROT_MODEL_GS232_GENERIC", 603: "ROT_MODEL_GS232B",
             901: "ROT_MODEL_SPID_ROT2PROG", 902: "ROT_MODEL_SPID_ROT1PROG", 903: "ROT_MODEL_SPID_MD01_ROT2PROG"}
# Settings older SatNOGS setups used; the current one ignores them (shown as harmless leftovers)
OLD_KEYS = {"hamlib_utils_rot_enabled", "hamlib_utils_rot_opts", "hamlib_utils_rig_disabled"}
GRSAT_KEY, GRSAT_FEED = "gr_satellites_enabled", "127.0.0.1"   # radio -> gr-satellites, inside the client container

# Satellites gr-satellites can decode, with the downlink frequencies (kHz) it decodes them on
# (CW left out). From gr-satellites 5.9.0, the version in the SatNOGS client image. gr-satellites
# finds satellites by NORAD number and only hears the slice of radio the station tuned to, so the
# GR tick picks the transmitter on one of these frequencies.
GRSAT_VERSION = "5.9.0"
GRSAT_FREQS = {
    22825: (436795,), 25397: (435225,435325), 26609: (2400200,), 30776: (435103,), 32789: (145867,),
    35933: (435950,), 37224: (437305,), 37855: (437493,), 39090: (437568,), 39136: (435950,), 39381:
    (437425,), 39417: (437356,), 39428: (145870,), 39430: (437250,), 39433: (437325,), 39440:
    (437445,), 39444: (145935,), 39446: (437384,437385), 39472: (437480,), 40012: (437421,), 40014:
    (437445,), 40024: (145865,), 40042: (437675,437676), 40043: (435000,), 40054: (437250,), 40074:
    (145840,), 40377: (437397,), 40378: (437220,), 40379: (437481,), 40654: (145825,), 40903:
    (145640,), 40906: (145770,), 40907: (145835,), 40908: (437200,437225), 40909: (145890,), 40910:
    (145955,), 40911: (145705,), 40912: (145475,), 40926: (435645,), 40927: (437645,), 40928:
    (435645,), 40949: (437250,), 40974: (437375,), 41168: (437485,), 41170: (436400,), 41459:
    (437485,), 41460: (437425,), 41474: (437345,), 41477: (437100,2401200), 41478: (437100,2401200),
    41557: (436445,), 41619: (435950,), 41732: (145970,), 41847: (436500,), 41909: (436200,), 41915:
    (437600,), 42017: (145940,), 42702: (437055,), 42706: (436915,), 42707: (437020,), 42708:
    (435800,), 42714: (436030,), 42718: (437740,), 42721: (437505,), 42723: (436525,), 42724:
    (436420,), 42725: (436510,), 42726: (435900,), 42731: (436330,), 42732: (436600,), 42734:
    (436705,), 42737: (436388,), 42759: (145893,), 42761: (145836,), 42765: (435975,), 42768:
    (437265,), 42775: (437216,), 42776: (435950,), 42784: (436670,), 42789: (437100,), 42790:
    (437240,), 42792: (437325,), 42794: (437505,), 42829: (435950,), 43019: (437095,), 43116:
    (435080,), 43132: (435525,), 43155: (435350,), 43156: (436420,), 43158: (436100,), 43186:
    (435950,), 43187: (435950,), 43188: (435950,), 43189: (435950,), 43192: (435350,), 43199:
    (436375,), 43466: (437300,), 43467: (437325,), 43468: (436500,), 43485: (437250,), 43551:
    (437050,), 43595: (435570,), 43596: (435670,), 43597: (437050,), 43616: (437475,), 43617:
    (437450,), 43666: (436990,), 43669: (435925,), 43693: (437800,), 43700: (10489750,), 43721:
    (437350,), 43728: (437250,), 43738: (437450,), 43743: (437775,), 43758: (437250,), 43768:
    (436600,), 43784: (437275,), 43786: (145860,), 43790: (435200,435800), 43792: (437000,), 43793:
    (437250,), 43798: (437150,), 43803: (145840,), 43804: (437775,), 43805: (436500,), 43814:
    (435275,), 43855: (437560,), 43879: (435700,), 43880: (435600,), 43881: (435700,), 43908:
    (437060,), 43937: (435900,), 44030: (437500,), 44045: (435775,), 44083: (437175,), 44103:
    (436730,), 44109: (437265,), 44332: (436200,), 44352: (437525,), 44355: (145825,437600), 44356:
    (437485,), 44359: (437485,437535), 44365: (437475,), 44369: (437200,), 44392: (436500,), 44393:
    (435700,), 44394: (436250,), 44404: (436000,), 44406: (437525,), 44412: (435950,), 44419:
    (435700,), 44420: (437025,), 44426: (435500,), 44427: (435500,), 44429: (436950,), 44530:
    (435840,), 44830: (437175,), 44832: (437150,), 44854: (436400,), 44878: (437200,), 44881:
    (145890,), 44885: (145900,436100), 45115: (436350,), 45258: (437300,), 45263: (437350,), 45598:
    (437200,), 45857: (436200,), 46274: (437515,), 46276: (437405,), 46280: (435612,), 46287:
    (436100,), 46312: (435450,), 46489: (436600,), 46493: (437000,), 46494: (436700,), 46495:
    (435950,), 46504: (435600,), 46505: (435600,), 46506: (435600,), 46507: (435600,), 46839:
    (437600,), 46921: (437350,), 46922: (436600,), 46923: (435300,), 47309: (437325,), 47314:
    (437800,), 47319: (437150,), 47438: (437020,), 47439: (436250,), 47445: (435600,), 47448:
    (400575,), 47458: (437345,), 47926: (436400,), 47927: (437375,), 47941: (435310,), 47945:
    (437425,), 47950: (145865,), 47951: (437050,), 47952: (435650,), 47954: (437130,), 47959:
    (437025,), 47960: (437850,), 47962: (435800,), 47963: (437125,), 47964: (437345,), 48041:
    (435635,), 48850: (436300,), 48851: (401725,), 48868: (436925,), 48900: (435950,), 48912:
    (437515,), 48943: (436500,), 49016: (436908,), 49017: (437405,), 49069: (435190,), 49263:
    (437250,), 49272: (435810,), 49275: (437075,), 50466: (435725,), 50988: (436400,), 50989:
    (436400,), 50998: (436400,), 50999: (436400,), 51013: (436400,), 51025: (435675,), 51031:
    (436235,), 51044: (436915,), 51062: (436400,), 51063: (436400,), 51069: (436400,), 51074:
    (436650,), 51085: (437325,), 51439: (437365,), 51440: (437285,), 51509: (437710,), 51510:
    (437175,), 51657: (437500,), 51658: (435080,), 52017: (436500,), 52160: (437100,), 52175:
    (436025,), 52188: (437240,), 52191: (437250,), 52192: (437230,), 52738: (436680,), 52766:
    (437125,), 52897: (437485,), 52898: (436028,), 52899: (437490,), 52900: (436500,), 52950:
    (437250,), 53106: (435310,), 53107: (435600,), 53108: (435612,), 53109: (436750,), 53111:
    (436500,), 53308: (437088,), 53310: (437088,), 53311: (437088,), 53312: (437025,), 53313:
    (437012,), 53321: (437088,), 53373: (436050,), 53374: (437550,), 53375: (437700,), 53376:
    (435670,), 53377: (437900,), 53378: (435665,), 53379: (435000,), 53380: (435000,), 53381:
    (437650,), 53382: (435380,), 53383: (435570,), 53384: (437750,), 53385: (436200,), 53386:
    (437800,), 53462: (437280,), 53464: (436680,), 53771: (437365,), 53807: (437500,), 53951:
    (437500,), 54365: (435080,), 54684: (435650,), 55098: (436025,), 55104: (437325,), 55123:
    (437485,), 55124: (436850,), 55181: (145825,), 55182: (437275,), 55563: (437275,), 56181:
    (436900,), 56184: (435800,), 56188: (437250,), 56211: (435200,437410), 56212: (436825,), 56221:
    (436915,), 56315: (436050,), 56744: (437800,), 56745: (436000,), 56746: (436950,), 56749:
    (435450,), 56991: (437500,), 56993: (436720,), 57167: (435870,), 57172: (437625,), 57174:
    (435790,), 57175: (436990,), 57178: (436570,), 57180: (435290,), 57182: (436080,), 57184:
    (435815,), 57187: (437875,), 57189: (437825,), 57190: (437000,), 57195: (435615,), 57203:
    (435485,), 57205: (437600,), 57206: (437050,), 57217: (437100,), 57315: (436250,), 57482:
    (437125,), 57484: (437500,), 57486: (436400,), 58261: (436680,), 58265: (435390,), 58317:
    (435835,), 58342: (435310,), 58470: (436500,), 58471: (437020,), 58472: (437100,), 58595:
    (145980,), 58613: (435130,), 58755: (435950,), 58810: (435950,), 59112: (437025,), 59508:
    (437375,), 60237: (436785,), 60240: (435950,), 60243: (436750,), 60246: (437185,), 60469:
    (400650,), 60527: (400650,), 60952: (437925,), 60956: (437700,), 60957: (437850,), 61045:
    (434100,), 61046: (430500,), 61047: (439500,), 61048: (435900,), 61049: (432300,), 61502:
    (436825,), 61746: (436835,), 61749: (436870,), 61757: (435430,), 61762: (435890,), 61765:
    (435750,437100), 61766: (435750,437050), 61772: (436540,), 61781: (435400,), 61782: (437730,),
    61783: (435750,437050), 61785: (436200,), 62394: (436775,), 62616: (435950,), 62690: (436888,),
    62692: (437780,), 63211: (436200,), 63490: (437780,), 64535: (435400,), 64549: (435400,), 64878:
    (435830,), 64879: (436940,), 64880: (435970,), 64881: (436270,), 64890: (436160,), 64891:
    (436660,), 64892: (435335,), 64893: (435740,), 64894: (436436,), 65732: (437050,), 65942:
    (437375,), 66650: (436500,), 98467: (437125,), 98470: (436300,), 98488: (436300,), 98489:
    (437180,), 98490: (437665,), 98492: (436650,), 98496: (436460,), 98497: (436788,), 98512:
    (436850,), 98537: (437390,), 98563: (436300,), 98639: (436400,), 98640: (436400,), 98641:
    (436400,), 98642: (436400,), 98643: (436400,), 98644: (436400,), 98645: (436400,), 98646:
    (436400,), 98647: (436400,), 98650: (435185,), 98737: (435400,), 98864: (437325,), 99355:
    (437400,), 99504: (436980,), 99505: (436900,), 99999: (435775,)
}


def gr_tx_ok(norad, freq_mhz, mode):
    """Would gr-satellites decode this transmitter? Same frequency (within 5 kHz), not CW."""
    fs = GRSAT_FREQS.get(norad)
    if not fs or not freq_mhz or (mode or "").upper().startswith("CW"):
        return False
    return any(abs(freq_mhz * 1000 - f) <= 5 for f in fs)
CLIENT_KEY = "docker_satnogs_client_image"
KINDS = {f[0]: f[2] for f in FIELDS}
PATTERNS = {
    "int": r"\d{1,6}", "num": r"-?\d+(\.\d+)?", "rate": r"\d+(\.\d+)?([eE]\d+)?",
    "token": r"[0-9a-fA-F]{40}", "device": r"[A-Za-z0-9_=,.:/ -]{1,120}",
    "word": r"[A-Za-z0-9_. -]{1,40}", "rotmodel": r"ROT_MODEL_[A-Z0-9_]+", "baud": r"1200|2400|4800|9600|19200|38400|57600|115200", "rotstep": r"[2-9]|10",
    "port": r"[A-Za-z0-9_.:/-]{1,120}", "opts": r"[A-Za-z0-9_.:/= -]{1,200}",
    "image": r"librespace/satnogs-client:[A-Za-z0-9][A-Za-z0-9._-]{0,60}",
}
RANGES = {"satnogs_station_lat": (-90, 90), "satnogs_station_lon": (-180, 180),
          "satnogs_station_elev": (-500, 9000)}


def yaml_value(raw):
    raw = raw.strip()
    if raw.startswith("!unsafe "):
        raw = raw[8:].strip()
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
        if kind == "rotmodel" and re.fullmatch(r"\d{1,6}", v):
            # the SatNOGS client looks the model up by name; a number makes tracking crash at the
            # start of every pass, so turn the common ones into their names
            if int(v) in ROT_NAMES:
                v = ROT_NAMES[int(v)]
            else:
                errors[k] = "use the Hamlib name (ROT_MODEL_...), not the number: the SatNOGS client only accepts names"
                continue
        if not re.fullmatch(PATTERNS[kind], v):
            errors[k] = "invalid value"
            continue
        if k in RANGES and not (RANGES[k][0] <= float(v) <= RANGES[k][1]):
            errors[k] = "out of range"
            continue
        clean[k] = v
    if GRSAT_KEY in clean and not errors:
        # gr-satellites only receives the signal if the flowgraph sends it (UDP_DUMP_HOST);
        # SatNOGS's default is empty. Set it with the switch; leave a value someone chose themselves.
        cur = (read_config()[0].get("udp_dump_host") or "").strip()
        if clean[GRSAT_KEY] == "true" and not cur:
            clean["udp_dump_host"] = GRSAT_FEED
        elif clean[GRSAT_KEY] == "false" and cur == GRSAT_FEED:
            clean["udp_dump_host"] = None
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
    q = "'" + str(v).replace("'", "''") + "'"
    return "!unsafe " + q if k in UNSAFE_KEYS else q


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
        if kind == "image":
            f["stable"] = (latest.get("pins") or {}).get("librespace/satnogs-client")
            f["dev"] = latest.get("hub_dev")
            f["choices"] = latest.get("hub_tags") or []
        fields.append(f)
    other = sorted(k for k in vals if k not in KINDS and k not in OLD_KEYS and not re.search(r"token|pass|secret|api_key|private", k)
                   and not (k == "udp_dump_host" and vals.get(k) == GRSAT_FEED))
    return {"fields": fields, "other_keys": other, "old_keys": sorted(k for k in vals if k in OLD_KEYS),
            "backups": backups()[:10], "apply": apply_state()}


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


pass_check = {"at": 0, "ups": None, "err": None}


def pass_now(sid, ahead=300):
    """(busy, reason). Busy if an observation is running or starts within `ahead` seconds.
    (None, reason) if the schedule couldn't be read completely: callers treat that as
    "not safe". Answers are reused for 60 s; a failure is never replaced by an old list."""
    with lock:
        fresh = time.time() - pass_check["at"] < 60
        ups, err = pass_check["ups"], pass_check["err"]
    if not fresh:
        try:
            ups, err = upcoming(sid), None
        except Exception as e:
            ups, err = None, str(e)[:200]
        with lock:
            pass_check.update(at=time.time(), ups=ups, err=err)
    if err is not None or ups is None:
        return None, "couldn't check the schedule (%s)" % err
    now = time.time()
    for p in ups:
        s, e = iso_s(p.get("start")), iso_s(p.get("end"))
        if s and e and s - ahead < now < e:
            return True, "%s pass %s" % (p.get("sat") or "a", "in progress" if s <= now
                                          else "starts in under %d minutes" % (ahead // 60))
    return False, ""


# ---------- live pass view (2026.43.0) ----------
# The current or next pass on this station: where the satellite is, its orbit and footprint for the globe,
# the pass on the sky plot, and live azimuth, elevation, range and Doppler. The orbit data comes with each
# scheduled observation from SatNOGS Network, so nothing else is needed (no DB token).
RE_KM, MU = 6378.137, 398600.4418


def _teme_to_ecef(r, jd, fr):
    g = _gmst(jd, fr)
    return (r[0] * math.cos(g) + r[1] * math.sin(g), -r[0] * math.sin(g) + r[1] * math.cos(g), r[2])


def _geodetic(x, y, z):
    a, f = RE_KM, 1 / 298.257223563
    e2 = f * (2 - f)
    lon = math.atan2(y, x)
    p = math.hypot(x, y)
    lat = math.atan2(z, p * (1 - e2))
    for _ in range(4):
        n = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
        h = p / max(math.cos(lat), 1e-9) - n
        lat = math.atan2(z, p * (1 - e2 * n / (n + h)))
    n = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
    return math.degrees(lat), math.degrees(lon), p / max(math.cos(lat), 1e-9) - n


def sat_state(sat, obs, t):
    """(lat, lon, alt km, az, el, range km, range rate km/s) at unix time t, or None."""
    out = []
    for dt in (0.0, 1.0):
        tm = time.gmtime(t + dt)
        jd, fr = jday(tm.tm_year, tm.tm_mon, tm.tm_mday, tm.tm_hour, tm.tm_min, tm.tm_sec + ((t + dt) % 1))
        e, r, _ = sat.sgp4(jd, fr)
        if e:
            return None
        out.append(_teme_to_ecef(r, jd, fr))
    (x, y, z), (x1, y1, z1) = out
    la, lo, (ox, oy, oz) = obs
    def topo(x, y, z):
        dx, dy, dz = x - ox, y - oy, z - oz
        east = -math.sin(lo) * dx + math.cos(lo) * dy
        north = -math.sin(la) * math.cos(lo) * dx - math.sin(la) * math.sin(lo) * dy + math.cos(la) * dz
        up = math.cos(la) * math.cos(lo) * dx + math.cos(la) * math.sin(lo) * dy + math.sin(la) * dz
        rng = math.sqrt(dx * dx + dy * dy + dz * dz)
        return (math.degrees(math.atan2(east, north)) % 360, math.degrees(math.atan2(up, math.hypot(east, north))), rng)
    az, el, rng = topo(x, y, z)
    rng1 = topo(x1, y1, z1)[2]
    lat, lon, alt = _geodetic(x, y, z)
    return lat, lon, alt, az, el, rng, rng1 - rng


def orbit_elements(sat):
    n = sat.no_kozai / 60.0                                   # rad/s
    a = (MU / (n * n)) ** (1 / 3)
    e = sat.ecco
    ep = (sat.jdsatepoch + sat.jdsatepochF - 2440587.5) * 86400
    return {"perigee_km": round(a * (1 - e) - RE_KM), "apogee_km": round(a * (1 + e) - RE_KM),
            "incl_deg": round(math.degrees(sat.inclo), 1), "period_min": round(2 * math.pi / n / 60, 1),
            "epoch": int(ep)}


def live_view():
    if not HAVE_SGP4:
        return {"error": "The live pass view needs python3-sgp4: sudo apt install python3-sgp4"}
    sid = station_id()
    busy, why = pass_now(sid, 0)
    with lock:
        ups = list(pass_check["ups"] or [])
    now = time.time()
    cur = next((p for p in ups if iso_s(p.get("start")) and iso_s(p["start"]) <= now < iso_s(p.get("end") or "") ), None)
    nxt = None if cur else next((p for p in ups if (iso_s(p.get("start")) or 0) > now), None)
    o = cur or nxt
    if not o:
        return {"state": "none"}
    if not (o.get("tle1") and o.get("tle2")):
        return {"state": "none", "error": "no orbit data with the next observation"}
    meta = station_meta(sid)
    lat, lng, alt = meta.get("lat"), meta.get("lon"), meta.get("alt") or 0
    obs = _observer(lat, lng, alt)
    sat = Satrec.twoline2rv(o["tle1"], o["tle2"])
    el_ = orbit_elements(sat)
    s, e = iso_s(o["start"]), iso_s(o["end"])
    period = el_["period_min"] * 60
    centre = min(max(now, s - period / 2), e + period / 2) if cur else s
    track, alts = [], []
    t = centre - period * 0.55
    while t <= centre + period * 0.55:                       # a little over one orbit, every 30 s
        st = sat_state(sat, obs, t)
        if st:
            track.append([int(t), round(st[0], 2), round(st[1], 2), round(st[2])])
            alts.append(st[2])
        t += 30
    if len(alts) > 20:                                       # lowest and highest above the real (flattened) Earth,
        el_["perigee_km"], el_["apogee_km"] = round(min(alts)), round(max(alts))   # the same ground the "km up" figure uses
    sky = []
    t = s
    while t <= e + 1:                                        # the pass on the sky, every 5 s
        st = sat_state(sat, obs, t)
        if st:
            sky.append([int(t), round(st[3], 1), round(st[4], 1), round(st[5], 1), round(st[6], 4)])
        t += 5
    f = o.get("transmitter_downlink_low")
    return {"state": "now" if cur else "next", "id": o.get("id"), "sat": o.get("sat"), "norad": o.get("norad_cat_id"),
            "mode": o.get("transmitter_mode"), "tx": o.get("transmitter_description"), "freq": f,
            "start": s, "end": e, "max_el": o.get("max_altitude"), "observer": o.get("observer"),
            "station": {"lat": lat, "lon": lng, "alt": alt, "min_el": meta.get("min_horizon")},
            "elements": el_, "track": track, "sky": sky, "now": int(now)}


# ---------- scheduler: find passes and schedule them on SatNOGS Network ----------
# Pass prediction uses SGP4 (Debian package python3-sgp4) with TLEs and transmitters
# from SatNOGS DB (needs the DB API token, the same one used for artifacts).
# Observations are created with the station's own Network API token. Both tokens are
# read from config.yml on the Pi and never sent to the browser.
import math
try:
    from sgp4.api import Satrec, jday
    HAVE_SGP4 = True
except Exception:  # pragma: no cover
    HAVE_SGP4 = False

DB = "https://db.satnogs.org/api"
NET = "https://network.satnogs.org/api"
SCHED_FILE = STATE + "/scheduler.json"
sched = {"busy": False, "what": "", "found": None, "found_at": None, "found_station": None,
         "error": None, "log": [], "last_auto": None}
sched_cfg_lock = threading.Lock()


def sched_cfg():
    d = {"auto": False, "hours": 2, "min_el": 20, "priorities": [], "favs": [], "guard_find": None, "skip_rare": True}
    try:
        d.update(json.load(open(SCHED_FILE)))
    except Exception:
        pass
    return d


def save_sched_cfg(c):
    os.makedirs(STATE, exist_ok=True)
    tmp = SCHED_FILE + ".tmp"
    json.dump(c, open(tmp, "w"))
    os.chmod(tmp, 0o600)
    os.replace(tmp, SCHED_FILE)


def slog(msg):
    with lock:
        sched["log"].insert(0, [time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), msg])
        del sched["log"][50:]


def http_json(url, token=None, body=None, timeout=60, method=None):
    """GET (or POST JSON, or `method`) with an optional SatNOGS token. Returns (status, data)."""
    hdrs = dict(UA)
    if token:
        hdrs["Authorization"] = "Token " + token
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method or ("POST" if body is not None else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw.decode("utf-8", "replace")[:500]


def tokens():
    vals, _ = read_config()
    return vals.get("satnogs_api_token", ""), vals.get("satnogs_artifacts_api_token", "")


def db_cached(name, path, max_age=6 * 3600):
    """SatNOGS DB data cached on the Pi for 6 hours."""
    f = STATE + "/db-%s.json" % name
    try:
        if time.time() - os.path.getmtime(f) < max_age:
            return json.load(open(f))
    except Exception:
        pass
    _, dbtok = tokens()
    if not dbtok:
        raise RuntimeError("No SatNOGS DB API token. Add it in Settings (Artifacts, SatNOGS DB API token).")
    st, data = http_json(DB + path, dbtok, timeout=120)
    if st != 200 or not isinstance(data, list):
        raise RuntimeError("SatNOGS DB %s answered %s" % (name, st))
    os.makedirs(STATE, exist_ok=True)
    json.dump(data, open(f + ".tmp", "w"))
    os.replace(f + ".tmp", f)
    return data


def meta_of(d):
    """What the pass finder needs from a SatNOGS station record."""
    return {"id": d.get("id"), "name": d.get("name") or "", "owner": d.get("owner") or "",
            "lat": d["lat"], "lon": d["lng"], "alt": d.get("altitude") or 0,
            "min_horizon": d.get("min_horizon") or 0, "min_culmination": d.get("min_culmination") or 0,
            "antennas": [[a["frequency"], a["frequency_max"]] for a in d.get("antenna", [])
                         if a.get("frequency") and a.get("frequency_max")]}


def station_meta(sid):
    def get():
        # Read it without the token first: SatNOGS has been seen answering signed-in requests
        # with an old copy of the station (a changed antenna still showed the old range).
        st, d = http_json("%s/stations/?id=%s&format=json" % (NET, sid))
        if (st != 200 or not d) and net_token():
            st, d = http_json("%s/stations/?id=%s&format=json" % (NET, sid), net_token())
        if st != 200 or not d:
            raise RuntimeError("couldn't read station %s from SatNOGS Network" % sid)
        return meta_of(d[0])
    return cached("station_meta:%s" % sid, 3600, get)


def green_stations():
    """Stations other SatNOGS users may schedule on: online, available, not testing.
    One request for all of them (about 300 stations, ~280 KB), kept for 30 minutes."""
    def get():
        d = fetch_json(NET + "/stations/?format=json&status=online")
        if not isinstance(d, list):
            raise RuntimeError("SatNOGS sent an unexpected station list")
        out = []
        for x in d:
            if x.get("status") != "Online" or not x.get("is_available") or x.get("testing"):
                continue
            try:
                m = meta_of(x)
            except (KeyError, TypeError):
                continue
            if not m["antennas"]:
                continue
            m.update(future=x.get("future_observations") or 0, target=x.get("target_utilization"),
                     success=x.get("success_rate"), qth=x.get("qthlocator") or "")
            out.append(m)
        return out
    v = cached("green_stations", 1800, get)
    if isinstance(v, dict) and v.get("error"):
        raise RuntimeError(v["error"])
    return v


def km_between(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(h)))


def band_names(ants):
    names = []
    for lo, hi in ants:
        for nm, a, b in (("VHF", 30e6, 300e6), ("UHF", 300e6, 1e9), ("L", 1e9, 2e9), ("S", 2e9, 4e9), ("X", 8e9, 12e9)):
            if lo < b and hi > a and nm not in names:
                names.append(nm)
    return "/".join(names)


def other_station(sid):
    """A station you may schedule on, from the green list, or an error explaining why not."""
    for m in green_stations():
        if str(m["id"]) == str(sid):
            return m
    raise RuntimeError("Station %s isn't available for scheduling right now: SatNOGS only allows "
                       "stations that are online, available and not in testing." % sid)


def sched_stations():
    """The drop-down: green stations (favourites first), with distance and bands."""
    me = station_meta(station_id())
    if isinstance(me, dict) and me.get("error"):
        raise RuntimeError(me["error"])
    green = green_stations()
    favs = [int(x) for x in sched_cfg().get("favs", [])]
    rows = []
    for m in green:
        if str(m["id"]) == str(station_id()):
            continue
        rows.append({"id": m["id"], "name": m["name"], "owner": m["owner"], "km": round(km_between(me, m)),
                     "bands": band_names(m["antennas"]), "future": m["future"], "target": m["target"],
                     "success": m["success"], "qth": m["qth"], "fav": m["id"] in favs, "mine": m["owner"] == me["owner"]})
    rows.sort(key=lambda r: (not r["fav"], r["km"]))
    # SatNOGS: scheduling on other stations needs one of your own stations online (green)
    can = any(m["owner"] == me["owner"] for m in green) if me["owner"] else True
    gone = [f for f in favs if not any(r["id"] == f for r in rows)]
    return {"stations": rows, "me": me["owner"], "can_others": can, "favs_offline": gone}


# What a transmitter is for, read from its SatNOGS DB mode and description. Used by Find passes
# "Type" and shown on each pass. Rules in one place so a satellite that's missed is easy to add.
TX_KINDS = ("sstv", "digi", "voice", "data", "cw")
LIGHT_KINDS = ("sstv", "digi")          # few satellites: searched like a handful of picked ones


# ---------- how often each transmitter is heard (2026.45.0) ----------
# SatNOGS Network keeps Good / Bad / not-yet-graded counts for every transmitter over its whole life
# (the bar on its scheduling page): one download of about 1 MB for all of them, refreshed daily.
# This station's own graded passes (the kit's grader) count for more where there are enough of them.
TXSTATS_FILE = STATE + "/net-txstats.json"
DEAD_RATE, MIN_VETTED, MIN_HERE = 0.10, 20, 3


def tx_stats():
    """{transmitter uuid: [good, bad, unknown, total]}; {} if SatNOGS can't be reached and nothing is saved."""
    try:
        if time.time() - os.path.getmtime(TXSTATS_FILE) < 86400:
            return json.load(open(TXSTATS_FILE))
    except (OSError, ValueError):
        pass
    try:
        st, data = http_json(NET + "/transmitters/?format=json", timeout=120)
        if st == 200 and isinstance(data, list):
            out = {}
            for x in data:
                c = x.get("stats") or {}
                if x.get("uuid"):
                    out[x["uuid"]] = [int(c.get("good_count") or 0), int(c.get("bad_count") or 0),
                                      int(c.get("unknown_count") or 0), int(c.get("total_count") or 0)]
            os.makedirs(STATE, exist_ok=True)
            json.dump(out, open(TXSTATS_FILE + ".tmp", "w"))
            os.replace(TXSTATS_FILE + ".tmp", TXSTATS_FILE)
            return out
    except Exception:
        pass
    try:
        return json.load(open(TXSTATS_FILE))           # an old copy is better than nothing
    except (OSError, ValueError):
        return {}


def own_record():
    """{norad: [passes with a signal, passes graded]} from this station's grader (last 500 grades)."""
    out = {}
    for g in read_grades(500) or []:
        n = (obs_cache.get(str(g.get("obs_id"))) or {}).get("norad_cat_id")
        v = g.get("verdict")
        if not n or v not in ("signal", "possible", "no_signal"):
            continue
        r = out.setdefault(n, [0, 0])
        r[0] += v == "signal"
        r[1] += 1
    return out


def rarely_heard(net, here):
    """True when a transmitter is very seldom heard: by this station's own record if it has tried the
    satellite at least MIN_HERE times, else by SatNOGS's graded observations (at least MIN_VETTED)."""
    if here and here[1] >= MIN_HERE:
        return here[0] / here[1] < DEAD_RATE
    if net and net[0] + net[1] >= MIN_VETTED:
        return net[0] / (net[0] + net[1]) < DEAD_RATE
    return False


def refused_set(sid):
    """Transmitters SatNOGS refused permission for on station sid (remembered 30 days)."""
    now, out = time.time(), set()
    for k, t in (sched_cfg().get("refused") or {}).items():
        st, _, uuid = k.partition("|")
        if st == str(sid) and now - t < 30 * 86400:
            out.add(uuid)
    return out


def remember_refusals(sid, pairs):
    """pairs: [(transmitter uuid, SatNOGS's reason)]. Only refusals that will happen again are kept."""
    keep = [u for u, why in pairs if re.search(r"permission", str(why), re.I)]
    if not keep:
        return
    with sched_cfg_lock:
        c = sched_cfg()
        r = {k: t for k, t in (c.get("refused") or {}).items() if time.time() - t < 30 * 86400}
        for u in keep:
            r["%s|%s" % (sid, u)] = int(time.time())
        c["refused"] = r
        save_sched_cfg(c)


def tx_kind(t):
    d, m = str(t.get("desc") or t.get("description") or "").lower(), str(t.get("mode") or "").upper()
    if m == "SSTV" or re.search(r"sstv|robot ?(36|72)|\bpd ?(50|90|120|160|180|240)\b|martin|scottie", d):
        return "sstv"
    if re.search(r"digi|aprs", d) and not re.search(r"voice", d) and m not in ("FM", "FMN", "SSB", "USB", "LSB", "CW"):
        return "digi"
    if m in ("FM", "FMN", "SSB", "USB", "LSB") or re.search(r"repeater|voice|transponder|linear", d):
        return "voice"
    if m == "CW":
        return "cw"
    return "data"


def candidates(meta=None):
    """Satellites with an active transmitter in the station's antenna range and a TLE."""
    other = meta is not None
    if meta is None:
        meta = station_meta(station_id())
    if isinstance(meta, dict) and meta.get("error"):
        raise RuntimeError(meta["error"])
    tles = {}
    for t in db_cached("tle", "/tle/?format=json"):
        if t.get("norad_cat_id") and t.get("tle1") and t.get("tle2"):
            tles[t["norad_cat_id"]] = t
    sats = {}
    stats, here = tx_stats(), ({} if other else own_record())
    refused = refused_set(meta.get("id") if other else station_id())
    mc = None if other else meteor_conf()
    m_sats = set(mc["sats"]) if mc and mc["on"] else set()
    for x in db_cached("transmitters", "/transmitters/?format=json"):
        f, n = x.get("downlink_low"), x.get("norad_cat_id")
        if (not f or n not in tles or not x.get("alive") or x.get("status") != "active"
                or x.get("type") not in ("Transmitter", "Transceiver")):
            continue
        if not any(lo <= f <= hi for lo, hi in meta["antennas"]):
            continue
        fv = bool(x.get("frequency_violation"))
        if fv and other:
            continue                      # SatNOGS won't let you schedule these on other people's stations
        s = sats.setdefault(n, {"norad": n, "name": sat_name({"norad_cat_id": n, "tle0": tles[n].get("tle0")}),
                                "aka": sat_aka(n, tles[n].get("tle0")),
                                "tle": [tles[n]["tle1"], tles[n]["tle2"]], "tx": []})
        s["tx"].append({"uuid": x["uuid"], "desc": ("frequency violator · " if fv else "") + (x.get("description") or ""),
                        "mode": x.get("mode") or "", "freq": round(f / 1e6, 3), "fv": fv,
                        "gr": gr_tx_ok(n, f / 1e6, x.get("mode"))})
        t = s["tx"][-1]
        t["kind"] = tx_kind(x)
        net = stats.get(x["uuid"])
        if net:
            t["net"] = net
        t["new"] = not net or net[3] < MIN_VETTED
        t["rare"] = rarely_heard(net, here.get(n))
        if n in m_sats and re.search(r"IQ recording", x.get("description") or "", re.I):
            t["iq"] = True                # Meteor pictures: the one wide enough for SatDump
            t["rare"] = False
            t["desc"] = "Meteor pictures · " + t["desc"]
        if x["uuid"] in refused:
            t["refused"] = True
        if here.get(n):
            s["here"] = here[n]
    return meta, sats


def _gmst(jd, fr):
    t = ((jd - 2451545.0) + fr) / 36525.0
    g = (67310.54841 + (876600.0 * 3600 + 8640184.812866) * t + 0.093104 * t * t - 6.2e-6 * t ** 3)
    return math.radians((g % 86400) / 240.0)


def _observer(lat, lon, alt_m):
    a, f = 6378.137, 1 / 298.257223563
    e2 = f * (2 - f)
    la, lo = math.radians(lat), math.radians(lon)
    n = a / math.sqrt(1 - e2 * math.sin(la) ** 2)
    h = alt_m / 1000.0
    return (la, lo, ((n + h) * math.cos(la) * math.cos(lo), (n + h) * math.cos(la) * math.sin(lo),
                     (n * (1 - e2) + h) * math.sin(la)))


def elevation(sat, obs, t):
    """Elevation in degrees of a satellite at unix time t (None if SGP4 fails)."""
    tm = time.gmtime(t)
    jd, fr = jday(tm.tm_year, tm.tm_mon, tm.tm_mday, tm.tm_hour, tm.tm_min, tm.tm_sec + (t % 1))
    e, r, _ = sat.sgp4(jd, fr)
    if e:
        return None
    g = _gmst(jd, fr)
    x = r[0] * math.cos(g) + r[1] * math.sin(g)
    y = -r[0] * math.sin(g) + r[1] * math.cos(g)
    z = r[2]
    la, lo, (ox, oy, oz) = obs
    dx, dy, dz = x - ox, y - oy, z - oz
    east = -math.sin(lo) * dx + math.cos(lo) * dy
    north = -math.sin(la) * math.cos(lo) * dx - math.sin(la) * math.sin(lo) * dy + math.cos(la) * dz
    up = math.cos(la) * math.cos(lo) * dx + math.cos(la) * math.sin(lo) * dy + math.sin(la) * dz
    return math.degrees(math.atan2(up, math.hypot(east, north)))


def find_sat_passes(tle, obs, t0, t1, horizon, step=60):
    sat = Satrec.twoline2rv(tle[0], tle[1])
    out, t, prev = [], t0, None
    rise = None
    while t <= t1:
        el = elevation(sat, obs, t)
        if el is None:
            return out
        up = el >= horizon
        if up and rise is None:
            rise = _edge(sat, obs, t - step, t, horizon, True) if prev is not None else t
        if not up and rise is not None:
            setv = _edge(sat, obs, t - step, t, horizon, False)
            out.append((rise, setv))
            rise = None
        prev, t = el, t + step
    if rise is not None:
        out.append((rise, t1))
    res = []
    for a, b in out:
        mx = max(elevation(sat, obs, a + k * (b - a) / 20.0) or 0 for k in range(21))
        res.append((a, b, mx))
    return res


def _edge(sat, obs, a, b, horizon, rising):
    for _ in range(6):                       # bisect to ~1 s
        m = (a + b) / 2
        up = (elevation(sat, obs, m) or -90) >= horizon
        if up == rising:
            b = m
        else:
            a = m
    return b if rising else a


def existing_obs(sid):
    if str(sid) == str(station_id()):
        with lock:
            fresh = time.time() - pass_check["at"] < 60 and pass_check["err"] is None and pass_check["ups"] is not None
            ups = pass_check["ups"]
        if fresh:                         # the pass check read the full list seconds ago: reuse it
            return [(iso_s(o["start"]), iso_s(o["end"]), obs_brief(o)) for o in ups]
    try:
        d = fetch_all("%s/observations/?ground_station=%s&status=future&format=json" % (NET, sid), fresh=True)
    except Exception as e:
        raise RuntimeError("couldn't read this station's scheduled observations (%s)" % e)
    return [(iso_s(o["start"]), iso_s(o["end"]), obs_brief(o)) for o in d]


def busy_obs(sid):
    """This station's scheduled passes, plus those of a station sharing its rotator (shared rotator >
    Linked station): one rotator can only point one way."""
    out = existing_obs(sid)
    ln = linked_station() if str(sid) == str(station_id()) else None
    if ln and str(ln) != str(sid):
        out += [(a, b, dict(info, station=ln)) for a, b, info in existing_obs(ln)]
    return out


def obs_brief(o):
    """What the Delete button needs to say about a scheduled observation."""
    return {"id": o.get("id"), "observer": o.get("observer") or "", "start": o.get("start"),
            "sat": o.get("sat") or sat_name(o)}


# SatNOGS Network only accepts observations that end within about 48 hours ("at most 2895 minutes
# from now", December 2026), so searches stop there.
NET_AHEAD = 48 * 3600


def compute_passes(hours, min_el, norads=None, target=None, kind=None, skip_rare=False):
    """Passes for this station, or for another station `target` (a green_stations() entry).
    With `kind`, only satellites with a transmitter of that type (see tx_kind). With skip_rare,
    transmitters that are rarely heard or that SatNOGS refused on that station are left out
    (and satellites left with none)."""
    meta, sats = candidates(target)
    if skip_rare:
        for n in list(sats):
            sats[n]["tx"] = [t for t in sats[n]["tx"] if not t.get("rare") and not t.get("refused")]
            if not sats[n]["tx"]:
                del sats[n]
    if norads is not None:
        sats = {n: s for n, s in sats.items() if n in norads}
    if kind:
        sats = {n: s for n, s in sats.items() if any(t.get("kind") == kind for t in s["tx"])}
    obs = _observer(meta["lat"], meta["lon"], meta["alt"])
    now = time.time()
    t0, t1 = now + 10 * 60, now + hours * 3600
    last_end = now + NET_AHEAD - 600          # SatNOGS refuses observations ending later than this
    busy = busy_obs(target["id"] if target else station_id())
    min_max = max(min_el, meta["min_culmination"])
    found = []
    for n, s in sats.items():
        try:
            ps = find_sat_passes(s["tle"], obs, t0 - 1800, t1, meta["min_horizon"])
        except Exception:
            continue
        for a, b, mx in ps:
            a, b = a + 10, b - 10            # a little inside SatNOGS's own pass window
            if a < t0 or b - a < 180 or mx < min_max or a > t1 or b > last_end:   # SatNOGS needs at least 3 minutes
                continue
            hits = [info for s0, e, info in busy if a < e + 60 and b > s0 - 60]
            p = {"norad": n, "name": s["name"], "tx": s["tx"], "start": iso(a), "end": iso(b),
                 "max_el": round(mx), "mins": round((b - a) / 60), "conflict": bool(hits)}
            if s.get("here"):
                p["here"] = s["here"]
            if hits and not target:          # own station: the page can offer to delete what's in the way
                p["clash"] = hits[:4]
            found.append(p)
    found.sort(key=lambda p: p["start"])
    return found


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


OTHER_FILE = STATE + "/other-observations.json"
OTHER_MAX_BATCH = 20                  # be a polite guest: at most this many per Schedule click


other_lock = threading.Lock()


def other_record(add=None):
    with other_lock:
        try:
            rec = json.load(open(OTHER_FILE))
        except Exception:
            rec = []
        if add:
            rec = (add + rec)[:200]
            os.makedirs(STATE, exist_ok=True)
            json.dump(rec, open(OTHER_FILE + ".tmp", "w"))
            os.replace(OTHER_FILE + ".tmp", OTHER_FILE)
    return rec


FINAL = ("good", "bad", "failed")
other_lookup = [0.0]


def other_obs_view():
    """Observations scheduled from this dashboard on other stations: recent and upcoming.
    Only finished ones without a final result are looked up (at most 5 every 10 minutes),
    and each result is saved, so this costs SatNOGS very few requests."""
    rec = other_record()
    now = time.time()
    if now - other_lookup[0] >= 600:
        other_lookup[0] = now
        todo = [r for r in rec if r.get("id") and iso_s(r["end"]) < now - 120
                and iso_s(r["end"]) > now - 3 * 86400 and r.get("status") not in FINAL][:5]
        changed = False
        for r in todo:
            try:
                d = fetch_json("%s/observations/%s/?format=json" % (NET, r["id"]))
                r["status"] = d.get("status") or r.get("status") or ""
                changed = True
            except Exception:
                break                         # network trouble or rate limit: try later
        if changed:
            with other_lock:
                os.makedirs(STATE, exist_ok=True)
                json.dump(rec, open(OTHER_FILE + ".tmp", "w"))
                os.replace(OTHER_FILE + ".tmp", OTHER_FILE)
    out = []
    for r in rec:
        if iso_s(r["end"]) < now - 3 * 86400:
            continue
        row = dict(r)
        if iso_s(r["end"]) > now - 120 and not r.get("status"):
            row["status"] = "future"
        out.append(row)
    return out[:30]


def _why(err):
    if isinstance(err, dict):
        return "; ".join(" ".join(map(str, v)) if isinstance(v, list) else str(v) for v in err.values())
    return str(err)[:200]


def delete_obs(obs_id):
    """Delete a future observation on THIS station (as the station owner can on the SatNOGS
    site). Returns (ok, message). Only ever called after the person confirmed it on the page."""
    nettok, _ = tokens()
    if not nettok:
        return False, "No SatNOGS Network API token in Settings."
    sid = station_id()
    st, o = http_json("%s/observations/%d/?format=json" % (NET, obs_id), timeout=30)
    if st != 200 or not isinstance(o, dict):
        return False, "Couldn't read observation #%d from SatNOGS (%s)." % (obs_id, st)
    if str(o.get("ground_station")) not in (str(sid), str(linked_station() or "")):
        return False, "Observation #%d isn't on this station (or the one sharing its rotator); only those can be deleted here." % obs_id
    start = iso_s(o.get("start") or "")
    if o.get("status") != "future" or not start or start < time.time() + 60:
        return False, "Observation #%d has started (or starts within a minute), so SatNOGS won't delete it." % obs_id
    st, r = http_json("%s/observations/%d/" % (NET, obs_id), nettok, timeout=30, method="DELETE")
    if st in (200, 204):
        with lock:
            pass_check["at"] = 0             # the schedule changed: read it again
        slog("Deleted observation #%d (%s, scheduled by %s, %s)"
             % (obs_id, sat_name(o), o.get("observer") or "?", (o.get("start") or "")[:16].replace("T", " ")))
        return True, "Deleted #%d." % obs_id
    detail = r.get("detail") if isinstance(r, dict) else str(r)[:200]
    return False, "SatNOGS refused to delete #%d (%s): %s" % (obs_id, st, detail)


def schedule_obs(items, target=None):
    """items: [{norad, tx, start, end}] -> (ok_count, message). target: another station.
    SatNOGS refuses a whole batch if one observation isn't allowed (for example a
    frequency-violator satellite), so after a refusal the rest are sent again: the
    ones SatNOGS didn't object to as a batch, or, if it gave no per-pass answer,
    one at a time (at most OTHER_MAX_BATCH of them)."""
    nettok, _ = tokens()
    if not nettok:
        return 0, "No Network API token in this station's settings."
    sid = int(target["id"]) if target else int(station_id())
    if target and len(items) > OTHER_MAX_BATCH:
        return 0, "At most %d observations at a time on someone else's station." % OTHER_MAX_BATCH
    names = {(p["norad"], p["start"]): p["name"] for p in (sched.get("found") or [])}
    label = lambda it: "%s at %s UTC" % (names.get((it["norad"], it["start"]), "NORAD %s" % it["norad"]), it["start"][11:16])
    # SatNOGS Network wants "YYYY-MM-DD HH:MM:SS" (UTC), not ISO "…T…Z"
    net_t = lambda t: t.replace("T", " ").rstrip("Z")

    def send(batch):
        body = [{"ground_station": sid, "transmitter_uuid": i["tx"], "start": net_t(i["start"]),
                 "end": net_t(i["end"])} for i in batch]
        return http_json(NET + "/observations/", nettok, body)

    done, refused = [], []                 # done: (item, created observation)

    def took(batch, d):
        made = d if isinstance(d, list) and len(d) == len(batch) else [{}] * len(batch)
        done.extend(zip(batch, made))

    def one_by_one(batch):
        cap = OTHER_MAX_BATCH if target else 50
        for it in batch[:cap]:
            st1, d1 = send([it])
            if st1 in (200, 201):
                took([it], d1)
            else:
                refused.append((it, _why(d1)))
            time.sleep(0.3)
        refused.extend((it, "not tried: too many to retry one by one") for it in batch[cap:])

    def attempt(batch):
        st, d = send(batch)
        if st in (200, 201):
            took(batch, d)
            return
        slog("SatNOGS answered HTTP %s to %d pass%s: %s" % (st, len(batch), "" if len(batch) == 1 else "es", _why(d)[:160]))
        if len(batch) == 1:
            refused.append((batch[0], _why(d) if d else "HTTP %s" % st))
        elif isinstance(d, list) and len(d) == len(batch) and not all(d):
            # one answer per pass and some passed: send those again, the others are refused
            ok = [it for it, err in zip(batch, d) if not err]
            refused.extend((it, _why(err)) for it, err in zip(batch, d) if err)
            attempt(ok)
        else:
            # refused as a whole (SatNOGS checks some limits on the whole request): one at a time
            one_by_one(batch)

    # Frequency-violator satellites have a scheduling limit SatNOGS checks on the whole request,
    # so one over its limit would sink every pass sent with it: send those passes on their own.
    fv = {t["uuid"] for p in (sched.get("found") or []) for t in p.get("tx", []) if t.get("fv")}
    normal = [it for it in items if it["tx"] not in fv]
    if normal:
        attempt(normal)
    for it in items:
        if it["tx"] in fv:
            attempt([it])
            time.sleep(0.3)
    remember_refusals(sid, [(it["tx"], why) for it, why in refused])
    n = len(done)
    if n:
        if target:
            other_record([{"id": (o or {}).get("id"), "station": sid, "station_name": target["name"],
                           "owner": target["owner"], "norad": it["norad"], "name": names.get((it["norad"], it["start"]), "NORAD %s" % it["norad"]),
                           "start": it["start"], "end": it["end"]} for it, o in done])
        else:
            with lock:
                cache.pop("upcoming", None)
                pass_check["at"] = 0
    where = " on station %s (%s)" % (sid, target["name"]) if target else ""
    msg = "Scheduled %d observation%s%s." % (n, "" if n == 1 else "s", where) if n else "SatNOGS refused, nothing was scheduled%s." % where
    if refused:
        msg += " Refused: " + " | ".join("%s: %s" % (label(it), why) for it, why in refused)[:600]
    return n, msg


def grsat_state():
    """Is the gr-satellites add-on on, and will it actually get the radio's signal?"""
    try:
        v = read_config()[0]
    except Exception:
        return None
    on = as_bool(v.get(GRSAT_KEY, "false"))
    return {"on": on, "feed": bool((v.get("udp_dump_host") or "").strip())}


def light_pi():
    """Pi 3 and older (or unknown): finding passes can disturb a recording, so pause by default."""
    model = (cached("health", 20, health) or {}).get("model") or ""
    m = re.search(r"Raspberry Pi (\d+)", model)
    return not (m and int(m.group(1)) >= 4)


def guard_find():
    g = sched_cfg().get("guard_find")
    return light_pi() if g is None else bool(g)


def sched_guard():
    """Don't calculate passes during, or just before, an observation. On by default on a
    Pi 3 (it protects recordings); optional on a Pi 4 or 5. Settings' own check is separate."""
    if not guard_find():
        return None
    busy, why = pass_now(station_id())
    if busy:
        return "Not now: " + why + ". Try again after it."
    if busy is None:                     # couldn't check: safer to wait than to risk a recording
        return "Not now: " + why + ". Will try again later."
    return None


def run_job(what, fn):
    with lock:
        if sched["busy"]:
            return False
        sched.update(busy=True, what=what, error=None)

    def go():
        try:
            fn()
        except Exception as e:
            with lock:
                sched["error"] = str(e)[:300]
            slog("%s failed: %s" % (what, str(e)[:200]))
        finally:
            with lock:
                sched.update(busy=False, what="")
    threading.Thread(target=go, daemon=True).start()
    return True


PRETICK_MAX = 10


def first_tx(txs):
    """Default transmitter: the first one that isn't a frequency violator."""
    return next((t["uuid"] for t in txs if not t.get("fv")), txs[0]["uuid"])


def choose_tx(txs, entry, gr_on):
    """Transmitter for a pass. With Meteor pictures on, Meteor's "LRPT IQ recording usage" transmitter
    (the one SatNOGS has heard most often). With the satellite's GR tick on (the default) and gr-satellites
    usable, the one gr-satellites decodes; otherwise the saved one, else the first in range."""
    saved = (entry or {}).get("tx")
    iq = [t for t in txs if t.get("iq")]
    if iq:                                   # Meteor pictures on: the IQ recording transmitter heard best
        return max(iq, key=lambda t: ((t.get("net") or [0])[0], t["uuid"] == saved))["uuid"]
    if gr_on and (entry or {}).get("gr", True) is not False:
        good = [t for t in txs if t.get("gr") and not t.get("fv")] or [t for t in txs if t.get("gr")]
        if good:
            return saved if any(t["uuid"] == saved for t in good) else good[0]["uuid"]
    return saved if any(t["uuid"] == saved for t in txs) else first_tx(txs)


def gr_on_for(target):
    """On your own station the GR tick needs gr-satellites switched on in Settings. On someone
    else's station it only picks the frequency (whether they run gr-satellites is up to them)."""
    if target:
        return True
    return bool((grsat_state() or {}).get("on"))


def pretick(found, pr, limit=PRETICK_MAX):
    """Best free passes from the priority list, highest priority then highest
    elevation, never overlapping each other (60 s gap), at most `limit`."""
    cand = [p for p in found if not p["conflict"] and p["norad"] in pr]
    cand.sort(key=lambda p: (-pr[p["norad"]]["prio"], -p["max_el"]))
    chosen = []
    for p in cand:
        if len(chosen) >= limit:
            break
        a, b = iso_s(p["start"]), iso_s(p["end"])
        if all(b + 60 <= iso_s(c["start"]) or a >= iso_s(c["end"]) + 60 for c in chosen):
            chosen.append(p)
    return chosen


def manual_find(hours, min_el, prio_only, target=None, only=None, kind=None, skip_rare=False, gr_only=False):
    def job():
        cfg = sched_cfg()
        norads = {p["norad"] for p in cfg["priorities"]} if prio_only else None
        if only:
            norads = set(only) if norads is None else norads & set(only)
        if gr_only:                            # only satellites gr-satellites can decode
            norads = set(GRSAT_FREQS) if norads is None else norads & set(GRSAT_FREQS)
        # satellites you picked by name are always shown, marked, so you can still choose them
        found = compute_passes(hours, min_el, norads, target, kind, skip_rare and not only)
        if gr_only:
            for p in found:
                p["tx"].sort(key=lambda t: not t.get("gr"))
            found = [p for p in found if any(t.get("gr") for t in p["tx"])]
        pr = {p["norad"]: p for p in cfg["priorities"]}
        gr_on = gr_on_for(target)
        for p in found:
            p["prio"] = pr.get(p["norad"], {}).get("prio", 0)
            if gr_only:                        # the GR transmitter (of the type asked for, if any)
                of = [t for t in p["tx"] if t.get("gr") and (not kind or t.get("kind") == kind)] or [t for t in p["tx"] if t.get("gr")]
                p["pick"] = choose_tx(of, pr.get(p["norad"]), True)
            elif kind:                         # the transmitter of the type asked for, GR one first
                of = [t for t in p["tx"] if t.get("kind") == kind]
                p["pick"] = choose_tx(of, pr.get(p["norad"]), gr_on) if of else choose_tx(p["tx"], pr.get(p["norad"]), gr_on)
            else:
                p["pick"] = choose_tx(p["tx"], pr.get(p["norad"]), gr_on)
            p["preselect"] = False
        if target:                             # someone else's station: suggest, you confirm
            for p in pretick(found, pr):
                p["preselect"] = True
        with lock:
            sched.update(found=found, found_at=time.time(),
                         found_station={"id": target["id"], "name": target["name"], "owner": target["owner"]}
                         if target else None)
    return run_job("Finding passes" + (" on station %s" % target["id"] if target else ""), job)


def auto_run():
    """Hourly: fill the next few hours with priority satellites, without overlapping anything."""
    cfg = sched_cfg()
    pr = {p["norad"]: p for p in cfg["priorities"]}
    if not pr:
        slog("Auto: no satellites in the priority list, nothing to do.")
        return
    found = [p for p in compute_passes(cfg["hours"], cfg["min_el"], set(pr), skip_rare=cfg.get("skip_rare", True)) if not p["conflict"]]
    found.sort(key=lambda p: (-pr[p["norad"]]["prio"], -p["max_el"]))
    chosen = []
    for p in found:
        a, b = iso_s(p["start"]), iso_s(p["end"])
        if all(b + 60 <= iso_s(c["start"]) or a >= iso_s(c["end"]) + 60 for c in chosen):
            chosen.append(p)
    if not chosen:
        slog("Auto: no free priority passes in the next %d h." % cfg["hours"])
        return
    gr_on = gr_on_for(None)
    items = [{"norad": p["norad"], "tx": choose_tx(p["tx"], pr[p["norad"]], gr_on),
              "start": p["start"], "end": p["end"]} for p in chosen]
    n, msg = schedule_obs(items)
    slog("Auto: " + msg + " " + ", ".join("%s %s" % (p["name"], p["start"][11:16]) for p in chosen))


def auto_loop():
    while True:
        time.sleep(60)
        try:
            cfg = sched_cfg()
            if not cfg.get("auto") or not HAVE_SGP4:
                continue
            last = sched.get("last_auto") or 0
            if time.time() - last < 3600:
                continue
            if sched_guard():                 # a pass is on: try again next minute
                continue
            sched["last_auto"] = time.time()
            run_job("Hourly auto-schedule", auto_run)
        except Exception as e:
            slog("Auto: error %s" % str(e)[:200])


def sched_state():
    nettok, dbtok = tokens()
    cfg = sched_cfg()
    with lock:
        s = {k: sched[k] for k in ("busy", "what", "found", "found_at", "found_station", "error", "log", "last_auto")}
    s.update(grsat_on=gr_on_for(None), gr_norads=sorted(GRSAT_FREQS), gr_version=GRSAT_VERSION)
    mc = meteor_conf()
    s["meteor_sats"] = mc["sats"] if mc["on"] else []
    s.update(cfg=cfg, guard_find=guard_find(), light_pi=light_pi(), have_sgp4=HAVE_SGP4, have_net_token=bool(nettok), have_db_token=bool(dbtok),
             next_auto=(s["last_auto"] + 3600) if (cfg.get("auto") and s["last_auto"]) else None)
    return s


def sched_sats():
    _, sats = candidates()
    return sorted(({"norad": s["norad"], "name": s["name"], "aka": s.get("aka", []), "tx": s["tx"]} for s in sats.values()),
                  key=lambda s: s["name"])


def sat_search(q, target=None, limit=12):
    """Satellites matching q (name, other name, orbit-data name or NORAD number), each with
    whether this station can hear it, or why not."""
    q = (q or "").strip().lower()
    if len(q) < 2:
        return []
    meta, sats = candidates(target)
    tles = {t["norad_cat_id"]: t for t in db_cached("tle", "/tle/?format=json") if t.get("norad_cat_id")}
    pool = {}
    for n, (nm, alt) in catalog["names"].items():
        pool[int(n)] = [nm] + alt
    for n, t in tles.items():
        pool.setdefault(n, []).append(re.sub(r"^0\s+", "", (t.get("tle0") or "").strip()))
    for n, s in sats.items():
        pool.setdefault(n, []).extend([s["name"]] + s.get("aka", []))
    hits = []
    for n, names in pool.items():
        names = [x for x in names if x]
        if q == str(n) or any(q in x.lower() for x in names):
            exact = q == str(n) or any(q == x.lower() for x in names)
            hits.append((0 if exact else 1, 0 if n in sats else 1, names[0] if names else str(n), n, names))
    hits.sort()
    txs = None
    out = []
    for _, _, name, n, names in hits[:limit]:
        e = {"norad": n, "name": sat_name({"norad_cat_id": n, "tle0": (tles.get(n) or {}).get("tle0")}) or name,
             "aka": [], "ok": n in sats}
        seen = {e["name"].lower()}
        for x in names:
            if x.lower() not in seen:
                seen.add(x.lower())
                e["aka"].append(x)
        e["aka"] = e["aka"][:4]
        if not e["ok"]:
            if txs is None:
                txs = db_cached("transmitters", "/transmitters/?format=json")
            mine = [x for x in txs if x.get("norad_cat_id") == n and x.get("alive") and x.get("status") == "active"
                    and x.get("type") in ("Transmitter", "Transceiver") and x.get("downlink_low")]
            if n not in tles:
                e["why"] = "no orbit data in SatNOGS DB (it may have re-entered, or not be tracked yet)"
            elif not mine:
                e["why"] = "no active transmitter listed in SatNOGS DB"
            else:
                fr = sorted({round(x["downlink_low"] / 1e6, 3) for x in mine})
                rng = ", ".join("%g–%g" % (lo / 1e6, hi / 1e6) for lo, hi in meta["antennas"]) or "none listed"
                if not any(lo <= f * 1e6 <= hi for f in fr for lo, hi in meta["antennas"]):
                    e["why"] = "transmits on %s MHz; this station's antenna covers %s MHz" % (", ".join("%g" % f for f in fr[:4]), rng)
                elif target:
                    e["why"] = "its transmitters are frequency violators, which SatNOGS won't schedule on other people's stations"
                else:
                    e["why"] = "not available for scheduling right now"
        out.append(e)
    return out


def clean_cfg(body):
    c = sched_cfg()
    if "auto" in body:
        c["auto"] = bool(body["auto"])
    if "hours" in body:
        c["hours"] = max(1, min(6, int(body["hours"])))
    if "min_el" in body:
        c["min_el"] = max(0, min(90, int(body["min_el"])))
    if "guard_find" in body:
        c["guard_find"] = bool(body["guard_find"])
    if "skip_rare" in body:
        c["skip_rare"] = bool(body["skip_rare"])
    if "favs" in body:
        c["favs"] = sorted({int(x) for x in body["favs"][:100] if 0 < int(x) < 10 ** 7})
    if "priorities" in body:
        pl = []
        for p in body["priorities"][:200]:
            n = int(p.get("norad"))
            tx = str(p.get("tx") or "")
            if tx and not re.fullmatch(r"[A-Za-z0-9]{6,40}", tx):
                tx = ""
            e = {"norad": n, "name": str(p.get("name", ""))[:60], "prio": max(1, min(100, int(p.get("prio", 50)))), "tx": tx}
            if p.get("gr") is False:
                e["gr"] = False              # GR tick off; missing means on (the default)
            pl.append(e)
        c["priorities"] = pl
    return c


# ---------- digipeater traffic: AX.25 / APRS packets relayed by satellites ----------
# The grader copies each pass's decoded frames (data_<obs>_<time> files) out of the SatNOGS
# client while this is on; passes from the last week also come from SatNOGS (the frame files
# of observations the history collector already reads). Packets from satellites with a
# digipeater are decoded here and kept for 30 days.
FRAMES = os.environ.get("DASH_FRAMES", "/var/lib/satnogs-grader/frames")
DIGI_CONF = os.environ.get("DASH_DIGI_CONF", "/var/lib/satnogs-grader/digi.json")
DIGI_FILE = STATE + "/digi.json"
DIGI_DAYS, DIGI_MAX = 30, 4000
# Satellites with an active digipeater/APRS transmitter in SatNOGS DB (December 2026); refreshed
# from SatNOGS DB's transmitter list once a day when the DB token is set.
DIGI_DEFAULT = {25544, 26931, 32791, 35933, 40908, 40931, 48274, 59112, 60237, 62391, 62394, 66778,
                67683, 69916, 69935, 98209, 98236, 98266, 98272, 98526, 98600, 98707, 99914, 101095,
                101098, 101101}
OWN_CALLS = {25544: {"RS0ISS", "NA1SS", "OR4ISS", "DP0ISS", "IR0ISS", "ARISS"}}
digi = {"packets": [], "seen": [], "norads": set(DIGI_DEFAULT), "norads_at": 0, "urls": {}, "err": None, "at": 0}
digi_lock = threading.Lock()


def digi_conf():
    try:
        c = json.load(open(DIGI_CONF))
        if isinstance(c, dict):
            return {"on": bool(c.get("on")), "mqtt": bool(c.get("mqtt")), "topic": str(c.get("topic") or ""),
                    "tlm": bool(c.get("tlm"))}
    except (OSError, ValueError):
        pass
    return {"on": False, "mqtt": False, "topic": "", "tlm": False}


def save_digi_conf(body):
    topic = str(body.get("topic") or "").strip()
    if topic and (not re.fullmatch(r"[A-Za-z0-9/_.-]{1,100}", topic) or "//" in topic or topic.startswith("/")):
        raise ValueError("Topic: letters, digits and / _ . - only, like satnogs/2009/digi")
    c = {"on": bool(body.get("on")), "mqtt": bool(body.get("mqtt")), "topic": topic, "tlm": digi_conf()["tlm"]}
    return write_digi_conf(c)


def write_digi_conf(c):
    """The grader reads this file too: it keeps each pass's frames while digipeater traffic or telemetry is on."""
    os.makedirs(os.path.dirname(DIGI_CONF), exist_ok=True)
    tmp = DIGI_CONF + ".tmp"
    with open(tmp, "w") as f:
        json.dump(c, f)
    os.chmod(tmp, 0o644)
    os.replace(tmp, DIGI_CONF)
    return c


def ax25(b):
    """AX.25 UI frame -> {dst, src, path, info} or None. Path entries end in * once digipeated."""
    addrs, i, last = [], 0, False
    while i + 7 <= len(b) and len(addrs) < 10:
        a = b[i:i + 7]
        if any(c & 1 for c in a[:6]):
            return None
        call = "".join(chr(c >> 1) for c in a[:6]).strip()
        if not re.fullmatch(r"[A-Z0-9]{1,6}", call):
            return None
        ssid = (a[6] >> 1) & 15
        addrs.append((call + ("-%d" % ssid if ssid else ""), bool(a[6] & 0x80)))
        i += 7
        if a[6] & 1:
            last = True
            break
    if not last or len(addrs) < 2 or i + 2 > len(b) or b[i] != 0x03:
        return None
    return {"dst": addrs[0][0], "src": addrs[1][0], "path": [c + ("*" if h else "") for c, h in addrs[2:]],
            "info": bytes(b[i + 2:])}


def _b91(s):
    v = 0
    for ch in s:
        v = v * 91 + ord(ch) - 33
    return v


def _plain_pos(s):
    m = re.match(r"(\d\d)([\d ]{2}\.[\d ]{2})([NS])(.)(\d{3})([\d ]{2}\.[\d ]{2})([EW])(.)", s)
    if not m:
        return None
    lat = int(m.group(1)) + float(m.group(2).replace(" ", "0")) / 60
    lon = int(m.group(5)) + float(m.group(6).replace(" ", "0")) / 60
    return (-lat if m.group(3) == "S" else lat, -lon if m.group(7) == "W" else lon,
            m.group(4) + m.group(8), s[m.end():])


def _comp_pos(s):
    if len(s) < 13 or not (s[0] in "/\\" or "A" <= s[0] <= "Z" or "a" <= s[0] <= "j"):
        return None
    if not all(33 <= ord(c) <= 124 for c in s[1:9]):
        return None
    return (90 - _b91(s[1:5]) / 380926.0, -180 + _b91(s[5:9]) / 190463.0, s[0] + s[9], s[13:])


def _pos(s):
    return _plain_pos(s) or _comp_pos(s)


def _mic_e(dst, info):
    d = dst.split("-")[0]
    if len(d) != 6 or len(info) < 9:
        return None
    digs = []
    for c in d:
        if "0" <= c <= "9":
            digs.append(int(c))
        elif "A" <= c <= "J":
            digs.append(ord(c) - 65)
        elif "P" <= c <= "Y":
            digs.append(ord(c) - 80)
        elif c in "KLZ":
            digs.append(0)
        else:
            return None
    lat = digs[0] * 10 + digs[1] + (digs[2] * 10 + digs[3] + (digs[4] * 10 + digs[5]) / 100) / 60
    if not ("P" <= d[3] <= "Z"):
        lat = -lat
    deg = ord(info[1]) - 28 + (100 if "P" <= d[4] <= "Z" else 0)
    if 180 <= deg <= 189:
        deg -= 80
    elif 190 <= deg <= 199:
        deg -= 190
    mins = ord(info[2]) - 28
    if mins >= 60:
        mins -= 60
    lon = deg + (mins + (ord(info[3]) - 28) / 100) / 60
    if "P" <= d[5] <= "Z":
        lon = -lon
    return lat, lon, info[8] + info[7], info[9:]


def aprs(dst, info):
    """Decode the APRS part. Returns a dict with kind and whatever it carries."""
    s = info.decode("latin-1", "replace").rstrip("\r\n")
    t = s[:1]
    out = {"kind": "other", "text": s[:200]}
    p = None
    if t in "!=":
        p = _pos(s[1:])
    elif t in "/@":
        p = _pos(s[8:])
    elif t == ";" and len(s) > 18:
        out["object"] = s[1:10].strip()
        p = _pos(s[18:])
    elif t == ")":
        m = re.match(r"\)([^!_]{3,9})[!_](.*)", s)
        if m:
            out["object"], p = m.group(1).strip(), _pos(m.group(2))
    elif t in "`'":
        p = _mic_e(dst, s)
    elif t == ":" and len(s) >= 11 and s[10] == ":":
        text = s[11:]
        out.update(kind="msg", to=s[1:10].strip(), text=text.split("{")[0][:200])
        if re.fullmatch(r"(ack|rej)\S*", text):
            out["kind"] = "ack"
        return out
    elif t == ">":
        out.update(kind="status", text=s[1:200])
        return out
    elif t == "}":
        m = re.match(r"\}([A-Z0-9-]{1,9})>([A-Z0-9-]{1,9})[^:]*:(.*)", s, re.S)
        if m:
            inner = aprs(m.group(2), m.group(3).encode("latin-1", "replace"))
            inner["via3"] = m.group(1)
            return inner
    if p and -90 <= p[0] <= 90 and -180 <= p[1] <= 180 and (p[0], p[1]) != (0, 0):
        out.update(kind="pos", lat=round(p[0], 5), lon=round(p[1], 5), sym=p[2],
                   text=re.sub(r"[\x00-\x1f\x7f]", "", p[3]).strip()[:200])
    return out


def grid(lat, lon):
    """Maidenhead locator, 6 characters."""
    lon, lat = lon + 180, lat + 90
    a = chr(65 + int(lon // 20)) + chr(65 + int(lat // 10))
    b = str(int(lon % 20 // 2)) + str(int(lat % 10))
    c = chr(97 + int(lon % 2 * 12)) + chr(97 + int(lat % 1 * 24))
    return a + b + c


def km(lat1, lon1, lat2, lon2):
    import math
    p1, p2 = math.radians(lat1), math.radians(lat2)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return round(6371 * 2 * math.asin(min(1, math.sqrt(h))))


def frame_bytes(raw):
    """A SatNOGS data file: JSON with a base64 'pdu', or the raw frame."""
    try:
        d = json.loads(raw.decode("utf-8"))
        if isinstance(d, dict) and "pdu" in d:
            import base64
            return base64.b64decode(d["pdu"])
    except (ValueError, UnicodeDecodeError):
        pass
    return raw


def own_calls(norad):
    calls = set(OWN_CALLS.get(norad, ()))
    c = catalog["names"].get(str(norad))
    for a in (c[1] if c else []):
        for tok in re.split(r"[\s,/;]+", str(a).upper()):
            if re.fullmatch(r"[A-Z0-9]{1,2}[0-9][A-Z0-9]{1,4}", tok):
                calls.add(tok)
    return calls


def decode_frame(raw, obs, t, norad, sat):
    f = ax25(frame_bytes(raw))
    if not f:
        return None
    a = aprs(f["dst"], f["info"])
    p = {"obs": int(obs), "t": int(t), "norad": norad, "sat": sat, "src": f["src"], "dst": f["dst"],
         "path": f["path"], **a}
    p["own"] = f["src"].split("-")[0] in own_calls(norad)
    if "lat" in p:
        p["grid"] = grid(p["lat"], p["lon"])
        v, _ = read_config()
        try:
            p["km"] = km(float(v.get("satnogs_station_lat")), float(v.get("satnogs_station_lon")), p["lat"], p["lon"])
        except (TypeError, ValueError):
            pass
    return p


FRAME_RE = re.compile(r"^data_(\d+)_([A-Za-z0-9._-]+)$")
TS_RE = re.compile(r"(\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d)")


def frame_time(name, fallback):
    m = TS_RE.search(name)
    if m:
        try:
            return calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H-%M-%S"))
        except ValueError:
            pass
    return fallback


def obs_norad(oid):
    """Satellite of one of this station's observations (cached; one lookup at most per call)."""
    o = obs_cache.get(str(oid))
    if o:
        return o.get("norad_cat_id"), sat_name(o)
    o = fetch_json(f"{API}/observations/{oid}/?format=json")
    obs_cache[str(oid)] = {k: o.get(k) for k in ("tle0", "norad_cat_id", "start", "end", "max_altitude",
                                                 "transmitter_mode", "status")}
    save_obs_cache()
    return o.get("norad_cat_id"), sat_name(o)


def refresh_digi_norads():
    """Satellites with an active digipeater or APRS transmitter, from SatNOGS DB."""
    try:
        txs = db_cached("transmitters", "/transmitters/?format=json")
    except Exception:
        return
    s = set()
    for t in txs:
        d, mode = str(t.get("description") or ""), str(t.get("mode") or "")
        if t.get("alive") and t.get("status") == "active" and re.search(r"digi|aprs", d, re.I) \
                and not re.search(r"voice|store", d, re.I) and mode not in ("FM", "FMN", "CW", "SSB", "USB", "LSB"):
            if t.get("norad_cat_id"):
                s.add(int(t["norad_cat_id"]))
    if len(s) >= 5:
        digi["norads"] = s | {25544}
    digi["norads_at"] = time.time()


def load_digi():
    try:
        d = json.load(open(DIGI_FILE))
        digi["packets"], digi["seen"] = d.get("packets", []), d.get("seen", [])
    except (OSError, ValueError):
        pass


def save_digi():
    tmp = DIGI_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"packets": digi["packets"], "seen": digi["seen"][-20000:]}, f)
    os.replace(tmp, DIGI_FILE)


def digi_add(frames):
    """frames: [(key, raw bytes, obs, time, (norad, sat) or None)]. Returns the new packets."""
    seen, new = set(digi["seen"]), []
    have = {(p["obs"], p["src"], p.get("text"), p["dst"]) for p in digi["packets"][:3000]}
    lookups = 0
    for key, raw, obs, t, known in frames:
        if key in seen:
            continue
        if known:
            norad, sat = known
        else:
            try:
                norad, sat = obs_norad(obs) if str(obs) in obs_cache or lookups < 6 else (None, None)
            except Exception:
                norad = sat = None
            if str(obs) not in obs_cache:
                lookups += 1
                if norad is None:
                    continue                     # look it up next round
        seen.add(key)
        digi["seen"].append(key)
        if norad not in digi["norads"]:
            continue
        p = decode_frame(raw, obs, t, norad, sat)
        if not p:
            continue
        k = (p["obs"], p["src"], p.get("text"), p["dst"])
        if k in have:                            # same packet from two decoders
            continue
        have.add(k)
        new.append(p)
    if new:
        cut = time.time() - DIGI_DAYS * 86400
        digi["packets"] = sorted(new + [p for p in digi["packets"] if p["t"] >= cut], key=lambda p: -p["t"])[:DIGI_MAX]
    return new


def digi_round():
    if time.time() - digi["norads_at"] > 86400:
        refresh_digi_norads()
    frames = []
    try:
        names = os.listdir(FRAMES)
    except OSError:
        names = []
    for n in names:
        m = FRAME_RE.match(n)
        if not m or ("f:" + n) in digi["seen"]:
            continue
        try:
            path = os.path.join(FRAMES, n)
            with open(path, "rb") as fh:
                raw = fh.read(65536)
            frames.append(("f:" + n, raw, m.group(1), frame_time(n, os.path.getmtime(path)), None))
        except OSError:
            pass
    # passes from the last week, frame files listed in observations the history collector read
    with lock:
        todo = [(oid, u) for oid, d in usage.get("frames", {}).items() if d["t"] > time.time() - 7 * 86400
                for u in d["urls"] if ("u:" + u) not in digi["seen"]][:300]
    for oid, u in todo:
        try:
            req = urllib.request.Request(u, headers=UA)
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read(65536)
            d = usage["frames"][oid]
            frames.append(("u:" + u, raw, oid, frame_time(u, d["t"]), (d.get("norad"), d.get("sat"))))
        except Exception:
            continue
    frames.sort(key=lambda f: f[3])
    with digi_lock:
        new = digi_add(frames)
        digi["at"] = time.time()
        if frames:
            save_digi()
    c = digi_conf()
    if c["mqtt"] and new:
        digi_mqtt([p for p in new if p["t"] > time.time() - 6 * 3600 and not p["own"]][:50], c)


def digi_topic(c):
    if c.get("topic"):
        return c["topic"]
    base = read_env().get("MQTT_TOPIC") or "satnogs/%s/grade" % (station_id() or "grade")
    return (base.rsplit("/", 1)[0] if "/" in base else base) + "/digi"


def digi_mqtt(pkts, c):
    e = read_env()
    if not e.get("MQTT_HOST") or not shutil.which("mosquitto_pub"):
        return
    for p in pkts:
        cmd = ["mosquitto_pub", "-h", e["MQTT_HOST"], "-p", e.get("MQTT_PORT") or "1883", "-t", digi_topic(c),
               "-q", "1", "-m", json.dumps(dict(p, station=station_id(), time=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(p["t"]))))]
        if e.get("MQTT_USER"):
            cmd += ["-u", e["MQTT_USER"]] + (["-P", e["MQTT_PASS"]] if e.get("MQTT_PASS") else [])
        try:
            subprocess.run(cmd, capture_output=True, timeout=15)
        except subprocess.TimeoutExpired:
            break


# ---------- telemetry from this station's own passes (2026.46.0) ----------
# SatNOGS publishes the decoder for each satellite it knows the packet layout of (the satnogs-decoders
# Python package, the same one SatNOGS DB uses). With telemetry on, the dashboard installs that package
# into its own folder and decodes the frames this station received: battery, temperatures, solar panels,
# the satellite's own messages. Decoding runs in a separate low-priority process, never during a pass.
TLM_LIB = STATE + "/pylib"
TLM_FILE = STATE + "/telemetry.json"
tlm = {"sats": {}, "seen": [], "at": 0, "err": None, "inst": {"state": None, "msg": "", "at": 0}, "n_undec": 0}
tlm_lock = threading.Lock()
TLM_PY = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
from satnogsdecoders import decoder
def val(v):
    if isinstance(v, bool) or v is None or isinstance(v, int):
        return v
    if isinstance(v, float):
        return round(v, 6)
    if isinstance(v, (bytes, bytearray)):
        return v.hex()[:120]
    return str(v).replace("\x00", "").strip()[:160]
out = []
for line in sys.stdin:
    k, dec, hx = json.loads(line)
    try:
        cls = getattr(decoder, dec.capitalize().replace("_", ""))
        f = decoder.get_fields(cls.from_bytes(bytes.fromhex(hx)))
        out.append([k, {a: val(v) for a, v in f.items()}])
    except Exception:
        out.append([k, None])
print(json.dumps(out))
"""


def tlm_have():
    return os.path.isdir(os.path.join(TLM_LIB, "satnogsdecoders"))


PYPI = "https://pypi.org/pypi"


def pypi_wheel(name, version=None):
    """(url, sha256, version) of the pure-Python wheel of a package on PyPI."""
    st, d = http_json("%s/%s/%sjson" % (PYPI, name, (version + "/") if version else ""), timeout=60)
    if st != 200 or not isinstance(d, dict):
        raise RuntimeError("PyPI didn't answer for %s (%s)" % (name, st))
    for u in d.get("urls") or []:
        if u.get("packagetype") == "bdist_wheel" and u.get("filename", "").endswith("-none-any.whl"):
            return u["url"], (u.get("digests") or {}).get("sha256"), d["info"]["version"], d["info"].get("requires_dist") or []
    raise RuntimeError("no plain-Python wheel of %s on PyPI" % name)


def tlm_install(upgrade=False):
    """Install (or update) satnogs-decoders and the one library it needs (kaitaistruct) into the
    dashboard's own folder, straight from PyPI: both are plain Python, so no pip or apt is needed.
    Each download is checked against PyPI's SHA-256, and the folder is swapped in only when complete."""
    import zipfile, io
    def fetch(url, sha):
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=300) as r:
            data = r.read(64 * 1024 * 1024)
        if sha and hashlib.sha256(data).hexdigest() != sha:
            raise RuntimeError("download of %s didn't match PyPI's checksum" % url.rsplit("/", 1)[-1])
        return data

    def job():
        with tlm_lock:
            tlm["inst"] = {"state": "busy", "msg": "Downloading the SatNOGS decoders from PyPI (about 2 MB)…", "at": time.time()}
        try:
            url, sha, ver, req = pypi_wheel("satnogs-decoders")
            wheels = [fetch(url, sha)]
            kv = next((re.sub(r"[~=<>!]+", "", r.split(";")[0].split("kaitaistruct", 1)[1]).strip(" ()") for r in req
                       if r.lower().startswith("kaitaistruct")), "")
            for cand in ([kv, ".".join(kv.split(".")[:2])] if kv else []) + [None]:
                try:
                    ku, ks, _, _ = pypi_wheel("kaitaistruct", cand)
                    break
                except RuntimeError:
                    continue
            wheels.append(fetch(ku, ks))
            tmp = TLM_LIB + ".new"
            shutil.rmtree(tmp, ignore_errors=True)
            os.makedirs(tmp)
            tlm["inst"]["msg"] = "Unpacking…"
            for w in wheels:
                with zipfile.ZipFile(io.BytesIO(w)) as z:
                    for m in z.namelist():
                        if m.startswith("/") or ".." in m.split("/"):
                            raise RuntimeError("unexpected file in the download: " + m)
                    z.extractall(tmp)
            r = subprocess.run(["python3", "-c", "import sys; sys.path.insert(0, sys.argv[1]); from satnogsdecoders import decoder", tmp],
                               capture_output=True, text=True, timeout=300)
            if r.returncode != 0:
                raise RuntimeError("the decoders didn't load: " + ((r.stderr or "").strip().splitlines() or ["?"])[-1][:160])
            old = TLM_LIB + ".old"
            shutil.rmtree(old, ignore_errors=True)
            if os.path.isdir(TLM_LIB):
                os.rename(TLM_LIB, old)
            os.rename(tmp, TLM_LIB)
            shutil.rmtree(old, ignore_errors=True)
            with tlm_lock:
                tlm["inst"] = {"state": "ok", "msg": "", "at": time.time(), "ver": ver}
        except Exception as e:
            shutil.rmtree(TLM_LIB + ".new", ignore_errors=True)
            with tlm_lock:
                tlm["inst"] = {"state": "failed", "msg": str(e)[:200], "at": time.time()}
    if tlm["inst"].get("state") != "busy":
        threading.Thread(target=job, daemon=True).start()


def tlm_version():
    try:
        for d in os.listdir(TLM_LIB):
            m = re.match(r"satnogs_decoders-([\d.]+)\.dist-info$", d)
            if m:
                return m.group(1)
    except OSError:
        pass
    return None


def tlm_decode(items):
    """items: [(key, decoder, frame bytes)] -> {key: fields or None}, in one low-priority process."""
    if not items:
        return {}
    data = "".join(json.dumps([k, d, b.hex()]) + "\n" for k, d, b in items)
    r = subprocess.run(["nice", "-n", "19", "python3", "-c", TLM_PY, TLM_LIB], input=data, capture_output=True,
                       text=True, timeout=600)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "decoder failed").strip().splitlines()[-1][:200])
    return dict(json.loads(r.stdout or "[]"))


# Highlights: the values people look for first, by name. A unit is added only when the name says it.
TLM_PICK = [("Battery", r"bat\w*(volt|_v$|_mv$)|vbat|batt_v"), ("Battery charge", r"bat\w*(percent|pct|soc|capacity)|_soc$"),
            ("Battery temperature", r"bat\w*temp"), ("Battery current", r"bat\w*cur"),
            ("Solar", r"(solar|panel|pnl|sp\d?)\w*(volt|_v$|_mv$|cur|power)"), ("Computer temperature", r"(obc|cdh|cpu|mcu)\w*temp|temp\w*(obc|cdh|cpu)"),
            ("Temperature", r"temp"), ("Uptime", r"uptime"), ("Last reset", r"(reset|reboot)\w*(reason|cause)"),
            ("Mode", r"(operation|system|sat|op|eps|obc)_?(mode|state)(_enum)?$|^(mode|state)$"), ("Message", r"message|msg|text|greeting")]
TLM_SKIP = re.compile(r"callsign|ssid|^ctl$|^pid$|crc|checksum|seq|count|length|version|padding|flag|id$|^time|epoch", re.I)
TLM_BAD = {32767, -32768, 65535, 2147483647, -1}


def tlm_unit(name, v):
    """(value, unit) with a unit only when the field name gives it."""
    n = name.lower()
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return v, ""
    if n.endswith("_mv"):
        return round(v / 1000, 2), "V"
    if n.endswith("_ma"):
        return v, "mA"
    if n.endswith("_cc"):
        return round(v / 100, 1), "°C"
    if n.endswith("_dc"):
        return round(v / 10, 1), "°C"
    if re.search(r"_(c|degc|celsius)$", n):
        return v, "°C"
    if re.search(r"(percent|_pct|_soc)$", n):
        return v, "%"
    if n.endswith("_dbm"):
        return v, "dBm"
    if n.endswith("_ms") and "uptime" in n:
        return round(v / 3600000, 1), "h"
    if re.search(r"uptime\w*_(s|sec)$", n):
        return round(v / 3600, 1), "h"
    if re.search(r"_(v|volt|voltage)$", n) and isinstance(v, float):
        return round(v, 2), "V"
    return v, ""


# Real-world values: SatNOGS's public telemetry dashboards (dashboard.satnogs.org, Grafana) hold, for each
# satellite, a label, a unit and the conversion for every value they chart ("raw x 0.282 - 577.7", in °C).
# The satellite teams and the SatNOGS community write these. They're read once a week per satellite heard.
GRAFANA = "https://dashboard.satnogs.org"
TLM_DASH_FILE = STATE + "/tlm-dash.json"
tlm_dash = {"index": {}, "index_at": 0, "sats": {}}
G_UNITS = {"celsius": "°C", "volt": "V", "mvolt": "mV", "amp": "A", "mamp": "mA", "watt": "W", "mwatt": "mW",
           "percent": "%", "percentunit": "%", "degree": "°", "rotrpm": "rpm", "rotrads": "rad/s", "s": "s",
           "lengthm": "m", "lengthkm": "km", "velocitykmh": "km/h", "velocityms": "m/s", "hertz": "Hz",
           "dBm": "dBm", "decibel": "dB", "dtdurations": "duration", "humidity": "%", "pressurehpa": "hPa"}
G_SKIP_UNITS = {"dateTimeAsIso", "dateTimeFromNow", "dateTimeAsUS", "dateTimeAsLocal", "time:YYYY-MM-DD HH:mm:ss"}


def g_eval(expr, x):
    """Evaluate a Grafana / InfluxQL math suffix such as "*0.282 - 577.7", "/ 100" or "&49152/16384" on x.
    Numbers and + - * / % & | ^ and brackets only, with InfluxQL's (Go's) precedence. Anything else: None."""
    toks = re.findall(r"\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+|[-+*/%&|^()]", expr.replace(" ", ""))
    if "".join(toks) != expr.replace(" ", ""):
        return None
    toks = ["x"] + toks
    pos = [0]
    prec = {"*": 5, "/": 5, "%": 5, "&": 5, "+": 4, "-": 4, "|": 4, "^": 4}

    def atom():
        t = toks[pos[0]]; pos[0] += 1
        if t == "x":
            return float(x)
        if t == "(":
            v = binop(0); pos[0] += 1
            return v
        if t == "-":
            return -atom()
        if t == "+":
            return atom()
        return float(t)

    def binop(lvl):
        v = atom()
        while pos[0] < len(toks) and toks[pos[0]] in prec and prec[toks[pos[0]]] > lvl:
            op = toks[pos[0]]; pos[0] += 1
            r = binop(prec[op])
            if op in "&|^":
                v = float({"&": int(v) & int(r), "|": int(v) | int(r), "^": int(v) ^ int(r)}[op])
            elif op == "%":
                v = v % r if r else 0.0
            elif op == "/":
                v = v / r if r else 0.0
            else:
                v = {"*": v * r, "+": v + r, "-": v - r}[op]
        return v
    try:
        v = binop(0)
        return v if pos[0] == len(toks) else None
    except (IndexError, ValueError, OverflowError):
        return None


def g_fields(dash):
    """{field: {label, unit, expr, map}} from a Grafana dashboard's panels (first chart of each field wins)."""
    out = {}

    def walk(panels):
        for p in panels or []:
            walk(p.get("panels"))
            dfl = (p.get("fieldConfig") or {}).get("defaults") or {}
            unit = dfl.get("unit") or ""
            if unit in G_SKIP_UNITS:
                continue
            vmap = {}
            for m in dfl.get("mappings") or []:
                if isinstance(m, dict) and m.get("type") == "value":
                    for k, o in (m.get("options") or {}).items():
                        if isinstance(o, dict) and o.get("text"):
                            vmap[str(k).strip().lower()] = str(o["text"]).strip()[:40]
            title = re.sub(r"\s*\((C|V|A|%|mA|mV)\)\s*$", "", str(p.get("title") or "")).strip()
            for t in p.get("targets") or []:
                alias = str(t.get("alias") or "")
                for sel in t.get("select") or []:
                    f = next((x for x in sel if isinstance(x, dict) and x.get("type") == "field"), None)
                    if not f or not f.get("params"):
                        continue
                    name = str(f["params"][0])
                    if name in out or name in ("pid", "ctl", "observer", "station") or "callsign" in name:
                        continue
                    expr = "".join(str((x.get("params") or [""])[0]) for x in sel if isinstance(x, dict) and x.get("type") == "math")
                    label = alias if alias and "$" not in alias else title
                    if re.fullmatch(r"[a-z0-9_]+", label or ""):        # a raw field name used as the label
                        label = re.sub(r"^(tlm_|bcn_|beacon_)?(mb_)?", "", label).replace("_", " ").strip().capitalize()
                    if not label or re.search(r"frame|leaderboard|observer|station", label, re.I):
                        continue
                    if not (unit in G_UNITS or vmap or expr):
                        continue                         # a plain counter: nothing to convert
                    out[name] = {"label": label[:40], "unit": unit, "expr": expr, "map": vmap}
    walk(dash.get("panels"))
    return out


def tlm_dash_for(norad, name):
    """Conversions for one satellite from its SatNOGS dashboard, or {} if it has none. Cached a week."""
    now = time.time()
    c = tlm_dash["sats"].get(str(norad))
    if c and now - c.get("at", 0) < 7 * 86400:
        return c.get("fields") or {}
    if now - tlm_dash["index_at"] > 7 * 86400:
        st, d = http_json(GRAFANA + "/api/search?type=dash-db&limit=5000", timeout=60)
        if st == 200 and isinstance(d, list):
            tlm_dash["index"] = {re.sub(r"[^a-z0-9]", "", x.get("title", "").lower()): x.get("uid") for x in d
                                 if x.get("uid") and x.get("folderTitle") == "Telemetry"}
            tlm_dash["index_at"] = now
    names = [name] + list((catalog["names"].get(str(norad)) or ["", []])[1])
    uid = next((tlm_dash["index"].get(re.sub(r"[^a-z0-9]", "", (n or "").lower())) for n in names
                if tlm_dash["index"].get(re.sub(r"[^a-z0-9]", "", (n or "").lower()))), None)
    fields = {}
    if uid:
        st, d = http_json("%s/api/dashboards/uid/%s" % (GRAFANA, urllib.parse.quote(uid)), timeout=60)
        if st == 200 and isinstance(d, dict):
            fields = g_fields(d.get("dashboard") or {})
    tlm_dash["sats"][str(norad)] = {"at": now, "uid": uid, "fields": fields}
    try:
        with open(TLM_DASH_FILE + ".tmp", "w") as f:
            json.dump(tlm_dash, f, separators=(",", ":"))
        os.replace(TLM_DASH_FILE + ".tmp", TLM_DASH_FILE)
    except OSError:
        pass
    return fields


def fmt_duration(sec):
    sec = int(sec)
    d, h, m = sec // 86400, sec % 86400 // 3600, sec % 3600 // 60
    return ("%d d %d h" % (d, h)) if d else ("%d h %d min" % (h, m)) if h else ("%d min" % m)


DUR_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "dtdurations": 1}
OUT_OF_RANGE = "out of range"


def plausible(val, unit):
    """False for values a small satellite can't physically have: almost always a "no reading" marker
    or a counter read the wrong way. They're shown as out of range rather than as a wrong number."""
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        return True
    lim = {"A": 20, "mA": 20000, "V": 60, "mV": 60000, "W": 200, "mW": 200000}.get(unit)
    if lim is not None:
        return abs(val) <= lim
    if unit == "°C":
        return -150 <= val <= 200
    if unit == "%":
        return -1 <= val <= 101
    return True


def tlm_convert(key, v, conv):
    """(label or None, value, unit) for one field: SatNOGS's conversion when there is one, else the
    decoder's own unit (from the field's name), else the raw value with no unit."""
    c = conv.get(key)
    if c and v is not None:
        mk = str(v).strip().lower()
        if c["map"] and mk in c["map"]:
            return c["label"], c["map"][mk], ""
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            x = g_eval(c["expr"], v) if c["expr"] else float(v)
            if x is not None:
                u = c["unit"]
                if u in DUR_UNITS:
                    sec = x * DUR_UNITS[u]
                    if sec < 0:
                        return c["label"], OUT_OF_RANGE, ""
                    return (c["label"], fmt_duration(sec), "") if sec >= 120 else (c["label"], round(sec), "s")
                unit = G_UNITS.get(u, "")
                if u == "mvolt":
                    x, unit = x / 1000, "V"
                if not plausible(x, unit):
                    return c["label"], OUT_OF_RANGE, ""
                x = round(x, 3 if abs(x) < 10 else 2 if abs(x) < 100 else 1)
                return c["label"], int(x) if x == int(x) and abs(x) >= 100 else x, unit
    val, unit = tlm_unit(key, v)
    if not plausible(val, unit):
        return None, OUT_OF_RANGE, ""
    return None, val, unit


def tlm_highlights(fields, conv=None):
    """The values people look for first. With SatNOGS conversions: picked by their real labels."""
    conv = conv or {}
    if conv:
        out, used = [], set()
        cands = [k for k in conv if k in fields and fields[k] is not None
                 and not (isinstance(fields[k], (int, float)) and not isinstance(fields[k], bool) and fields[k] in TLM_BAD and not conv[k]["expr"])
                 and not (fields[k] == 0 and TLM_NOREAD.search(k))]
        labels = set()

        def add(k, fallback):
            lab, val, unit = tlm_convert(k, fields[k], conv)
            if val == OUT_OF_RANGE:
                return False
            lab = lab or fallback
            if lab.lower() in labels:                    # two values called "MCU": add the subsystem
                lab = "%s (%s)" % (lab, k.split("_")[0].upper())
                if lab.lower() in labels:
                    return False
            labels.add(lab.lower())
            out.append([lab, k, val, unit]); used.add(k)
            return True
        for label, rx in TLM_PICK:
            for k in cands:
                if k not in used and re.search(rx, conv[k]["label"] + " " + k, re.I) and add(k, label):
                    break
        for k in cands:                                  # then the rest of the dashboard's values, in its order
            if len(out) >= 8:
                break
            if k not in used and (conv[k]["unit"] in G_UNITS or conv[k]["map"]):
                add(k, conv[k]["label"])
        if out:
            return out[:8]
    return tlm_highlights_by_name(fields)


def tlm_highlights_by_name(fields):
    out, used = [], set()
    for label, rx in TLM_PICK:
        for k, v in fields.items():
            if k in used or TLM_SKIP.search(k) or not re.search(rx, k, re.I):
                continue
            if v is None or v == "" or (isinstance(v, (int, float)) and v in TLM_BAD):
                continue
            if v == 0 and TLM_NOREAD.search(k):
                continue                                # no reading from the power board
            if label == "Message" and not isinstance(v, str):
                continue
            val, unit = tlm_unit(k, v)
            if not plausible(val, unit):
                continue
            out.append([label, k, val, unit])
            used.add(k)
            break
        if len(out) >= 8:
            break
    return out


TLM_NOREAD = re.compile(r"bat\w*(volt|_v$|_mv$|percent|pct|soc)|vbat|batt_v|^uab$", re.I)
TLM_HDR = re.compile(r"^(csp_hdr_\w+|\w*callsign|\w*ssid|ctl|pid|crc\w*|checksum|packet_(type|length)|"
                     r"(ax25|frame|ccsds)_\w+|length|sync\w*|preamble)$", re.I)


def tlm_store(norad, name, oid, t, fields):
    """Adds one decoded packet. Packets with only addressing (headers) are skipped. Satellites send several
    kinds of packet, so values from each are kept, every value at its latest reading."""
    if not any(not TLM_HDR.match(k) for k in fields):
        tlm["n_hdr"] = tlm.get("n_hdr", 0) + 1
        return
    s = tlm["sats"].setdefault(str(norad), {"name": name, "frames": 0, "hist": {}, "fields": {}, "ft": {}})
    s.update(name=name, frames=s.get("frames", 0) + 1)
    s.setdefault("fields", {}); s.setdefault("ft", {})
    for k, v in fields.items():
        if v == 0 and not isinstance(v, bool) and TLM_NOREAD.search(k) and s["fields"].get(k):
            continue                                    # a zero battery reading means "no reading"
        if t >= s["ft"].get(k, 0):
            s["fields"][k], s["ft"][k] = v, int(t)
    if t >= s.get("t", 0):
        s.update(t=int(t), obs=oid)
    s["hl"] = tlm_highlights(s["fields"])            # recomputed with SatNOGS's conversions in tlm_report
    keep = {h[1] for h in tlm_highlights({k: v for k, v in fields.items() if not TLM_HDR.match(k)},
                                        (tlm_dash["sats"].get(str(norad)) or {}).get("fields"))}
    for k in keep:                                     # raw readings over time; converted when shown
        v = fields.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            h = s["hist"].setdefault(k, [])
            h.append([int(t), v])
            h.sort()
            del h[:-300]


TLM_RUN = threading.Lock()                          # one decode at a time (the loop and "Fetch the last week again")


def tlm_round():
    if not TLM_RUN.acquire(blocking=False):
        return
    try:
        tlm_round_inner()
    finally:
        TLM_RUN.release()


def tlm_refetch():
    """Fetch the last week of this station's passes from SatNOGS again, collect the packets of every
    satellite with a decoder and decode everything from scratch. Runs in the background."""
    def say(state, msg):
        with tlm_lock:
            tlm["refetch"] = {"state": state, "msg": msg, "at": time.time()}

    def job():
        try:
            if not tlm_have():
                raise RuntimeError("the SatNOGS decoders aren't installed yet")
            sid, decs, cut = station_id(), catalog.get("dec") or {}, time.time() - 7 * 86400
            url, page, passes, nfr = "%s/observations/?ground_station=%s&format=json" % (API, sid), 0, 0, 0
            while url and page < 25:
                page += 1
                say("busy", "Reading this station's passes from SatNOGS (page %d)…" % page)
                rows, url = fetch_json(url, timeout=30, want_next=True)
                oldest = None
                for o in rows or []:
                    a = iso_s(o.get("start") or "")
                    if not a:
                        continue
                    oldest = a if oldest is None else min(oldest, a)
                    obs_cache.setdefault(str(o["id"]), {k: o.get(k) for k in ("tle0", "norad_cat_id", "start", "end", "max_altitude",
                                                                              "transmitter_mode", "status")})
                    if a < cut or str(o.get("norad_cat_id")) not in decs:
                        continue
                    fr = [d.get("payload_demod") for d in (o.get("demoddata") or [])
                          if isinstance(d, dict) and str(d.get("payload_demod") or "").startswith(PIC_HOST + "/")
                          and not PIC_EXT.search(str(d.get("payload_demod")))]
                    obs_cache[str(o["id"])] = {k: o.get(k) for k in ("tle0", "norad_cat_id", "start", "end", "max_altitude",
                                                                    "transmitter_mode", "status")}
                    if fr:
                        with lock:
                            usage.setdefault("tframes", {})[str(o["id"])] = {"t": int(a), "urls": fr[:300],
                                                                            "norad": o.get("norad_cat_id"), "sat": (sat_name(o) or "")[:60]}
                        passes += 1
                        nfr += len(fr[:300])
                if oldest is not None and oldest < cut:
                    break
                time.sleep(1)
            save_obs_cache()
            save_usage()
            say("busy", "Decoding the packets kept on this Pi…")
            with TLM_RUN:
                with tlm_lock:
                    tlm.update(sats={}, seen=[], n_undec=0, n_fail=0, n_hdr=0)
                TLM_NAMES.clear()
                tlm_round_inner(lambda i, n: say("busy", "Downloading and decoding packets from SatNOGS: %d of %d "
                                                       "(%d passes). Results appear as it goes." % (i, n, passes)))
            with tlm_lock:
                n = sum(x.get("frames", 0) for x in tlm["sats"].values())
            say("ok", "Done: %d packets with values from %d satellites (%d passes from SatNOGS, plus the packets kept on this Pi)."
                % (n, len(tlm["sats"]), passes))
        except Exception as e:
            say("failed", str(e)[:200])
    if (tlm.get("refetch") or {}).get("state") != "busy":
        say("busy", "Starting…")
        threading.Thread(target=job, daemon=True).start()


def tlm_process(frames, seen):
    """Decode a batch of (hash, raw, obs id, time) and store the results straight away."""
    decs, items, meta = catalog.get("dec") or {}, [], {}
    for h, raw, oid, t, norad, name in frames:
        if h in seen or h in meta:
            continue
        seen.add(h)
        dec = decs.get(str(norad))
        if not dec:
            tlm["n_undec"] = tlm.get("n_undec", 0) + 1
            continue
        meta[h] = (norad, name, oid, t)
        items.append((h, dec[0], raw))
    got = {}
    for i in range(0, len(items), 400):
        got.update(tlm_decode(items[i:i + 400]))
    for norad, name in {(m[0], m[1]) for h, m in meta.items() if got.get(h)}:
        try:
            tlm_dash_for(norad, name)                   # SatNOGS's labels, units and conversions
        except Exception:
            pass
    with tlm_lock:
        for h, f in got.items():
            if f:
                norad, name, oid, t = meta[h]
                tlm_store(norad, name, oid, t, f)
            else:
                tlm["n_fail"] = tlm.get("n_fail", 0) + 1      # a packet type the decoder doesn't know
        tlm["seen"] = list(seen)[-30000:]
        tlm["at"] = time.time()
        tlm_save()


def tlm_round_inner(progress=None):
    if not tlm_have():
        return
    if sched_guard() or (light_pi() and pass_now(station_id())[0]):
        return                                          # never while recording
    seen = set(tlm["seen"])
    # 1. packets the grader kept on this Pi. Each pass's satellite is looked up once (cached); at most
    #    20 new lookups a round, so a busy station never runs into SatNOGS's request limit.
    try:
        names = sorted(os.listdir(FRAMES))
    except OSError:
        names = []
    frames, lookups = [], 0
    for n in names:
        m = FRAME_RE.match(n)
        if not m or n in TLM_NAMES:
            continue
        oid = m.group(1)
        if str(oid) not in obs_cache:
            if lookups >= 20:
                continue                                # next round
            lookups += 1
        try:
            norad, name = obs_norad(oid)
        except Exception:
            continue                                    # try again next round
        try:
            path = os.path.join(FRAMES, n)
            raw = frame_bytes(open(path, "rb").read(65536))   # the client wraps each packet in JSON (base64 "pdu")
        except OSError:
            continue
        TLM_NAMES.add(n)
        frames.append((hashlib.sha1(raw).hexdigest()[:16], raw, oid, frame_time(n, os.path.getmtime(path)), norad, name))
    if frames:
        tlm_process(frames, seen)
    # 2. packets of the last week's passes on SatNOGS, downloaded and decoded in batches of 150
    with lock:
        both = dict(usage.get("frames", {}), **usage.get("tframes", {}))
        todo = [(oid, u, d) for oid, d in both.items() if d["t"] > time.time() - 7 * 86400 for u in d["urls"]
                if ("u:" + u) not in seen]
    for i in range(0, len(todo), 150):
        if progress:
            progress(i, len(todo))
        batch = []
        for oid, u, d in todo[i:i + 150]:
            try:
                with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=20) as r:
                    raw = frame_bytes(r.read(65536))
            except Exception:
                continue
            seen.add("u:" + u)
            batch.append((hashlib.sha1(raw).hexdigest()[:16], raw, oid, frame_time(u, d["t"]), d.get("norad"), d.get("sat") or ""))
        tlm_process(batch, seen)


TLM_NAMES = set()                                    # frame files already read (they never change)


def tlm_new_files():
    """True when the grader has kept frame files this loop hasn't read yet (a cheap directory listing)."""
    try:
        return any(FRAME_RE.match(n) and n not in TLM_NAMES for n in os.listdir(FRAMES))
    except OSError:
        return False


def tlm_save():
    try:
        with open(TLM_FILE + ".tmp", "w") as f:
            json.dump({k: tlm.get(k, 0) for k in ("sats", "seen", "n_undec", "n_fail", "n_hdr")}, f, separators=(",", ":"))
        os.replace(TLM_FILE + ".tmp", TLM_FILE)
    except OSError:
        pass


def tlm_loop():
    try:
        d = json.load(open(TLM_FILE))
        tlm.update({k: d[k] for k in ("sats", "seen", "n_undec", "n_fail", "n_hdr") if k in d})
        try:
            tlm_dash.update(json.load(open(TLM_DASH_FILE)))
        except (OSError, ValueError):
            pass
        for n in [n for n, s in tlm["sats"].items() if not any(not TLM_HDR.match(k) for k in s.get("fields") or {})]:
            del tlm["sats"][n]                          # header-only entries from the first test build
    except (OSError, ValueError):
        pass
    time.sleep(60)
    last = 0
    while True:
        c = digi_conf()
        # every 2 minutes look for new packet files (cheap); decode as soon as there are any, and
        # at least every 10 minutes for passes fetched back from SatNOGS
        if c["tlm"] and (tlm_new_files() or time.time() - last > 600 or not tlm_have()):
            last = time.time()
            if not tlm_have() and tlm["inst"].get("state") not in ("busy", "failed"):
                tlm_install()
            elif tlm_have() and time.time() - os.path.getmtime(TLM_LIB) > 30 * 86400 and tlm["inst"].get("state") != "busy":
                os.utime(TLM_LIB)
                tlm_install(upgrade=True)                # new satellites get decoders: refresh monthly
            try:
                tlm_round()
                tlm["err"] = None
            except Exception as e:
                tlm["err"] = str(e)[:200]
        time.sleep(120)


TLM_CONF = STATE + "/telemetry-conf.json"


def tlm_hidden():
    try:
        return {str(n) for n in json.load(open(TLM_CONF)).get("hidden") or []}
    except (OSError, ValueError, AttributeError):
        return set()


def save_tlm_hidden(norads):
    h = sorted({int(n) for n in norads if 0 < int(n) < 10 ** 7})[:500]
    with open(TLM_CONF + ".tmp", "w") as f:
        json.dump({"hidden": h}, f)
    os.replace(TLM_CONF + ".tmp", TLM_CONF)


def tlm_report():
    c = digi_conf()
    hidden = tlm_hidden()
    decs = catalog.get("dec") or {}
    with tlm_lock:
        sats = []
        for n, s in tlm["sats"].items():
            conv = (tlm_dash["sats"].get(n) or {}).get("fields") or {}
            f = s.get("fields") or {}
            hl = tlm_highlights(f, conv)
            hist = {}
            for label, k, val, unit in hl:
                h = (s.get("hist") or {}).get(k)
                if h and isinstance(val, (int, float)):
                    pts = [[t, tlm_convert(k, v, conv)[1]] for t, v in h]
                    hist[k] = [p for p in pts if isinstance(p[1], (int, float))]
            shown = {}
            for k, v in f.items():
                lab, val, unit = tlm_convert(k, v, conv)
                if lab or unit:
                    shown[k] = [lab or "", val, unit]
            dash = tlm_dash["sats"].get(n) or {}
            sats.append({"norad": int(n), "name": s.get("name"), "t": s.get("t"), "obs": s.get("obs"), "frames": s.get("frames"),
                         "hidden": n in hidden,
                         "hl": hl, "fields": f, "shown": shown, "hist": hist, "sat_id": (decs.get(n) or ["", ""])[1],
                         "dash": (GRAFANA + "/d/" + dash["uid"]) if dash.get("uid") else None})
        sats.sort(key=lambda x: -(x["t"] or 0))
        return {"on": c["tlm"], "installed": tlm_have(), "ver": tlm_version(), "inst": tlm["inst"], "err": tlm["err"],
                "at": tlm["at"], "sats": sats, "undecodable": tlm.get("n_undec", 0), "decoders": len(decs),
                "failed": tlm.get("n_fail", 0), "headers": tlm.get("n_hdr", 0), "refetch": tlm.get("refetch")}


def digi_loop():
    load_digi()
    time.sleep(45)
    while True:
        if digi_conf()["on"]:
            try:
                digi_round()
                digi["err"] = None
            except Exception as e:
                digi["err"] = str(e)[:200]
        time.sleep(120)


def digi_report(days=7, beacons=False):
    c = digi_conf()
    v, _ = read_config()
    cut = time.time() - max(1, min(DIGI_DAYS, days)) * 86400
    with digi_lock:
        pk = [p for p in digi["packets"] if p["t"] >= cut and (beacons or not p.get("own"))]
    calls = {p["src"] for p in pk if not p.get("own")}
    try:
        me = [float(v.get("satnogs_station_lat")), float(v.get("satnogs_station_lon"))]
    except (TypeError, ValueError):
        me = None
    return {"on": c["on"], "packets": pk[:1500], "stations": len(calls), "sats": sorted({p["sat"] or str(p["norad"]) for p in pk}),
            "me": me, "at": digi["at"], "err": digi["err"], "grader": grader_installed()}


# ---------- SSTV pictures (decoded by the grader's kit_sstv.py after each pass) ----------
NF_DIR = os.environ.get("DASH_NF", BIND_ROOT + "/satnogs_satnogs-client/opt/satnogs-non-free")
SSTV_CONF = os.environ.get("DASH_SSTV_CONF", "/var/lib/satnogs-grader/sstv.json")
# Satellites with an active SSTV transmitter in SatNOGS DB (December 2026)
SSTV_DEFAULT = [25544, 57172, 57189, 57180, 57182, 57203, 48274, 59112, 67287, 67290, 67291, 67279,
                100470, 49396, 32791, 39435, 60239]


def sstv_conf():
    try:
        c = json.load(open(SSTV_CONF))
        if isinstance(c, dict):
            return {"on": bool(c.get("on")), "upload": bool(c.get("upload", True)),
                    "sats": [int(n) for n in c.get("sats", []) if str(n).isdigit()]}
    except (OSError, ValueError, TypeError):
        pass
    return {"on": False, "upload": True, "sats": list(SSTV_DEFAULT)}


def sstv_view():
    c = sstv_conf()
    try:
        log = json.load(open(os.path.join(NF_DIR, "sstv", "log.json")))[:8]
    except (OSError, ValueError):
        log = []
    name = lambda n: sat_name({"norad_cat_id": n}) or str(n)
    return dict(c, grader=grader_installed(), decoder=os.path.exists(os.path.join(NF_DIR, "kit_sstv.py")),
                names={str(n): name(n) for n in set(c["sats"]) | set(SSTV_DEFAULT)},
                default=SSTV_DEFAULT, log=log)


def save_sstv(body):
    sats = []
    for n in (body.get("sats") or [])[:60]:
        try:
            n = int(n)
        except (TypeError, ValueError):
            continue
        if 0 < n < 10 ** 6 and n not in sats:
            sats.append(n)
    c = {"on": bool(body.get("on")), "upload": bool(body.get("upload", True)), "sats": sats}
    os.makedirs(os.path.dirname(SSTV_CONF), exist_ok=True)
    tmp = SSTV_CONF + ".tmp"
    with open(tmp, "w") as f:
        json.dump(c, f)
    os.chmod(tmp, 0o644)
    os.replace(tmp, SSTV_CONF)
    return c


# ---------- Meteor-M weather pictures (recorded and decoded by the grader, see grade_watcher.py) ----------
M_DIR = os.path.join(NF_DIR, "meteor")
M_CONF = os.path.join(M_DIR, "conf.json")
METEOR_SATS = [57166, 59051]                    # METEOR M2-3, M2-4: LRPT on 137 MHz
M_SCRIPT = "python3 /opt/satnogs-non-free/kit_meteor.py %s {{ID}} {{BAUD}} {{SCRIPT_NAME}} {{TLE}}"
M_KEYS = {"satnogs_pre_observation_script": M_SCRIPT % "pre", "satnogs_post_observation_script": M_SCRIPT % "post"}
UNSAFE_KEYS = set(M_KEYS)                       # written as !unsafe so Ansible leaves the {{...}} alone
m_inst = {"state": "", "msg": "", "lines": [], "at": 0}
m_env = {"at": 0, "val": None}


def meteor_conf():
    try:
        c = json.load(open(M_CONF))
        if isinstance(c, dict):
            return {"on": bool(c.get("on")), "upload": bool(c.get("upload", True)),
                    "sats": [int(n) for n in c.get("sats", METEOR_SATS) if str(n).isdigit()] or list(METEOR_SATS)}
    except (OSError, ValueError, TypeError):
        pass
    return {"on": False, "upload": True, "sats": list(METEOR_SATS)}


def satdump_version():
    r = subprocess.run(["dpkg-query", "-W", "-f", "${Status} ${Version}", "satdump"], capture_output=True, text=True)
    m = re.match(r"install ok installed (\S+)", r.stdout or "")
    return m.group(1) if m and shutil.which("satdump") else None


def satdump_candidate():
    r = subprocess.run(["apt-cache", "policy", "satdump"], capture_output=True, text=True, timeout=60)
    m = re.search(r"Candidate:\s*(\S+)", r.stdout or "")
    return m.group(1) if m and m.group(1) != "(none)" else None


def satdump_install():
    """apt install satdump (Debian 13 has it), in the background with progress for the Settings card."""
    def job():
        def run(cmd):
            p = subprocess.Popen(["nice", "-n", "10"] + cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                 env=dict(os.environ, DEBIAN_FRONTEND="noninteractive"))
            for line in p.stdout:
                line = line.rstrip()
                if line:
                    m_inst["lines"] = (m_inst["lines"] + [line])[-12:]
                    if re.match(r"(Unpacking|Setting up|Get:\d+)", line):
                        m_inst["msg"] = line[:120]
            return p.wait()
        m_inst.update(state="busy", msg="Updating the list of software packages…", lines=[], at=time.time())
        try:
            run(["apt-get", "update"])
            if not satdump_candidate():
                raise RuntimeError("SatDump isn't in this Pi's software sources. Debian 13 (trixie) has it; "
                                   "older systems (Raspberry Pi OS bookworm) don't")
            m_inst["msg"] = "Installing SatDump (on a Pi 3 this can take 10 minutes or more)…"
            if run(["apt-get", "install", "-y", "--no-install-recommends", "satdump"]) != 0 or not satdump_version():
                raise RuntimeError("apt-get couldn't install it: " + (m_inst["lines"][-1] if m_inst["lines"] else "?"))
            m_inst.update(state="ok", msg="", at=time.time())
        except Exception as e:
            m_inst.update(state="failed", msg=str(e)[:240], at=time.time())
    if m_inst["state"] != "busy":
        threading.Thread(target=job, daemon=True).start()


def m_hooks():
    """'ours', 'none', or 'other' (someone set their own before/after-pass scripts)."""
    vals, _ = read_config()
    have = {k: (vals.get(k) or "").strip() for k in M_KEYS}
    if all(have[k] == M_KEYS[k] for k in M_KEYS):
        return "ours"
    if not any(have.values()) or all(not v or "kit_meteor.py" in v for v in have.values()):
        return "none"
    return "other"


def m_client_env():
    """Whether the running SatNOGS client has the before-pass script (checked once a minute)."""
    if time.time() - m_env["at"] > 60:
        r = subprocess.run(["docker", "exec", CLIENT, "printenv", "SATNOGS_PRE_OBSERVATION_SCRIPT"],
                           capture_output=True, text=True, timeout=30)
        m_env.update(at=time.time(), val=(r.stdout or "").strip())
    return m_env["val"]


def meteor_view():
    c = meteor_conf()
    try:
        log = json.load(open(os.path.join(M_DIR, "log.json")))[:8]
    except (OSError, ValueError):
        log = []
    hooks = m_hooks()
    env = m_client_env() if hooks == "ours" else None
    return dict(c, grader=grader_installed(), satdump=satdump_version(), install=dict(m_inst),
                hooks=hooks, hooks_live=bool(env) and "kit_meteor.py pre {{ID}}" in env, applying=apply_state()["running"],
                in_prio=sorted(n for n in c["sats"] if any(p["norad"] == n for p in sched_cfg()["priorities"])),
                names={str(n): sat_name({"norad_cat_id": n}) or str(n) for n in set(c["sats"])}, log=log,
                recorder=os.path.exists(os.path.join(NF_DIR, "kit_meteor.py")))


def save_meteor(body):
    """Returns (status, reply). Switching on: SatDump installed if needed, the before/after-pass
    scripts set in config.yml and applied (which restarts the client, so not during a pass)."""
    c = meteor_conf()
    on, up = bool(body.get("on")), bool(body.get("upload", True))
    hooks = m_hooks()
    if on and hooks == "other":
        return 409, {"error": "This station already has its own before/after-pass scripts (satnogs-setup > Advanced > "
                              "Scripts). Meteor pictures need those two settings; remove yours first."}
    want = dict(M_KEYS) if on else {k: None for k in M_KEYS}
    need_apply = (on and hooks != "ours") or (not on and hooks == "ours")
    if need_apply:
        if apply_state()["running"]:
            return 409, {"error": "An apply is already running; try again in a minute."}
        busy, why = pass_now(station_id(), 300)
        if busy or busy is None:
            return 409, {"error": "Not now: " + why + ". Switching this applies the settings, which restarts the "
                                  "SatNOGS client and would spoil the pass."}
    os.makedirs(M_DIR, exist_ok=True)
    c.update(on=on, upload=up)
    with open(M_CONF + ".tmp", "w") as f:
        json.dump(c, f)
    os.chmod(M_CONF + ".tmp", 0o644)
    os.replace(M_CONF + ".tmp", M_CONF)
    msg = []
    if body.get("add_prio"):
        with sched_cfg_lock:
            s = sched_cfg()
            have = {p["norad"] for p in s["priorities"]}
            for n in c["sats"]:
                if n not in have:
                    s["priorities"].append({"norad": n, "name": sat_name({"norad_cat_id": n}) or str(n), "prio": 60, "tx": ""})
            save_sched_cfg(s)
        msg.append("Both Meteors are on the Scheduler's priority list.")
    if on and not satdump_version():
        satdump_install()
        msg.append("Installing SatDump in the background.")
    if need_apply:
        write_config(want)
        start_apply("Meteor pictures " + ("on: before/after-pass scripts set" if on else "off: before/after-pass scripts removed"))
        m_env["at"] = 0
        msg.append("Applying the settings (the SatNOGS client restarts, about a minute).")
    msg.insert(0, ("Meteor pictures are on: passes scheduled on \"LRPT IQ recording usage\" are recorded and decoded."
                   if on else "Meteor pictures are off.") if body.get("on") is not None else "")
    return 200, {"ok": True, "msg": " ".join(m for m in msg if m)}


# ---------- rotator test (moves the rotator the same way the SatNOGS client does) ----------
CLIENT = "satnogs_satnogs-client"
ROT_PY = r"""
import json, os, sys
import Hamlib
Hamlib.rig_set_debug(Hamlib.RIG_DEBUG_NONE)
import time
m, p = os.environ.get("SATNOGS_ROT_MODEL", "ROT_MODEL_DUMMY"), os.environ.get("SATNOGS_ROT_PORT", "/dev/ttyUSB0")
baud = int(os.environ.get("SATNOGS_ROT_BAUD", 19200))       # the client's own default
out = {"model": m, "port": p, "baud": baud, "enabled": os.environ.get("SATNOGS_ROT_ENABLED", "")}
last = lambda e: ([l for l in Hamlib.rigerror(e).strip().splitlines() if l.strip()] or ["error %d" % e])[-1].strip()
try:
    # exactly as the SatNOGS client opens it (satnogsclient/rotator.py): model by NAME, port and speed
    if not hasattr(Hamlib, m):
        raise ValueError("the SatNOGS client can't use rotator model %r: it needs a Hamlib name such as "
                         "ROT_MODEL_GS232A, so passes won't track" % m)
    r = Hamlib.Rot(getattr(Hamlib, m))
    r.state.rotport.pathname = p
    r.state.rotport.parm.serial.rate = baud
    r.open()
    e = r.error_status
    if not e:
        c = sys.argv[1]
        if c == "goto":
            r.set_position(float(sys.argv[2]), float(sys.argv[3]))
        elif c == "stop":
            r.stop()
        elif c == "park":
            r.park()
        e = r.error_status
        if not e:
            if c != "read":
                time.sleep(1.5)          # controllers can still be busy with the command just sent
            for attempt in (1, 2):
                pos = r.get_position()
                e = r.error_status
                if not e:
                    break
                time.sleep(1)
            if not e:
                out["az"], out["el"] = round(pos[0], 1), round(pos[1], 1)
    if e:
        out["error"] = last(e)
        if "timed out" in out["error"].lower() or "timeout" in out["error"].lower():
            out["error"] = ("No answer from the controller at %d baud on %s. Check the rotator baud matches what the "
                            "controller shows at start-up. (%s)" % (baud, p, out["error"]))
    r.close()
except Exception as ex:
    out["error"] = str(ex)[:300] if isinstance(ex, ValueError) else repr(ex)[:200]
print(json.dumps(out))
"""
rot_lock = threading.Lock()
ROT_LIST_PY = r"""
import json
import Hamlib
Hamlib.rig_set_debug(Hamlib.RIG_DEBUG_NONE)
out = []
for n in dir(Hamlib):
    if not n.startswith("ROT_MODEL_") or not isinstance(getattr(Hamlib, n), int):
        continue
    mfg = mod = ""
    try:
        c = Hamlib.Rot(getattr(Hamlib, n)).caps
        mfg, mod = c.mfg_name or "", c.model_name or ""
    except Exception:
        pass
    out.append([n, getattr(Hamlib, n), mfg, mod])
print(json.dumps(out))
"""
ROT_COMMON = ["ROT_MODEL_GS232A", "ROT_MODEL_GS232B", "ROT_MODEL_EASYCOMM2", "ROT_MODEL_EASYCOMM3",
              "ROT_MODEL_SPID_ROT2PROG", "ROT_MODEL_SPID_MD01_ROT2PROG", "ROT_MODEL_NETROTCTL"]


def rotor_models():
    """Rotator models the SatNOGS client's Hamlib knows, cached per client image."""
    img = run(["docker", "inspect", "-f", "{{.Config.Image}}", CLIENT]).strip()
    f = STATE + "/rot-models.json"
    try:
        c = json.load(open(f))
        if c.get("image") == img and c.get("models"):
            return c["models"], True
    except (OSError, ValueError):
        pass
    try:
        r = subprocess.run(["docker", "exec", CLIENT, "python3", "-c", ROT_LIST_PY], capture_output=True, text=True, timeout=60)
        models = json.loads(r.stdout.strip().splitlines()[-1])
        if len(models) > 5:
            os.makedirs(STATE, exist_ok=True)
            json.dump({"image": img, "models": models}, open(f, "w"))
            return models, True
    except Exception:
        pass
    return [[n, k, "", ""] for k, n in sorted(ROT_NAMES.items())], False


ROT_PARK = STATE + "/rotor-park.json"


def park_file():
    try:
        with open(ROT_PARK) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def rotor_park():
    d = park_file()
    try:
        return {"az": float(d["az"]), "el": float(d["el"])}
    except (KeyError, TypeError, ValueError):
        return None


def park_after():
    return bool(park_file().get("after"))


def save_park(**kw):
    d = park_file()
    d.update(kw)
    os.makedirs(STATE, exist_ok=True)
    with open(ROT_PARK + ".tmp", "w") as f:
        json.dump(d, f)
    os.replace(ROT_PARK + ".tmp", ROT_PARK)


park_state = {"was": False, "ended": None}


def park_tick(st=park_state):
    """Park after each pass: 30 s after this station's observation ends, if no pass starts within 10 minutes."""
    if not park_after() or not rotor_info()["enabled"]:
        st.update(was=False, ended=None)
        wait_tick()
        return
    busy, _ = pass_now(station_id(), 0)
    if busy is None:
        return
    if busy:
        st.update(was=True, ended=None)
        return
    if st["was"]:
        st.update(was=False, ended=time.time())
    if not st["ended"] or time.time() - st["ended"] < 30:
        return
    st["ended"] = None
    if wait_tick(after_pass=True):            # the next pass is soon: wait at its start instead of parking
        return
    if share_conf().get("mode") == "client" and host_waits():
        return                                 # the host points the shared rotator at the next pass
    if share_conf().get("mode", "off") != "off":
        h = share_status().get("holder")
        if h:                                  # the other station's pass has the rotator now: leave it
            slog("Park after pass: skipped, %s has the rotator" % share_name(h))
            return
    p = rotor_park()
    out = rotor_cmd("goto", p["az"], p["el"], what="Park after pass") if p else rotor_cmd("park", what="Park after pass")
    if out.get("error"):
        slog("Park after pass: skipped (%s)" % out["error"][:150])


def host_waits():
    try:
        return bool(share_status().get("wait"))
    except Exception:
        return False


def park_loop():
    time.sleep(20)
    while True:
        try:
            park_tick()
            if park_after() and not park_state["ended"]:
                wait_tick()                    # a lone pass after a quiet spell: 4 minutes before it
        except Exception as e:
            slog("Park after pass: %s" % str(e)[:150])
        time.sleep(15)


# ----- wait at the next pass's starting point (2026.48) -----
# The SatNOGS client only starts moving the rotator when a pass begins, so the first 15-30 s (a minute for a
# pass tracked over the top) go by while the antenna travels. With this on, the station that drives the
# rotator (the host of a shared one, or a station with its own) points it at where the next pass starts,
# already turned round if that pass will be tracked over the top: right after a pass when the next one
# (on either station) is within 30 minutes, otherwise 4 minutes before it. Instead of parking then.
WAIT_SOON, WAIT_LONE = 30 * 60, 4 * 60
wait_state = {"pointed": None}


def wait_on():
    return bool(park_file().get("wait"))


def drives_rotor():
    """This station moves the rotator itself: it hosts the shared one, or has its own (not a client of another)."""
    m = share_conf().get("mode", "off")
    return m == "host" or (m == "off" and rotor_info()["enabled"])


def wait_passes():
    """Observations of the stations using this rotator, soonest first: [(start, end, obs, station)]."""
    sids = [station_id()] + ([linked_station()] if share_conf().get("mode") == "host" and linked_station() else [])
    out = []
    for sid in sids:
        if not sid:
            continue
        try:
            ups = cached("upcoming-%s" % sid, 600, lambda sid=sid: upcoming(sid))
        except Exception:
            continue
        for o in ups or []:
            s, e = iso_s(o.get("start")), iso_s(o.get("end"))
            if s and e:
                out.append((s, e, o, sid))
    return sorted(out, key=lambda x: x[0])


def start_point(o, sid):
    """Where a pass starts, as the rotator will be sent there (turned round if it will be flipped)."""
    path = pass_path(o, sid)
    if not path:
        return None
    az, el = path[0][0], max(0.0, path[0][1])
    azs = [a for a, _ in path]
    stop = stop_az()
    flip = bool(share_conf().get("flip")) and crosses(azs, stop) and not crosses([(a + 180) % 360 for a in azs], stop)
    if flip:
        az, el = flip_azel(az, el)
    return round(az, 1), round(el, 1), flip


def wait_tick(after_pass=False, st=wait_state):
    """Point the rotator at the next pass's start if it's time. Returns True if it did (or nothing is needed)."""
    if not wait_on() or not drives_rotor():
        return False
    now = time.time()
    passes = wait_passes()
    if any(s <= now <= e + 20 for s, e, _, _ in passes):
        return True                            # a pass has the rotator
    nxt = next(((s, e, o, sid) for s, e, o, sid in passes if s > now + 20), None)
    if not nxt or nxt[0] - now > (WAIT_SOON if after_pass else WAIT_LONE):
        return False
    s, e, o, sid = nxt
    if st["pointed"] == o.get("id"):
        return True
    if share_conf().get("mode") == "host" and share["holder"]:
        return True                            # someone is using it right now
    sp = start_point(o, sid)
    if not sp:
        return False
    st["pointed"] = o.get("id")
    az, el, flip = sp
    what = "Waiting for %s (station %s) at its start%s" % (o.get("sat") or "the next pass", sid, ", over the top" if flip else "")
    out = rotor_cmd("goto", az, el, what=what, ahead=0)
    if out.get("error"):
        slog("%s: skipped (%s)" % (what, out["error"][:150]))
    return True


def rotor_info():
    v, _ = read_config()
    return {"enabled": as_bool(v.get("satnogs_rot_enabled", "false")), "model": v.get("satnogs_rot_model", ""),
            "port": v.get("satnogs_rot_port", ""), "flip": as_bool(v.get("satnogs_rot_flip", "false")),
            "baud": v.get("satnogs_rot_baud", ""), "park": rotor_park(), "park_after": park_after(), "wait": wait_on()}


def rotor_cmd(cmd, az=None, el=None, what="Rotator test", ahead=None):
    """Run one rotator command inside the client container. Returns a dict with az/el or error.
    ahead: refuse if a pass starts within this many seconds (default 10 minutes; 60 s for a read)."""
    info = rotor_info()
    if not info["enabled"]:
        return {"error": "No rotator is set up: turn on 'Rotator in use' in Settings and Apply first."}
    busy, why = pass_now(station_id(), ahead if ahead is not None else 600 if cmd != "read" else 60)
    if busy or busy is None:                 # even reading opens the rotator, which the client owns in a pass
        return {"error": "Not now: " + why + ". The rotator belongs to the SatNOGS client during a pass."}
    args = [cmd] + (["%.1f" % az, "%.1f" % el] if cmd == "goto" else [])
    if not rot_lock.acquire(timeout=25):
        return {"error": "Another rotator command is still running."}
    try:
        r = subprocess.run(["docker", "exec", CLIENT, "python3", "-c", ROT_PY] + args,
                           capture_output=True, text=True, timeout=40)
    except subprocess.TimeoutExpired:
        return {"error": "The rotator didn't answer within 40 seconds."}
    finally:
        rot_lock.release()
    try:
        out = json.loads((r.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": "Couldn't talk to the SatNOGS client container: " + (r.stderr or "no answer").strip()[-200:]}
    # the test runs inside the client, so it sees what the client actually runs with
    want = (str(info["model"]), str(info["port"]))
    want_baud = str(info.get("baud") or "19200")
    if str(out.get("enabled", "")).lower() != "true":
        out["warn"] = "The SatNOGS client is running without the rotator switched on, so passes won't track. Apply your settings (Review changes, Apply)."
    elif (str(out.get("model", "")), str(out.get("port", ""))) != want:
        out["warn"] = ("Saved settings (%s on %s) aren't applied yet: the client still runs with %s on %s. "
                       "Apply them (Review changes, Apply)." % (want[0], want[1], out.get("model"), out.get("port")))
    elif str(out.get("baud", "")) != want_baud and not str(info["port"]).count(":"):
        out["warn"] = ("Saved rotator baud (%s) isn't applied yet: the client still talks at %s. Apply it (Review changes, Apply)."
                       % (want_baud, out.get("baud")))
    if cmd != "read" and "error" not in out:
        slog("%s: %s%s" % (what, cmd, " az %.0f el %.0f" % (az, el) if cmd == "goto" else ""))
    return out


# ---------- shared rotator: one rotator, several stations, first come first served ----------
# The station with the controller's USB cable runs Hamlib's rotctld (on 127.0.0.1) and this broker on the
# network port (4533). Every station's SatNOGS client, the host's own included, uses ROT_MODEL_NETROTCTL at
# host:4533. The client opens that connection when an observation starts and closes it when it ends, so the
# first station to send a move command holds the rotator until it disconnects; move commands from the other
# station meanwhile get "RPRT 0" without reaching the rotator (position reads still work, so its client
# carries on and simply records wherever the antenna points).
import socket, socketserver

SHARE_FILE = STATE + "/rotor-share.json"
SHARE_BACK = 14533                                # rotctld, local only
SHARE_IDLE = 30 * 60                              # a holder that sends nothing for this long lets go
MOVE_CMDS = {"P", "M", "K", "S", "R", "\\set_pos", "\\move", "\\park", "\\stop", "\\reset"}
share = {"holder": None, "since": 0, "last": 0, "log": [], "rotctld": "off", "err": None, "server": None, "proc": None}
share_lock = threading.Lock()


def share_conf():
    try:
        c = json.load(open(SHARE_FILE))
        if isinstance(c, dict):
            return c
    except (OSError, ValueError):
        pass
    return {"mode": "off"}


def is_me(ip):
    """This station: its own address, localhost, or its SatNOGS client's Docker network (172.16-31.x)."""
    if not ip:
        return False
    if ip == lan_ip() or ip.startswith("127."):
        return True
    m = re.match(r"172\.(\d+)\.", ip)
    return bool(m and 16 <= int(m.group(1)) <= 31)


def share_name(ip):
    if is_me(ip):
        return "this station"
    ln = share_conf().get("linked")
    return "station %s (%s)" % (ln, ip) if ln else ip


share_seen = {}


def share_log(msg):
    with share_lock:
        share["log"].insert(0, [int(time.time()), msg])
        del share["log"][40:]


def is_move(line):
    tok = line.strip().lstrip("+;|,").split(" ", 1)[0] if line.strip() else ""
    return tok in MOVE_CMDS


def share_take(who):
    """First come first served: True if `who` may move the rotator now."""
    now = time.time()
    with share_lock:
        h = share["holder"]
        if h and h != who and now - share["last"] > SHARE_IDLE:
            share["log"].insert(0, [int(now), "%s let go (nothing sent for %d min)" % (share_name(h), SHARE_IDLE // 60)])
            h = share["holder"] = None
        if h is None:
            share.update(holder=who, since=now)
            share["log"].insert(0, [int(now), "%s took the rotator" % share_name(who)])
        if share["holder"] == who:
            share["last"] = now
            return True
        return False


def share_drop(who):
    with share_lock:
        if share["holder"] == who:
            share["log"].insert(0, [int(time.time()), "%s gave the rotator back" % share_name(who)])
            share.update(holder=None, since=0)
        del share["log"][40:]


# ----- rotator moves (counted) and passes that cross the end stop (flipped) -----
# The broker sees every move command, so it counts them: motor starts and an estimate of moving time
# (Yaesu G-5500 speeds: about 5.7°/s in azimuth, 2.7°/s in elevation). Azimuth travel is worked out the
# way the rotator turns: it can't pass its end stop, so 350° to 10° with the stop at north is 340°.
# A pass whose path crosses the end stop would make the rotator swing round mid-pass. With "flip" on,
# such a pass is tracked over the top from the other side instead (azimuth + 180°, elevation 180° minus
# elevation): needs a rotator with 180° elevation, such as the G-5500. Positions read back are turned
# round again for the client, so it sees the antenna where it expects it.
MOVES_FILE = STATE + "/rotor-moves.json"
AZ_SPEED, EL_SPEED = 5.7, 2.7
moves = {"days": {}, "last": None, "saved": 0}


def load_moves():
    try:
        m = json.load(open(MOVES_FILE))
        if isinstance(m.get("days"), dict):
            moves["days"] = m["days"]
    except (OSError, ValueError, AttributeError):
        pass


def stop_az():
    return 180.0 if share_conf().get("stop") == "S" else 0.0


def az_travel(a1, a2, stop=0.0):
    """Degrees the rotator turns from a1 to a2 without passing its end stop."""
    return abs(((a2 - stop) % 360) - ((a1 - stop) % 360))


def count_move(az, el, now=None, who=None):
    now = now or time.time()
    last = moves["last"]
    moves["last"] = (az, el)
    if last is None:
        return
    daz, dele = az_travel(last[0], az, stop_az()), abs(el - last[1])
    if daz < 0.5 and dele < 0.5:
        return
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    d = moves["days"].setdefault(day, {"starts": 0, "secs": 0.0, "swings": 0})
    d["starts"] += 1
    d["secs"] = round(d["secs"] + max(daz / AZ_SPEED, dele / EL_SPEED), 1)
    if daz > 180:
        d["swings"] += 1                       # a long swing round: what flipping is meant to avoid
        share_log("long swing: azimuth %.0f° to %.0f° (%.0f° of turning)%s" % (last[0], az, daz, (" by " + share_name(who)) if who else ""))
    if now - moves["saved"] > 60:
        moves["saved"] = now
        for k in sorted(moves["days"])[:-31]:
            del moves["days"][k]
        try:
            with open(MOVES_FILE + ".tmp", "w") as f:
                json.dump({"days": moves["days"]}, f)
            os.replace(MOVES_FILE + ".tmp", MOVES_FILE)
        except OSError:
            pass


def moves_report():
    days = moves["days"]
    today = days.get(time.strftime("%Y-%m-%d"), {"starts": 0, "secs": 0, "swings": 0})
    past = [days[k] for k in sorted(days)[-8:-1] if k != time.strftime("%Y-%m-%d")]
    avg = {k: round(sum(d.get(k, 0) for d in past) / len(past), 1) for k in ("starts", "secs", "swings")} if past else None
    return {"today": today, "avg7": avg, "days": len(past)}


def crosses(azs, stop=0.0):
    """Does a run of azimuths (a few seconds apart) pass the end stop?"""
    rel = [(a - stop) % 360 for a in azs]
    return any(abs(b - a) > 180 for a, b in zip(rel, rel[1:]))


def pass_path(o, sid):
    """Azimuths and elevations of an observation, every 10 s, or None without orbit data."""
    if not (HAVE_SGP4 and o.get("tle1") and o.get("tle2")):
        return None
    meta = station_meta(sid)
    if meta.get("lat") is None:
        return None
    obs = _observer(meta["lat"], meta["lon"], meta.get("alt") or 0)
    sat = Satrec.twoline2rv(o["tle1"], o["tle2"])
    s, e = iso_s(o["start"]), iso_s(o["end"])
    out, t = [], s
    while t <= e:
        st = sat_state(sat, obs, t)
        if st:
            out.append((st[3], st[4]))
        t += 10
    return out


def flip_plan(who):
    """Called when a station's client starts moving the rotator: True if its current pass crosses the
    end stop and should be flipped. Looks the pass up in that station's schedule on SatNOGS."""
    c = share_conf()
    if not c.get("flip"):
        return False, None
    sid = station_id() if is_me(who) else linked_station()
    if not sid:
        return False, None
    try:
        ups = cached("upcoming-%s" % sid, 600, lambda: upcoming(sid))
    except Exception:
        return False, None
    now = time.time()
    o = next((p for p in ups if (iso_s(p.get("start")) or 0) - 180 <= now <= (iso_s(p.get("end")) or 0)), None)
    if not o:
        return False, None
    path = pass_path(o, sid)
    if not path:
        return False, o
    stop = stop_az()
    azs = [a for a, _ in path]
    if not crosses(azs, stop):
        return False, o
    if crosses([(a + 180) % 360 for a in azs], stop):
        return False, o                        # it would cross either way: leave it
    return True, o


def flip_azel(az, el):
    """Turned round: the same direction, reached over the top. Elevation kept within 0-180 (a client may
    ask for a little below the horizon at the start of a pass)."""
    return (az + 180) % 360, 180 - max(0.0, min(180.0, el))


class ShareHandler(socketserver.BaseRequestHandler):
    back_port = SHARE_BACK

    def handle(self):
        who = self.client_address[0]
        now = time.time()
        if now - share_seen.get(who, 0) > 600:   # once per pass, not for every Rotator test read
            share_log("%s connected" % share_name(who))
        share_seen[who] = now
        try:
            back = socket.create_connection(("127.0.0.1", self.back_port), timeout=10)
        except OSError as e:
            share_log("%s connected, but rotctld didn't answer (%s)" % (share_name(who), e.strerror or e))
            return                               # the client sees a refused rotator
        back.settimeout(None)
        self.request.settimeout(None)
        wlock = threading.Lock()                 # replies from rotctld and our own "RPRT 0" never interleave
        st = {"plan": None, "flip": False, "pending": 0}   # this connection: flip decided at its first move

        def pump_back():
            rbuf, got = b"", []
            try:
                while True:
                    d = back.recv(4096)
                    if not d:
                        break
                    if not st["flip"]:
                        with wlock:
                            self.request.sendall(d)
                        continue
                    rbuf += d                    # flipped pass: turn position replies round for the client
                    out = b""
                    while b"\n" in rbuf:
                        line, rbuf = rbuf.split(b"\n", 1)
                        if st["pending"]:
                            try:
                                got.append(float(line.strip()))
                            except ValueError:   # RPRT -n: the read failed
                                st["pending"] -= 1
                                got = []
                                out += line + b"\n"
                                continue
                            if len(got) == 2:
                                az, el = flip_azel(*got)
                                out += b"%f\n%f\n" % (az, el)
                                st["pending"] -= 1
                                got = []
                            continue
                        out += line + b"\n"
                    if out:
                        with wlock:
                            self.request.sendall(out)
            except OSError:
                pass
            finally:
                try:
                    self.request.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        t = threading.Thread(target=pump_back, daemon=True)
        t.start()
        buf = b""
        told = False
        try:
            while True:
                d = self.request.recv(4096)
                if not d:
                    break
                buf += d
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    text = line.decode("latin-1")
                    if is_move(text) and not share_take(who):
                        if not told:
                            told = True
                            share_log("%s wanted to move it, but %s has it: not passed on" % (share_name(who), share_name(share["holder"])))
                        with wlock:
                            self.request.sendall(b"RPRT 0\n")       # busy with the other station: not passed on
                        continue
                    m = re.match(r"\s*(P|\\set_pos)\s+(-?[\d.]+)\s+(-?[\d.]+)\s*$", text)
                    if m:
                        az, el = float(m.group(2)), float(m.group(3))
                        if st["plan"] is None:   # the pass's first move: flip it if it crosses the end stop
                            st["plan"] = False
                            if el <= 90:         # above 90 the client already flips by itself
                                try:
                                    st["plan"], o = flip_plan(who)
                                except Exception:
                                    st["plan"], o = False, None
                                if st["plan"]:
                                    share_log("%s: %s pass crosses the end stop, so it's tracked over the top from the other side"
                                              % (share_name(who), (o or {}).get("sat") or "this"))
                            st["flip"] = st["plan"]
                        if st["flip"]:
                            az, el = flip_azel(az, el)
                            line = ("%s %.2f %.2f" % (m.group(1), az, el)).encode()
                        count_move(az, el, who=who)
                    elif st["flip"] and re.match(r"\s*(p|\\get_pos)\s*$", text):
                        st["pending"] += 1
                    back.sendall(line + b"\n")
        except OSError:
            pass
        finally:
            share_drop(who)
            try:
                back.close()
            except OSError:
                pass


class ShareServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def rot_number(name):
    for n, num, _, _ in rotor_models()[0]:
        if n == name:
            return int(num)
    inv = {v: k for k, v in ROT_NAMES.items()}
    return inv.get(name)


def need_rotctld():
    if shutil.which("rotctld"):
        return None
    r = subprocess.run(["apt-get", "install", "-y", "-q", "libhamlib-utils"], capture_output=True, text=True,
                       timeout=900, env=dict(os.environ, DEBIAN_FRONTEND="noninteractive"))
    if r.returncode != 0 or not shutil.which("rotctld"):
        return "Couldn't install Hamlib's rotctld (libhamlib-utils): " + (r.stderr or r.stdout).strip()[-300:]
    return None


def share_loop():
    """Keep rotctld and the broker running while this station hosts the shared rotator."""
    time.sleep(5)
    while True:
        try:
            share_tick()
        except Exception as e:
            share["err"] = str(e)[:200]
        try:
            share_pending()
        except Exception as e:
            share_log("couldn't apply the rotator settings: %s" % str(e)[:150])
        time.sleep(10)


def share_changes(target):
    """The rotator settings that differ from what this station's client uses now."""
    if not target:
        return {}
    v, _ = read_config()
    ch = {}
    for k, want in target.items():
        cur = v.get(k, "")
        if KINDS.get(k) == "bool":
            if as_bool(cur or "false") != bool(want):
                ch[k] = want
        elif str(cur or "") != str(want or ""):
            ch[k] = want or None
    return ch


def share_apply(ch):
    """Apply now if no pass is near, else keep it for after the pass. Returns a message."""
    if not ch:
        return "This station's rotator settings were already right."
    busy, why = pass_now(station_id(), 300)
    if busy or busy is None or apply_state()["running"]:
        share["pending"] = ch
        return ("Saved. The rotator settings apply by themselves after the %s (applying restarts the SatNOGS client)."
                % (why.replace(" in progress", "") if busy else "next safe moment"))
    clean, errors = validate(ch)
    if errors:
        raise ValueError("Rotator settings: " + "; ".join("%s %s" % kv for kv in errors.items()))
    write_config(clean)
    share.pop("pending", None)
    start_apply("Shared rotator: changed " + ", ".join(sorted(clean)))
    with lock:
        cache.pop("station", None)
    return "Saved, and applying the rotator settings now (the SatNOGS client restarts)."


def share_pending():
    ch = share.get("pending")
    if not ch or apply_state()["running"]:
        return
    busy, _ = pass_now(station_id(), 300)
    if busy is False:
        share_log("applying the rotator settings saved earlier")
        share_apply(ch)


share_pill_cache = {"at": 0, "v": None}


def share_pill():
    """Header pill: who shares the rotator and who holds it now. Reused for 15 s."""
    c = share_conf()
    if c.get("mode", "off") == "off":
        return None
    if time.time() - share_pill_cache["at"] < 15:
        return share_pill_cache["v"]
    st = share_status()
    h = st.get("holder")
    state = ("down" if c["mode"] == "client" and st.get("err") else
             "trouble" if c["mode"] == "host" and st.get("rotctld") not in ("running", "off", None) else
             "free" if not h else "here" if holder_here(c["mode"], h) else "other")
    v = {"mode": c["mode"], "linked": c.get("linked"), "state": state, "err": st.get("err")}
    share_pill_cache.update(at=time.time(), v=v)
    return v


def share_stop():
    p = share.get("proc")
    if p and p.poll() is None:
        p.terminate()
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()
    share["proc"] = None
    srv = share.get("server")
    if srv:
        srv.shutdown()
        srv.server_close()
        share["server"] = None
    share["rotctld"] = "off"


def share_tick():
    c = share_conf()
    if c.get("mode") != "host":
        if share.get("proc") or share.get("server"):
            share_stop()
        return
    dev, num = c.get("device", ""), rot_number(c.get("model", ""))
    if not num:
        share.update(rotctld="error", err="unknown rotator model %r" % c.get("model"))
        return
    p = share.get("proc")
    key = (dev, num, str(c.get("baud") or ""))
    if p and p.poll() is None and share.get("key") != key:
        share_stop()                            # settings changed: start again with the new ones
        p = None
    if not (p and p.poll() is None):
        if not os.path.exists(dev):
            share.update(rotctld="waiting", err="the controller %s isn't there (unplugged or switched off?)" % dev)
            return
        err = need_rotctld()
        if err:
            share.update(rotctld="error", err=err)
            return
        cmd = ["rotctld", "-m", str(num), "-r", dev, "-T", "127.0.0.1", "-t", str(SHARE_BACK)]
        if c.get("baud"):
            cmd += ["-s", str(c["baud"])]
        os.makedirs(STATE, exist_ok=True)
        share["proc"] = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=open(ROTCTLD_LOG, "w"))
        share["key"] = key
        share_log("rotctld started for %s on %s" % (c.get("model"), dev))
        time.sleep(1)
    if share["proc"].poll() is None:
        share.update(rotctld="running", err=None)
    else:
        why = rotctld_why()
        if share.get("err") != why:
            share_log("rotctld stopped: " + why)
        share.update(rotctld="stopped", err=why)
    if not share.get("server"):
        port = int(c.get("port") or 4533)
        srv = ShareServer(("0.0.0.0", port), ShareHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        share["server"] = srv
        share_log("sharing the rotator on port %d" % port)


ROTCTLD_LOG = STATE + "/rotctld.log"


def rotctld_why():
    try:
        lines = [l.strip() for l in open(ROTCTLD_LOG, errors="replace") if l.strip()]
    except OSError:
        lines = []
    return (lines[-1][:200] if lines else "no message (exit code %s)" % share["proc"].returncode)


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.0.2.1", 9))            # no packet is sent: this only picks the outgoing address
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return ""


def share_status(remote=False):
    """remote: another station is asking, so answer from here only (never ask onwards: no loops)."""
    c = share_conf()
    with share_lock:
        st = {"mode": c.get("mode", "off"), "holder": share["holder"], "since": int(share["since"]) or None,
              "log": share["log"][:15], "rotctld": share["rotctld"], "err": share["err"],
              "pending": sorted(share.get("pending") or [])}
    if c.get("mode") == "host":
        st["address"] = "%s:%s" % (lan_ip(), c.get("port") or 4533)
    elif c.get("mode") == "client" and c.get("address") and not remote:
        host = c["address"].split(":")[0]       # ask the host station's dashboard who holds it
        try:
            with urllib.request.urlopen("http://%s:%d/api/rotorshare?local=1" % (host, PORT), timeout=4) as r:
                h = json.load(r)
            st.update(holder=h.get("holder"), since=h.get("since"), log=[[t, host_words(m, c)] for t, m in h.get("log", [])[:15]],
                      rotctld=h.get("rotctld"), err=h.get("err"))
        except Exception as e:
            st["err"] = "couldn't reach the host station's dashboard at %s: %s" % (host, str(e)[:80])
    st["me"] = lan_ip()
    st["holder_here"] = holder_here(st["mode"], st.get("holder"))
    st["conf"] = {k: c.get(k) for k in ("model", "device", "baud", "address", "linked") if c.get(k) is not None}
    st["flip"], st["stop"] = bool(c.get("flip")), c.get("stop") or "N"
    st["wait"] = wait_on() if c.get("mode") == "host" else None
    if c.get("mode") == "host":
        st["moves"] = moves_report()
    return st


def holder_here(mode, holder):
    """Is the station holding the rotator this one? On the host, its own SatNOGS client connects from Docker's
    network (172.16-31.x), so that counts as here. A station using another's rotator only connects from its own
    address: a Docker address there is the host's own client, not this station (2026.42.0 fix: both showed
    "in use here")."""
    if not holder:
        return False
    return holder == lan_ip() if mode == "client" else is_me(holder)


def host_words(msg, c):
    """The host's log, read on the other station: the host's "this station" is the linked station, and the
    host's name for this one ("station 1920 (192.168.0.250)") is this station."""
    me = lan_ip()
    msg = re.sub(r"station \d+ \(%s\)" % re.escape(me), "\x00", msg) if me else msg
    msg = msg.replace("this station", "station %s" % c.get("linked") if c.get("linked") else "the host station")
    return msg.replace("\x00", "this station")


def save_share(body):
    mode = body.get("mode")
    if mode not in ("off", "host", "client"):
        raise ValueError("bad mode")
    c = {"mode": mode}
    if mode == "host":
        model, dev, baud = str(body.get("model", "")).strip(), str(body.get("device", "")).strip(), str(body.get("baud", "")).strip()
        if not re.fullmatch(r"ROT_MODEL_[A-Z0-9_]+", model) or model == "ROT_MODEL_NETROTCTL":
            raise ValueError("Controller model: pick the controller itself, such as ROT_MODEL_GS232B")
        if not re.fullmatch(r"/dev/[\w/.:-]{1,120}", dev):
            raise ValueError("Controller device: such as /dev/ttyUSB0 or a /dev/serial/by-id/ name")
        if baud and baud not in ("1200", "2400", "4800", "9600", "19200", "38400", "57600", "115200"):
            raise ValueError("Baud: pick one from the list")
        c.update(model=model, device=dev, baud=baud, port=4533)
    if mode == "client":
        addr = str(body.get("address", "")).strip()
        if not re.fullmatch(r"[\w.-]{1,100}:\d{2,5}", addr):
            raise ValueError("Rotator address: host:port, such as 192.168.0.224:4533")
        if is_me(addr.split(":")[0]) or addr.split(":")[0] == "localhost":
            raise ValueError("Rotator address: that's this station. Use the address of the station with the controller's USB cable")
        c["address"] = addr
    linked = str(body.get("linked", "")).strip()
    if linked and not re.fullmatch(r"\d{1,6}", linked):
        raise ValueError("Linked station: its SatNOGS station number")
    if linked:
        c["linked"] = int(linked)
    old = share_conf()
    for k in ("flip", "stop"):                   # kept: set with their own switch on the card
        if k in old:
            c[k] = old[k]
    os.makedirs(STATE, exist_ok=True)
    with open(SHARE_FILE + ".tmp", "w") as f:
        json.dump(c, f)
    os.replace(SHARE_FILE + ".tmp", SHARE_FILE)
    # what this station's own SatNOGS client should use (filled into Settings > Rotator for Review/Apply)
    target = None
    if mode == "host":
        target = {"satnogs_rot_enabled": True, "satnogs_rot_model": "ROT_MODEL_NETROTCTL",
                  "satnogs_rot_port": "%s:4533" % lan_ip(), "satnogs_rot_baud": ""}
    elif mode == "client":
        target = {"satnogs_rot_enabled": True, "satnogs_rot_model": "ROT_MODEL_NETROTCTL",
                  "satnogs_rot_port": c["address"], "satnogs_rot_baud": ""}
    return c, target


def save_share_flip(body):
    """The end stop and whether passes crossing it are flipped: saved on their own, no Apply needed
    (the broker reads them at the start of each pass)."""
    c = share_conf()
    if c.get("mode") != "host":
        raise ValueError("Only the station with the rotator (sharing it) does this")
    stop = body.get("stop", c.get("stop") or "N")
    if stop not in ("N", "S"):
        raise ValueError("bad end stop")
    c.update(flip=bool(body.get("flip")), stop=stop)
    with open(SHARE_FILE + ".tmp", "w") as f:
        json.dump(c, f)
    os.replace(SHARE_FILE + ".tmp", SHARE_FILE)
    return c


def linked_station():
    try:
        return int(share_conf().get("linked") or 0) or None
    except (TypeError, ValueError):
        return None


# ---------- grade publishing (station-side grader + MQTT) ----------
GRADER_ENV = os.environ.get("DASH_GRADER_ENV", "/etc/default/satnogs-grade-publisher")
GRADER_UNIT = "satnogs-grade-publisher"
GRADER_STATUS = os.environ.get("DASH_GRADER_STATUS", "/var/lib/satnogs-grader/status.json")
MQTT_KEYS = ("MQTT_HOST", "MQTT_PORT", "MQTT_TOPIC", "MQTT_USER", "MQTT_PASS")
MQTT_BAD_PASS = set('"\\$`\n\r')
mqtt_lock = threading.Lock()


def read_env(path=GRADER_ENV):
    vals = {}
    try:
        for line in open(path):
            m = re.match(r"\s*([A-Z_][A-Z0-9_]*)=(.*)$", line.rstrip("\n"))
            if m:
                v = m.group(2).strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                vals[m.group(1)] = v
    except OSError:
        pass
    return vals


def grader_installed():
    return os.path.exists("/etc/systemd/system/%s.service" % GRADER_UNIT) or \
        os.path.exists("/lib/systemd/system/%s.service" % GRADER_UNIT)


def grader_status():
    """What the dashboard shows: is the grader running, where do grades go, did the last publish work."""
    if not grader_installed():
        return {"installed": False}
    e = read_env()
    g = {"installed": True,
         "active": run(["systemctl", "is-active", GRADER_UNIT]).strip() or "unknown"}
    if e.get("MQTT_HOST"):
        g["mqtt"] = {"host": e["MQTT_HOST"], "port": e.get("MQTT_PORT") or "1883",
                     "topic": e.get("MQTT_TOPIC") or "satnogs/grade"}
        try:
            g["waiting"] = len([f for f in os.listdir(GRADES) if f.endswith(".json")])
        except OSError:
            pass
    try:
        s = json.load(open(GRADER_STATUS))
        g.update({k: s.get(k) for k in ("last_ok", "last_obs", "last_err", "err_at")})
    except (OSError, ValueError):
        pass
    return g


def mqtt_view():
    if not grader_installed():
        return {"installed": False}
    e = read_env()
    return {"installed": True, "enabled": bool(e.get("MQTT_HOST")),
            "host": e.get("MQTT_HOST") or e.get("MQTT_HOST_OFF", ""),
            "port": e.get("MQTT_PORT") or "1883",
            "topic": e.get("MQTT_TOPIC") or "satnogs/%s/grade" % (station_id() or "grade"),
            "user": e.get("MQTT_USER", ""), "pass_set": bool(e.get("MQTT_PASS")),
            "have_client": bool(shutil.which("mosquitto_pub")),
            "backups": mqtt_backups()[:10]}


def mqtt_clean(body):
    """Check the MQTT form. Returns (values, errors). A blank password keeps the saved one
    unless clear_pass is set; the saved password never goes to the browser."""
    old, err = read_env(), {}
    on = bool(body.get("enabled"))
    host, port = str(body.get("host", "")).strip(), str(body.get("port", "1883")).strip() or "1883"
    topic, user = str(body.get("topic", "")).strip(), str(body.get("user", "")).strip()
    pw = str(body.get("password", ""))
    if on or host:
        if not re.fullmatch(r"[A-Za-z0-9.-]{1,100}", host):
            err["host"] = "Broker address: an IP address or host name, like 192.168.0.158"
    if not re.fullmatch(r"\d{1,5}", port) or not 1 <= int(port) <= 65535:
        err["port"] = "Port: a number 1-65535 (normally 1883)"
    if not re.fullmatch(r"[A-Za-z0-9/_.-]{1,100}", topic) or "//" in topic or topic.startswith("/"):
        err["topic"] = "Topic: letters, digits and / _ . - only, like satnogs/1920/grade"
    if user and not re.fullmatch(r"[A-Za-z0-9@._-]{1,64}", user):
        err["user"] = "User name: letters, digits and @ . _ - only"
    if pw and (len(pw) > 128 or set(pw) & MQTT_BAD_PASS):
        err["password"] = 'Password: up to 128 characters, without " \\ $ or `'
    if body.get("clear_pass"):
        pw = ""
    elif not pw:
        pw = old.get("MQTT_PASS", "")
    if not user:
        pw = ""
    return {"on": on, "host": host, "port": port, "topic": topic, "user": user, "pw": pw}, err


def mqtt_backups():
    try:
        return sorted(os.listdir(STATE + "/mqtt-backups"), reverse=True)
    except OSError:
        return []


def write_grader_env(v):
    """Rewrite the grader's settings file, keeping any other lines in it."""
    d = STATE + "/mqtt-backups"
    os.makedirs(d, exist_ok=True)
    os.chmod(d, 0o700)
    if os.path.exists(GRADER_ENV):
        name, n = time.strftime("grader-%Y%m%d-%H%M%S"), 0
        while os.path.exists(os.path.join(d, "%s%s.env" % (name, "-%d" % n if n else ""))):
            n += 1
        shutil.copy2(GRADER_ENV, os.path.join(d, "%s%s.env" % (name, "-%d" % n if n else "")))
        for old in mqtt_backups()[10:]:
            os.remove(os.path.join(d, old))
    keep = []
    try:
        for line in open(GRADER_ENV):
            if not re.match(r"\s*#\s*(MQTT|Changed from the station dashboard)|\s*MQTT_[A-Z_]*=", line):
                keep.append(line.rstrip("\n"))
    except OSError:
        keep = ["# Settings for the station-side grader (satnogs-grade-publisher)"]
    while keep and not keep[-1].strip():
        keep.pop()
    lines = keep + ["# Changed from the station dashboard " + time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())]
    if v["on"]:
        lines.append("MQTT_HOST=" + v["host"])
    else:
        lines.append("# MQTT off (empty MQTT_HOST): grades stay on the Pi for the dashboard")
        lines.append("MQTT_HOST=")
        lines.append("MQTT_HOST_OFF=" + v["host"])
    lines += ["MQTT_PORT=" + v["port"], "MQTT_TOPIC=" + v["topic"]]
    if v["user"]:
        lines.append("MQTT_USER=" + v["user"])
        if v["pw"]:
            lines.append('MQTT_PASS="%s"' % v["pw"])
    tmp = GRADER_ENV + ".dash"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, GRADER_ENV)


def need_mosquitto():
    if shutil.which("mosquitto_pub"):
        return None
    r = subprocess.run(["apt-get", "install", "-y", "-q", "mosquitto-clients"], capture_output=True, text=True,
                       timeout=900, env=dict(os.environ, DEBIAN_FRONTEND="noninteractive"))
    if r.returncode != 0 or not shutil.which("mosquitto_pub"):
        return "Couldn't install mosquitto-clients: " + (r.stderr or r.stdout).strip()[-300:]
    return None


def restart_grader():
    r = subprocess.run(["systemctl", "restart", GRADER_UNIT], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        return "The grader didn't restart: " + (r.stderr or r.stdout).strip()[-300:]
    time.sleep(2)
    st = run(["systemctl", "is-active", GRADER_UNIT]).strip()
    return None if st == "active" else "The grader is %s after restarting; see: sudo journalctl -u %s -n 20" % (st or "not running", GRADER_UNIT)


def mqtt_test(v):
    """Publish one test message with the values in the form (saved or not)."""
    err = need_mosquitto()
    if err:
        return False, err
    msg = json.dumps({"test": True, "station": station_id(), "obs_id": 0, "verdict": "test",
                      "note": "Test message from the station dashboard",
                      "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    cmd = ["mosquitto_pub", "-h", v["host"], "-p", v["port"], "-t", v["topic"], "-q", "1", "-m", msg]
    if v["user"]:
        cmd += ["-u", v["user"]] + (["-P", v["pw"]] if v["pw"] else [])
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except subprocess.TimeoutExpired:
        return False, "No answer from %s:%s within 15 s. Is the broker running and the address right?" % (v["host"], v["port"])
    if r.returncode != 0:
        return False, "The broker refused it: " + (r.stderr or r.stdout).strip()[-300:]
    return True, "Sent a test message to %s:%s on topic %s." % (v["host"], v["port"], v["topic"])


# ---------- versions ----------
LATEST_EVERY = 6 * 3600                          # how often to look for a new kit release (2026.48: was once a day)
latest = {"version": None, "checked": 0, "error": None, "pins": {}, "hub": None, "hub_dev": None, "hub_tags": []}
latest_lock = threading.Lock()


def vtuple(v):
    try:
        return tuple(int(x) for x in str(v).strip().split("."))
    except ValueError:
        return ()


def kit_key(v):
    """Order kit versions. Current numbering is YEAR.N.FIX (2026.31.0, then 2026.31.1 for a small
    fix, 2026.32.0 for the next release). The older date-style numbers (2026.12.30, 2027.01.01)
    had a month of 12 or less in the middle; they all count as older than any YEAR.N.FIX.
    (So N must stay above 12.)"""
    t = vtuple(v)
    if len(t) == 2:
        t = t + (0,)
    if len(t) != 3:
        return ()
    return (0,) + t if t[1] <= 12 else (1,) + t


def file_version(path):
    """KIT_VERSION written in an installed file; '' if the file predates version numbers."""
    try:
        m = re.search(r'^KIT_VERSION = "([0-9.]+)"', open(path).read(), re.M)
        return m.group(1) if m else ""
    except OSError:
        return None


STABLE_TAG = r"\d+(?:\.\d+)+(?:-\d+)?"            # 2.1.4-694, 2.2
DEV_TAG = r"\d+(?:\.\d+)+-unstable(?:-\d+)?"      # 2.2-unstable-695


def tag_key(tag):
    """Sort key for image tags like 2.1.4-694, 2.2 or 2.2-unstable-695
    (a build number sorts above none)."""
    m = re.fullmatch(r"(\d+(?:\.\d+)*)(?:-unstable)?(?:-(\d+))?", tag or "")
    return (vtuple(m.group(1)), int(m.group(2) or -1)) if m else ((), -1)


def check_satnogs():
    """What SatNOGS's setup tool pins, and the newest stable client image on Docker Hub.
    Returns True only if both lookups worked."""
    ok = True
    try:
        req = urllib.request.Request(SATNOGS_PINS, headers=UA)
        with urllib.request.urlopen(req, timeout=15) as r:
            text = r.read(20000).decode("utf-8", "replace")
        pins = {}
        for m in re.finditer(r"^docker_\w+_image:\s*['\"]?([\w./-]+):([\w.-]+)['\"]?\s*$", text, re.M):
            pins.setdefault(m.group(1), m.group(2))
        if pins:
            latest["pins"] = pins
        else:
            ok = False
    except Exception:
        ok = False
    try:
        req = urllib.request.Request(SATNOGS_HUB, headers=UA)
        with urllib.request.urlopen(req, timeout=15) as r:
            tags = [t.get("name", "") for t in json.load(r).get("results", [])]
        stable = [t for t in tags if re.fullmatch(STABLE_TAG, t)]
        dev = [t for t in tags if re.fullmatch(DEV_TAG, t) and re.search(r"-\d+$", t)]
        if stable:
            latest["hub"] = max(stable, key=tag_key)
        if dev:
            latest["hub_dev"] = max(dev, key=tag_key)
        # versions offered in Settings: newest first, builds with a number only
        pick = [t for t in stable + dev if re.search(r"-\d+$", t)]
        latest["hub_tags"] = sorted(set(pick), key=lambda t: (tag_key(t), "unstable" not in t), reverse=True)[:12]
        if not stable:
            ok = False
    except Exception:
        ok = False
    return ok


# ---------- updating the kit from the dashboard (2026.41.0) ----------
# The same install.sh you'd run in PuTTY, from the release's own tag (so exactly what was released), run as a
# transient systemd unit: the installer restarts this dashboard, which would kill it if it ran in here.
UPD_STATE = STATE + "/update.json"
UPD_LOG = STATE + "/update.log"
UPD_AUTO = STATE + "/autoupdate.json"
KIT_TAG_BASE = "https://raw.githubusercontent.com/Karl-VE6KDX/SatNOGS-Station-Kit/%s"


def upd_read():
    try:
        with open(UPD_STATE) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def upd_write(d):
    os.makedirs(STATE, exist_ok=True)
    with open(UPD_STATE + ".tmp", "w") as f:
        json.dump(d, f)
    os.replace(UPD_STATE + ".tmp", UPD_STATE)


def auto_update_on():
    try:
        with open(UPD_AUTO) as f:
            return bool(json.load(f).get("on"))
    except (OSError, ValueError, AttributeError):
        return False


def update_status():
    """The last update: running, restarting (installed, the old dashboard still answering), done or failed."""
    d = upd_read()
    lines = []
    try:
        with open(UPD_LOG, errors="replace") as f:
            lines = [re.sub(r"\x1b\[[0-9;]*m", "", l.rstrip("\n")) for l in f.readlines()[-80:]]   # no colour codes
    except OSError:
        pass
    ex = next((l for l in reversed(lines) if l.startswith("EXIT=")), None)
    if d.get("state") == "running":
        if ex is not None:
            t = ex[5:].strip()
            rc = int(t) if t.lstrip("-").isdigit() else 1
            if rc:
                d.update(state="failed", finished=time.time(), rc=rc)
                upd_write(d)
            elif KIT_VERSION == d.get("to") or d.get("only") == "grader":   # a grader-only update doesn't restart the dashboard
                d.update(state="done", finished=time.time(), rc=0)
                upd_write(d)
            else:
                d["state"] = "restarting"
        elif time.time() - d.get("started", 0) > 900:
            d.update(state="failed", finished=time.time(), rc=None, why="the installer didn't finish within 15 minutes")
            upd_write(d)
    d["log"] = [l for l in lines if not l.startswith("EXIT=")]
    d["auto"] = auto_update_on()
    d["kit"] = KIT_VERSION
    d["latest"] = latest["version"]
    d["newer"] = bool(latest["version"]) and kit_key(latest["version"]) > kit_key(KIT_VERSION)
    d["checked"] = latest["checked"]
    d["check_error"] = latest["error"]
    return d


def fetch_installer(ver):
    """install.sh from the release tag (v2026.41.0, or without the v). Returns (text, base url)."""
    last = None
    for tag in ("v" + ver, ver):
        base = KIT_TAG_BASE % tag
        try:
            with urllib.request.urlopen(urllib.request.Request(base + "/install.sh", headers=UA), timeout=30) as r:
                t = r.read(200000).decode("utf-8", "replace")
            if t.startswith("#!/bin/sh") and "SatNOGS Station Kit installer" in t:
                return t, base
            last = "the downloaded installer doesn't look right"
        except urllib.error.HTTPError as e:
            last = "no release tagged %s on GitHub (HTTP %s)" % (tag, e.code)
        except Exception as e:
            last = str(e)[:120]
    raise RuntimeError(last or "couldn't download the installer")


def start_update(auto=False):
    """Returns (ok, message)."""
    ver = latest["version"]
    behind = kit_behind()                       # the same test as the "Update available" banner
    if not ver or not behind:
        return False, "This station already runs the latest version (%s)." % KIT_VERSION
    only = "grader" if behind == ["grader"] else None   # dashboard newer (a test build) but grader older: just the grader
    d = upd_read()
    if d.get("state") == "running" and time.time() - d.get("started", 0) < 900:
        return False, "An update is already running."
    if apply_state()["running"]:
        return False, "Settings are being applied; try again when that's finished."
    busy, why = pass_now(station_id(), 1800 if auto else 600)
    if busy:
        return False, "Not now: %s. Updating restarts the station-side grader, so it waits for a gap between passes." % why
    if busy is None:
        return False, "Couldn't check for a pass in progress: %s." % why
    if not shutil.which("systemd-run"):
        return False, "systemd-run isn't available on this Pi; update with PuTTY instead."
    try:
        text, base = fetch_installer(ver)
    except RuntimeError as e:
        return False, "Couldn't get version %s: %s." % (ver, e)
    os.makedirs(STATE, exist_ok=True)
    script = STATE + "/install-update.sh"
    with open(script, "w") as f:
        f.write(text)
    flags = " --grader" if only else "" if grader_installed() else " --dashboard"   # update what this station has, nothing more
    with open(UPD_LOG, "w") as f:
        f.write("Updating SatNOGS Station Kit %s -> %s%s\n" % (KIT_VERSION, ver, " (automatic)" if auto else ""))
    unit = "kit-update-%d" % int(time.time())
    cmd = ["systemd-run", "--unit=" + unit, "--collect", "--setenv=KIT_BASE=" + base,
           "/bin/sh", "-c", "sh %s%s >> %s 2>&1; echo EXIT=$? >> %s" % (script, flags, UPD_LOG, UPD_LOG)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if r.returncode:
        return False, "Couldn't start the installer: " + (r.stderr or r.stdout).strip()[-200:]
    upd_write({"state": "running", "from": KIT_VERSION, "to": ver, "started": time.time(), "auto": auto, "unit": unit, "only": only})
    slog("Kit update to %s started%s" % (ver, " (automatic)" if auto else ""))
    if only:
        return True, "Updating the grader to %s (the dashboard is already newer). The SatNOGS client keeps running." % ver
    return True, "Updating to %s. The dashboard restarts in a minute or two; the SatNOGS client keeps running." % ver


def auto_update_tick():
    """Hourly: install a new release by itself if the station owner ticked Update automatically.
    Each version is tried at most every 6 hours, so a failing install doesn't repeat all day."""
    if not auto_update_on() or not latest["version"] or not kit_behind():
        return
    d = upd_read()
    if d.get("to") == latest["version"] and time.time() - d.get("started", 0) < 6 * 3600:
        return
    ok, msg = start_update(auto=True)
    if not ok:
        slog("Automatic kit update: " + msg)


def check_latest():
    """Every 6 hours, read KIT_VERSION from the kit's GitHub repo and SatNOGS's current versions.
    Failures stay quiet."""
    if time.time() - latest["checked"] < LATEST_EVERY:
        return
    latest["checked"] = time.time()
    sat_ok = check_satnogs()
    try:
        # KIT_VERSION holds the current number (YEAR.N.FIX). The old VERSION file stays frozen at a
        # date-style number above every old release, so stations on those keep seeing an update.
        v = None
        # the release file counts this station on GitHub: once a day; the checks in between read the repository copy
        count_now = counted() and time.time() - latest.get("counted_at", 0) > 22 * 3600
        urls = ([KIT_RELEASE_FILE] if count_now else []) + [KIT_REPO + "/KIT_VERSION"]
        for url in urls:     # release file (counted by GitHub), else the repository copy (not counted)
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=15) as r:
                    t = r.read(64).decode().strip()
                if re.fullmatch(r"\d{4}\.\d{1,4}(\.\d{1,4})?", t):
                    v = t
                    if url == KIT_RELEASE_FILE:
                        latest["counted_at"] = time.time()
                    break
            except Exception:
                continue
        if not v:
            raise RuntimeError("couldn't read KIT_VERSION from GitHub")
        latest.update(version=v, error=None)
    except Exception as e:
        latest["error"] = str(e)[:120]
        latest["checked"] = time.time() - LATEST_EVERY + 3600     # try again in an hour
    if not sat_ok:
        latest["checked"] = time.time() - LATEST_EVERY + 3600     # SatNOGS lookup failed: try again in an hour


def latest_loop():
    """Once a day whether or not anyone has the page open (check_latest keeps its own 24 h pace)."""
    time.sleep(120 + secrets.randbelow(1800))       # spread stations out after a power cut
    while True:
        if latest_lock.acquire(blocking=False):
            try:
                check_latest()
            except Exception:
                pass
            finally:
                latest_lock.release()
        try:
            auto_update_tick()
        except Exception as e:
            slog("Automatic kit update: %s" % str(e)[:150])
        time.sleep(3600)


def kit_behind(grader=False):
    """Which parts of the kit are older than the latest release: "dashboard" and/or "grader"."""
    ver = latest["version"]
    if grader is False:
        grader = file_version(os.path.join(os.path.dirname(GRADES), "grade_obs.py")) if grader_installed() else None
    behind = []
    if ver and kit_key(ver) > kit_key(KIT_VERSION):
        behind.append("dashboard")
    if grader is not None and ver and (not grader or kit_key(ver) > kit_key(grader)):
        behind.append("grader")
    return behind


def versions():
    if time.time() - latest["checked"] >= LATEST_EVERY and latest_lock.acquire(blocking=False):
        def go():
            try:
                check_latest()
            finally:
                latest_lock.release()
        threading.Thread(target=go, daemon=True).start()
    v = {"kit": KIT_VERSION, "latest": latest["version"]}
    if grader_installed():
        v["grader"] = file_version(os.path.join(os.path.dirname(GRADES), "grade_obs.py"))
        try:
            v["watcher"] = json.load(open(GRADER_STATUS)).get("watcher_version") or ""
        except (OSError, ValueError):
            v["watcher"] = ""
    v["update"] = kit_behind(v.get("grader"))
    # SatNOGS's own software: compare running images with what satnogs-setup would install
    pins, sat = latest.get("pins") or {}, {"behind": [], "client": None}
    hl = cached("health", 20, health)
    override = (read_config()[0].get(CLIENT_KEY) or "").strip()
    otag = override.rpartition(":")[2] if override else ""
    sat["track"] = "development" if "unstable" in otag else "fixed" if override else "stable"
    sat["chosen"] = otag
    for c in (hl.get("containers") or []):
        repo, _, tag = c.get("image", "").rpartition(":")
        if repo.endswith("/satnogs-client"):
            sat["client"] = {"running": tag, "pinned": pins.get(repo)}
            if sat["track"] == "development" and latest.get("hub_dev") \
                    and tag_key(latest["hub_dev"]) > tag_key(tag):
                sat["dev_update"] = {"running": tag, "newest": latest["hub_dev"]}
            if sat["track"] != "stable":
                continue                      # an image chosen in Settings: SatNOGS setup's pin doesn't apply
        if repo in pins and tag != pins[repo] and tag_key(pins[repo]) > tag_key(tag) \
                and not any(b["image"] == repo for b in sat["behind"]):
            sat["behind"].append({"image": repo, "running": tag, "pinned": pins[repo]})
    cl = sat["client"]
    if cl and cl.get("pinned") and latest.get("hub") and tag_key(latest["hub"]) > tag_key(cl["pinned"]):
        sat["published"] = latest["hub"]       # on Docker Hub, but SatNOGS setup doesn't install it yet
    if sat["track"] == "stable" and latest.get("hub_dev") and cl and tag_key(latest["hub_dev"]) > tag_key(cl["running"]):
        sat["dev_available"] = latest["hub_dev"]
    # a chosen version that won't run: offer the way back
    st = hl.get("client") or {}
    if st.get("state") in ("created", "exited") and st.get("error"):
        sat["start_error"] = st["error"]     # Docker couldn't start it (e.g. a device missing): not the version's fault
    elif override and (st.get("state") not in (None, "running") or (st.get("restarts") or 0) >= 3):
        sat["trouble"] = True
    sat["checked"] = bool(pins)
    v["satnogs"] = sat
    v["command"] = "curl -fLO %s/install.sh && sudo sh install.sh%s" % (KIT_REPO, "" if "grader" in v else " --dashboard")
    return v


PAGE_GZ = [None]                               # the page, compressed once


class Handler(BaseHTTPRequestHandler):
    server_version = "satnogs-dash/2"

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json", cookie=None):
        if not isinstance(body, (str, bytes)):
            body = json.dumps(body)
        b = body.encode() if isinstance(body, str) else body
        gz = (len(b) > 1400 and not ctype.startswith("image/")
              and "gzip" in (self.headers.get("Accept-Encoding") or ""))
        if gz:                                 # the page shrinks from ~85 KB to ~20 KB
            b = PAGE_GZ[0] if body is PAGE and PAGE_GZ[0] else gzip.compress(b, 6)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if gz:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline' https://cdnjs.cloudflare.com; script-src 'self' 'unsafe-inline' https://cdnjs.cloudflare.com; img-src 'self' data: https://s3.eu-central-1.wasabisys.com https://tile.openstreetmap.org; frame-ancestors 'none'")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(b)

    def user(self):
        return session_user(self.headers.get("Cookie"))

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        qs = urllib.parse.parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
        if path in ("/", "/view"):                      # /view: the full-screen classroom view of the same page
            self.send(200, PAGE, "text/html; charset=utf-8")
        elif path == "/api/status":
            self.send(200, status())
        elif path == "/api/usage":
            self.send(200, usage_report())
        elif path == "/api/pictures":
            self.send(200, pictures_report())
        elif re.fullmatch(r"/picture/data_\d{1,12}_[A-Za-z0-9._-]{1,120}\.(png|jpg)", path) and ".." not in path:
            f = os.path.join(PICTURES, path.rsplit("/", 1)[1])
            try:
                with open(f, "rb") as fh:
                    data = fh.read(16 * 1024 * 1024)
            except OSError:
                return self.send(404, "Not found", "text/plain")
            self.send(200, data, "image/png" if f.endswith(".png") else "image/jpeg")
        elif path == "/api/digi":
            try:
                days = int((qs.get("days") or ["7"])[0])
            except ValueError:
                days = 7
            self.send(200, digi_report(days, (qs.get("beacons") or ["0"])[0] == "1"))
        elif path == "/api/telemetry":
            self.send(200, tlm_report())
        elif path == "/api/digi/config":
            if not self.user():
                return self.send(401, {"error": "log in first"})
            self.send(200, dict(digi_conf(), default_topic=digi_topic(dict(digi_conf(), topic="")),
                                mqtt_host=read_env().get("MQTT_HOST", ""), grader=grader_installed()))
        elif path == "/api/session":
            self.send(200, {"user": self.user()})
        elif path == "/api/settings":
            if not self.user():
                return self.send(401, {"error": "log in first"})
            self.send(200, settings_view())
        elif path == "/api/mqtt":
            if not self.user():
                return self.send(401, {"error": "log in first"})
            self.send(200, mqtt_view())
        elif path == "/api/sstv":
            if not self.user():
                return self.send(401, {"error": "log in first"})
            self.send(200, sstv_view())
        elif path == "/api/wifi":
            if not self.user():
                return self.send(401, {"error": "log in first"})
            self.send(200, wifi_scan() if qs.get("scan") else {"job": wifi_job(), "nm": nm_ok(), "now": wifi_now()})
        elif path == "/api/meteor":
            if not self.user():
                return self.send(401, {"error": "log in first"})
            self.send(200, meteor_view())
        elif path == "/api/count":
            if not self.user():
                return self.send(401, {"error": "log in first"})
            self.send(200, {"count": counted()})
        elif path == "/api/live":
            try:
                self.send(200, cached("live", 30, live_view))
            except Exception as e:
                self.send(200, {"state": "none", "error": str(e)[:200]})
        elif path == "/api/watchdog":
            self.send(200, watchdog_status())
        elif path == "/api/update":
            self.send(200, update_status() if self.user() else {k: v for k, v in update_status().items() if k != "log"})
        elif path == "/api/rotorshare":           # who holds the shared rotator (read by the other station too)
            self.send(200, share_status(remote="local=1" in (urllib.parse.urlparse(self.path).query or "")))
        elif path == "/api/rotor/models":
            if not self.user():
                return self.send(401, {"error": "log in first"})
            models, full = rotor_models()
            self.send(200, {"models": models, "common": ROT_COMMON, "full": full})
        elif path == "/api/rotor":
            if not self.user():
                return self.send(401, {"error": "log in first"})
            self.send(200, rotor_info())             # position only on Read: opening Settings never touches the rotator
        elif path == "/api/apply":
            if not self.user():
                return self.send(401, {"error": "log in first"})
            self.send(200, apply_state())
        elif path == "/api/sched/state":
            if not self.user():
                return self.send(401, {"error": "log in first"})
            self.send(200, sched_state())
        elif path == "/api/sched/sats":
            if not self.user():
                return self.send(401, {"error": "log in first"})
            try:
                self.send(200, {"sats": sched_sats()})
            except Exception as e:
                self.send(502, {"error": str(e)[:300]})
        elif path == "/api/sched/search":
            if not self.user():
                return self.send(401, {"error": "log in first"})
            try:
                other = int((qs.get("station") or ["0"])[0] or 0)
                target = other_station(other) if other and str(other) != str(station_id()) else None
                self.send(200, {"sats": sat_search((qs.get("q") or [""])[0][:40], target)})
            except Exception as e:
                self.send(502, {"error": str(e)[:300]})
        elif path == "/api/sched/stations":
            if not self.user():
                return self.send(401, {"error": "log in first"})
            try:
                self.send(200, sched_stations())
            except Exception as e:
                self.send(502, {"error": str(e)[:300]})
        elif re.fullmatch(r"/waterfall/\d{1,12}\.png", path):
            f = os.path.join(WATERFALLS, path.rsplit("/", 1)[1])
            try:
                with open(f, "rb") as fh:
                    data = fh.read(8 * 1024 * 1024)
            except OSError:
                return self.send(404, "Not found", "text/plain")
            self.send(200, data, "image/png")
        elif path == "/api/sched/others":
            if not self.user():
                return self.send(401, {"error": "log in first"})
            self.send(200, {"obs": other_obs_view()})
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
                img_change = path == "/api/settings" and CLIENT_KEY in (body.get("changes") or {})
                busy, why = pass_now(station_id(), 1800 if img_change else 300)
                if busy:
                    return self.send(409, {"error": "Not now: " + why + ". " + (
                        "A version change downloads the new client first (it can take 10-20 minutes), then restarts it; "
                        "wait until there's a 30-minute gap before the next pass." if img_change else
                        "Applying restarts the client and would spoil it."), "can_force": False})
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

        if path in ("/api/mqtt", "/api/mqtt/test", "/api/mqtt/undo"):
            if not grader_installed():
                return self.send(400, {"error": "The station-side grader isn't installed."})
            if not mqtt_lock.acquire(blocking=False):
                return self.send(409, {"error": "Already saving; try again in a moment."})
            try:
                if path == "/api/mqtt/undo":
                    b = mqtt_backups()
                    if not b:
                        return self.send(400, {"error": "No earlier MQTT settings saved yet."})
                    src = os.path.join(STATE, "mqtt-backups", b[0])
                    shutil.copy2(src, GRADER_ENV + ".dash")
                    os.chmod(GRADER_ENV + ".dash", 0o600)
                    os.replace(GRADER_ENV + ".dash", GRADER_ENV)
                    os.remove(src)
                    what = "Restored the MQTT settings saved " + b[0][7:22]
                else:
                    v, errs = mqtt_clean(body)
                    if errs:
                        return self.send(400, {"error": "Please fix the marked fields.", "fields": errs})
                    if path == "/api/mqtt/test":
                        if not v["host"]:
                            return self.send(400, {"error": "Please fix the marked fields.", "fields": {"host": "Enter the broker address to test"}})
                        ok, msg = mqtt_test(v)
                        return self.send(200 if ok else 502, {"ok": ok, "msg": msg})
                    if v["on"]:
                        err = need_mosquitto()
                        if err:
                            return self.send(502, {"error": err})
                    write_grader_env(v)
                    what = ("MQTT on: grades go to %s:%s, topic %s" % (v["host"], v["port"], v["topic"])) if v["on"] \
                        else "MQTT off: grades stay on the Pi"
                err = restart_grader()
                with lock:
                    cache.pop("grader", None)
                if err:
                    return self.send(502, {"error": "Saved, but: " + err})
                return self.send(200, {"ok": True, "msg": what + ". Grader restarted."})
            finally:
                mqtt_lock.release()

        if path == "/api/sched/config":
            try:
                c = clean_cfg(body)
            except (TypeError, ValueError):
                return self.send(400, {"error": "bad scheduler settings"})
            with sched_cfg_lock:
                save_sched_cfg(c)
            if c["auto"] and not sched.get("last_auto"):
                sched["last_auto"] = time.time() - 3600 + 90     # first automatic run in about 2 minutes
            return self.send(200, {"ok": True, "cfg": c})

        if path == "/api/watchdog":
            if "freeze" in body:
                set_freeze(bool(body["freeze"]))
            if "net" in body:
                set_netwatch(bool(body["net"]))
            return self.send(200, watchdog_status())
        if path == "/api/update":
            act = body.get("action")
            if act == "start":
                ok, msg = start_update()
                return self.send(200 if ok else 409, {"ok": ok, "msg" if ok else "error": msg})
            if act == "auto":
                os.makedirs(STATE, exist_ok=True)
                with open(UPD_AUTO, "w") as f:
                    json.dump({"on": bool(body.get("on"))}, f)
                return self.send(200, {"ok": True, "auto": auto_update_on()})
            if act == "check":
                if latest_lock.acquire(timeout=20):
                    try:
                        latest["checked"] = 0
                        check_latest()
                    finally:
                        latest_lock.release()
                return self.send(200, {"ok": True, "latest": latest["version"], "error": latest["error"]})
            return self.send(400, {"error": "unknown action"})

        if path == "/api/rotorshare/flip":
            try:
                c = save_share_flip(body)
            except ValueError as e:
                return self.send(400, {"error": str(e)})
            share_log("passes crossing the end stop (%s): %s" % ("north" if c["stop"] == "N" else "south",
                                                                  "flipped" if c["flip"] else "tracked as they are"))
            return self.send(200, {"ok": True, "msg": "Saved: it applies from the next pass."})

        if path == "/api/rotorshare":
            try:
                c, target = save_share(body)
            except ValueError as e:
                return self.send(400, {"error": str(e)})
            share_pill_cache["at"] = 0
            if c["mode"] == "off":
                share.pop("pending", None)
                return self.send(200, {"ok": True, "msg": "Rotator sharing is off. If this station should drive a rotator itself, "
                                       "set its Rotator settings above back to the controller (or untick Rotator in use), then Review changes and Apply."})
            what = ("This station shares its rotator on port 4533, and its own SatNOGS client uses it from there too. "
                    if c["mode"] == "host" else "This station uses the shared rotator. ")
            if not body.get("apply"):
                return self.send(200, {"ok": True, "fill": target,
                                       "msg": what + "Its Rotator settings above are filled in: Review changes and Apply."})
            try:
                msg = share_apply(share_changes(target))
            except ValueError as e:
                return self.send(400, {"error": str(e)})
            return self.send(200, {"ok": True, "msg": what + msg, "applying": apply_state()["running"]})

        if path == "/api/count":
            os.makedirs(STATE, exist_ok=True)
            with open(count_file(), "w") as f:
                json.dump({"count": bool(body.get("count"))}, f)
            return self.send(200, {"ok": True, "msg": "This station is counted from tomorrow's update check." if body.get("count")
                                   else "This station is no longer counted. Update checks still happen, from the repository copy."})

        if path == "/api/digi/config":
            try:
                c = save_digi_conf(body)
            except ValueError as e:
                return self.send(400, {"error": str(e)})
            return self.send(200, {"ok": True, "msg": ("Digipeater traffic is on: the grader keeps each pass's frames from now on, "
                                                     "and the last week's passes come from SatNOGS within the hour." if c["on"]
                                                     else "Digipeater traffic is off.")})

        if path == "/api/telemetry/refetch":
            if not digi_conf()["tlm"]:
                return self.send(409, {"error": "Switch telemetry on and save first."})
            tlm_refetch()
            return self.send(200, {"ok": True, "msg": "Fetching the last week from SatNOGS… this takes a few minutes."})

        if path == "/api/telemetry/config":
            c = digi_conf()
            c["tlm"] = bool(body.get("on"))
            write_digi_conf(c)
            if isinstance(body.get("hidden"), list):
                try:
                    save_tlm_hidden(body["hidden"])
                except (TypeError, ValueError):
                    return self.send(400, {"error": "bad satellite list"})
            if c["tlm"] and not tlm_have():
                tlm["inst"]["state"] = None
                tlm_install()
            return self.send(200, {"ok": True, "msg": ("Telemetry is on. The SatNOGS decoders are being installed (a minute or two); "
                                                     "then the last week's passes are decoded within about 10 minutes, and each "
                                                     "new pass after it ends." if c["tlm"] and not tlm_have() else
                                                     "Telemetry is on: new passes are decoded within about 10 minutes of ending."
                                                     if c["tlm"] else "Telemetry is off.")})

        if path == "/api/sstv":
            if not grader_installed():
                return self.send(409, {"error": "SSTV pictures need the station-side grader (it runs the decoder after each pass)."})
            c = save_sstv(body)
            return self.send(200, {"ok": True, "msg": ("SSTV decoding is on for %d satellites. It starts with the next pass "
                                                     "(the grader reads this within seconds; no restart needed)." % len(c["sats"]))
                                   if c["on"] else "SSTV decoding is off."})

        if path == "/api/wifi":
            code, reply = wifi_change(body)
            return self.send(code, reply)

        if path == "/api/meteor":
            if not grader_installed():
                return self.send(409, {"error": "Meteor pictures need the station-side grader (it records and decodes the passes)."})
            code, reply = save_meteor(body)
            return self.send(code, reply)

        if path == "/api/rotor":
            cmd = str(body.get("cmd", ""))
            if cmd == "parkafter":
                save_park(after=bool(body.get("on")))
                return self.send(200, {"ok": True, "park_after": park_after()})
            if cmd == "wait":
                save_park(wait=bool(body.get("on")))
                return self.send(200, {"ok": True, "wait": wait_on()})
            if cmd not in ("read", "goto", "stop", "park", "setpark"):
                return self.send(400, {"error": "bad command"})
            az = el = None
            if cmd == "park" and rotor_park():          # a saved park position: go there (works on any rotator)
                cmd, body = "goto", dict(body, **rotor_park())
            if cmd in ("goto", "setpark"):
                try:
                    az, el = float(body.get("az")), float(body.get("el"))
                except (TypeError, ValueError):
                    return self.send(400, {"error": "Azimuth and elevation must be numbers."})
                # up to 450° and 180°: rotators such as the Yaesu G-5500 turn past north and tip over the top;
                # a controller that can't go that far refuses or stops at its limit itself
                if not (0 <= az <= 450 and 0 <= el <= 180):
                    return self.send(400, {"error": "Azimuth 0-450 and elevation 0-180, please."})
            if cmd == "setpark":
                save_park(az=az, el=el)
                return self.send(200, {"ok": True, "park": rotor_park()})
            out = rotor_cmd(cmd, az, el)
            return self.send(409 if "error" in out else 200, out)

        if path == "/api/sched/delete":
            try:
                oid = int(body.get("id"))
                if not 0 < oid < 10 ** 10:
                    raise ValueError
            except (TypeError, ValueError):
                return self.send(400, {"error": "bad observation id"})
            try:
                ok, msg = delete_obs(oid)
            except Exception as e:
                ok, msg = False, "Couldn't reach SatNOGS: %s" % str(e)[:200]
            return self.send(200 if ok else 409, {"ok": ok, "msg": msg} if ok else {"error": msg})

        if path in ("/api/sched/find", "/api/sched/schedule"):
            if not HAVE_SGP4:
                return self.send(503, {"error": "The scheduler needs python3-sgp4: sudo apt install python3-sgp4, then re-run the installer."})
            if path == "/api/sched/find":
                try:
                    only = [int(n) for n in (body.get("only") or [])][:10]
                    kind = body.get("kind") or None
                    if kind is not None and kind not in TX_KINDS:
                        raise ValueError
                    light = bool(only) or kind in LIGHT_KINDS
                    # a few chosen satellites (or a short type list) can be looked up further ahead
                    hours = max(1, min(48 if light else 24, int(body.get("hours", 12))))
                    min_el = max(0, min(90, int(body.get("min_el", 20))))
                    other = int(body.get("station") or 0)
                except (TypeError, ValueError):
                    return self.send(400, {"error": "bad request"})
                # A search for a few picked satellites is light (a handful of orbits), so it may run
                # during a pass; a full search of every satellite still waits when the guard is on.
                why = None if light else sched_guard()
                if why:
                    return self.send(409, {"error": why + " (Searching for up to 10 picked satellites, or the SSTV or APRS / digipeater type, works during a pass.)"})
                target = None
                if other and str(other) != str(station_id()):
                    try:
                        target = other_station(other)
                    except Exception as e:
                        return self.send(409, {"error": str(e)[:300]})
                if not manual_find(hours, min_el, bool(body.get("prio_only")), target, only, kind, bool(body.get("skip_rare")),
                                   bool(body.get("gr_only"))):
                    return self.send(409, {"error": "Already working on something; try again in a moment."})
                return self.send(200, {"ok": True})
            items = []
            for it in (body.get("passes") or [])[:50]:
                try:
                    a, b = str(it["start"]), str(it["end"])
                    if not (re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", a) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", b)):
                        raise ValueError
                    tx = str(it["tx"])
                    if not re.fullmatch(r"[A-Za-z0-9]{6,40}", tx):
                        raise ValueError
                    items.append({"norad": int(it["norad"]), "tx": tx, "start": a, "end": b})
                except (KeyError, TypeError, ValueError):
                    return self.send(400, {"error": "bad pass in request"})
            if not items:
                return self.send(400, {"error": "Tick at least one pass."})
            target = None
            try:
                other = int(body.get("station") or 0)
            except (TypeError, ValueError):
                return self.send(400, {"error": "bad station"})
            if other and str(other) != str(station_id()):
                fs = sched.get("found_station") or {}
                if str(fs.get("id")) != str(other):
                    return self.send(409, {"error": "These passes were found for a different station: click Find passes again."})
                try:
                    target = other_station(other)
                except Exception as e:
                    return self.send(409, {"error": str(e)[:300]})
            if not target and sched.get("found_station"):
                return self.send(409, {"error": "These passes were found for another station: click Find passes again."})
            n, msg = schedule_obs(items, target)
            slog(("Other station: " if target else "Manual: ") + msg)
            return self.send(200 if n else 502, {"ok": bool(n), "msg": msg})

        self.send(404, {"error": "not found"})


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="format-detection" content="telephone=no"><meta name="theme-color" content="#f6f4f1" media="(prefers-color-scheme: light)"><meta name="theme-color" content="#120d0b" media="(prefers-color-scheme: dark)">
<title>SatNOGS station</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200" %3E%3Cg transform="translate%28100 100%29 scale%281.1%29 translate%28-90 -111.75%29"%3E%3Cg stroke="%23ffb35c" stroke-width="6"%3E%3Cline x1="65" y1="78.5" x2="4.5" y2="43.5"/%3E%3Cline x1="115" y1="78.5" x2="175.5" y2="43.5"/%3E%3C/g%3E%3Cg transform="matrix%2850%2C29%2C0%2C58%2C40%2C93%29"%3E%3Crect width="1" height="1" fill="%23ff4a1c"/%3E%3Cg fill="%23000" fill-opacity=".55"%3E%3Crect x=".07" y=".06" width=".4" height=".26"/%3E%3Crect x=".53" y=".06" width=".4" height=".26"/%3E%3Crect x=".07" y=".37" width=".4" height=".26"/%3E%3Crect x=".53" y=".37" width=".4" height=".26"/%3E%3Crect x=".07" y=".68" width=".4" height=".26"/%3E%3Crect x=".53" y=".68" width=".4" height=".26"/%3E%3C/g%3E%3C/g%3E%3Cg transform="matrix%2850%2C-29%2C0%2C58%2C90%2C122%29"%3E%3Crect width="1" height="1" fill="%23c7330f"/%3E%3Cg fill="%23000" fill-opacity=".55"%3E%3Crect x=".07" y=".06" width=".4" height=".26"/%3E%3Crect x=".53" y=".06" width=".4" height=".26"/%3E%3Crect x=".07" y=".37" width=".4" height=".26"/%3E%3Crect x=".53" y=".37" width=".4" height=".26"/%3E%3Crect x=".07" y=".68" width=".4" height=".26"/%3E%3Crect x=".53" y=".68" width=".4" height=".26"/%3E%3C/g%3E%3C/g%3E%3Cg transform="matrix%2850%2C-29%2C50%2C29%2C40%2C93%29"%3E%3Crect width="1" height="1" fill="%23ff7a45"/%3E%3Cg fill="%23000" fill-opacity=".55"%3E%3Crect x=".12" y=".12" width=".35" height=".35"/%3E%3Crect x=".53" y=".12" width=".35" height=".35"/%3E%3Crect x=".12" y=".53" width=".35" height=".35"/%3E%3Crect x=".53" y=".53" width=".35" height=".35"/%3E%3C/g%3E%3Cg fill="%23d9d2cc"%3E%3Crect width=".1" height=".1"/%3E%3Crect x=".9" width=".1" height=".1"/%3E%3Crect y=".9" width=".1" height=".1"/%3E%3Crect x=".9" y=".9" width=".1" height=".1"/%3E%3C/g%3E%3C/g%3E%3Cg stroke="%23ffb35c" stroke-width="6"%3E%3Cline x1="115" y1="107.5" x2="175.5" y2="142.5"/%3E%3Cline x1="65" y1="107.5" x2="4.5" y2="142.5"/%3E%3C/g%3E%3C/g%3E%3C/svg%3E">
<script id="themeinit">try{var t=localStorage.getItem("dash_theme");if(t==="dark"||t==="light")document.documentElement.dataset.theme=t}catch(e){}</script>
<style>.kitlogo{width:1.45em;height:1.45em;vertical-align:-.38em;margin-right:.3em}
:root{color-scheme:light dark;--bg:#f6f4f1;--card:#fff;--ink:#111;--mute:#6b645f;--line:#e3ded9;--acc:#ff4a1c;
--ok:#11713a;--warn:#9a5300;--bad:#b3001b;-webkit-text-size-adjust:100%;text-size-adjust:100%}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#120d0b;--card:#1b1411;--ink:#f3eee9;--mute:#b3aaa3;--line:#2e2622;
--ok:#5fd38d;--warn:#ffb35c;--bad:#ff7b8a}}
:root[data-theme=dark]{color-scheme:dark;--bg:#120d0b;--card:#1b1411;--ink:#f3eee9;--mute:#b3aaa3;--line:#2e2622;
--ok:#5fd38d;--warn:#ffb35c;--bad:#ff7b8a}:root[data-theme=light]{color-scheme:light}
#theme{padding:4px 10px;font-size:13px}
*{box-sizing:border-box}[hidden]{display:none!important}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,sans-serif}
header{display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 16px;padding:18px 22px 6px}
h1{font-size:24px;margin:0}h2{font-size:15px;margin:0 0 10px;text-transform:uppercase;letter-spacing:.06em;color:var(--mute)}
.sub{color:var(--mute)}main{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(340px,100%),1fr));gap:16px;padding:12px 22px 28px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px 18px;min-width:0}
.wide{grid-column:1/-1}.kv{display:grid;grid-template-columns:auto 1fr;gap:4px 14px}.kv dt{color:var(--mute)}.kv dd{margin:0}
.ok{color:var(--ok)}.warn{color:var(--warn)}.bad{color:var(--bad)}.pill{display:inline-block;padding:1px 9px;border-radius:999px;font-size:13px;font-weight:600;border:1px solid currentColor}
table{width:100%;border-collapse:collapse;font-size:14px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--mute);font-weight:600}tr.now td{background:color-mix(in srgb,var(--warn) 14%,transparent)}.hi{color:var(--ok);font-weight:600}
.strip{position:relative;height:14px;border-radius:6px;background:color-mix(in srgb,var(--mute) 14%,transparent);margin:8px 0 3px}.lgline{display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px}.lgline .pill{margin:0}
.tick{position:absolute;top:3px;bottom:3px;width:3px;border-radius:2px}.tick.p{background:var(--ok)}.tick.b{background:var(--warn);top:14px}
.legend{font-size:13px;color:var(--mute)}.bar{display:grid;grid-template-columns:minmax(120px,190px) 1fr 110px;gap:10px;align-items:center;margin:5px 0;font-size:14px}
.bar div{height:12px;border-radius:6px;background:color-mix(in srgb,var(--mute) 14%,transparent)}.bar i{display:block;height:12px;border-radius:6px;background:var(--ok)}.bar span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.scroll{max-height:420px;overflow:auto}a{color:inherit}button{font:inherit;padding:6px 16px;border-radius:999px;border:1px solid var(--line);background:var(--card);color:var(--ink);cursor:pointer}
.empty{color:var(--mute)}
.col{display:flex;flex-direction:column;gap:16px;min-width:0}.usecard{flex:1}.satpick{display:flex;flex-wrap:wrap;gap:6px;align-items:center;border:1px solid var(--line);border-radius:10px;padding:4px 6px;background:var(--bg)}#sched .satpick input{border:0;flex:1;min-width:180px;width:auto;background:none;padding:4px;box-shadow:none;outline:none}.tag{display:inline-flex;gap:6px;align-items:center;background:var(--ink);color:var(--bg);border-radius:999px;padding:2px 4px 2px 10px;font-size:13px;font-weight:600}.tag button{border:0;background:none;color:inherit;padding:0 6px;cursor:pointer;font-size:14px}.sres{border:1px solid var(--line);border-radius:10px;margin-top:4px;max-height:260px;overflow:auto;background:var(--card)}.sres div{padding:6px 10px;border-bottom:1px solid var(--line);cursor:pointer;font-size:14px}.sres div:last-child{border:0}.sres div:hover,.sres div.hl{background:color-mix(in srgb,var(--acc) 12%,transparent)}.sres div.no{cursor:default;opacity:.75}details.fold>summary{display:flex;align-items:center;gap:10px;cursor:pointer;list-style:none}details.fold>summary::-webkit-details-marker{display:none}details.fold>summary h2{margin:0}details.fold .chev{margin-left:auto;color:var(--mute);transition:transform .15s}details.fold[open] .chev{transform:rotate(180deg)}#pics.strip2{display:flex;gap:10px;overflow-x:auto;padding-bottom:6px}.pic{flex:0 0 auto;text-align:center;font-size:12px;color:var(--mute);max-width:200px}.pic img{display:block;height:150px;max-width:200px;object-fit:contain;border-radius:8px;background:#000;cursor:zoom-in}.pic b{color:var(--ink);font-weight:600}.hrow{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;margin-bottom:8px}.hrow h2{margin:0}.seg{display:inline-flex;margin-left:auto;border:1px solid var(--line);border-radius:999px;overflow:hidden}.seg button{border:0;border-radius:0;padding:2px 11px;font-size:13px;background:none;color:var(--ink)}.seg button.on{background:var(--ink);color:var(--bg)}.shb{display:inline-block;height:7px;border-radius:4px;background:var(--acc);vertical-align:middle;margin-right:6px;min-width:2px}tr.me td{background:color-mix(in srgb,var(--acc) 12%,transparent)}tr.other td{background:color-mix(in srgb,var(--acc) 6%,transparent)}.you{color:var(--acc)}.wfcard{flex:1;display:flex;flex-direction:column}
#wf{flex:1;display:flex;flex-direction:column;min-height:0}#wfbox{position:relative;flex:1;min-height:240px;border-radius:8px;overflow:hidden;background:#000;cursor:zoom-in}
#wfbox canvas{position:absolute;inset:0;width:100%;height:100%}.wfcap{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:13px;margin-top:6px}#wfbox:focus-visible{outline:2px solid var(--acc)}
.gr{display:inline-block;margin-left:6px;padding:0 6px;border-radius:6px;font-size:11px;font-weight:700;background:#6f42c1;color:#fff;vertical-align:1px}
.net{display:inline-block;padding:2px 10px;border-radius:6px;font-size:13px;font-weight:700;color:#fff}
.net.update{background:#fd7e14;cursor:pointer}.net.ver{background:transparent;color:var(--mute);border:1px solid var(--line);font-weight:600}.net.online{background:#28a745}.net.testing{background:#fd7e14}.net.offline{background:#dc3545}.net.na{background:#343a40;border:1px solid #6c757d}
nav{margin-left:auto;display:flex;gap:6px}.tab.on{background:var(--ink);color:var(--bg);border-color:var(--ink)}
#settings{padding:12px 22px 28px;display:grid;gap:16px}#s_main:not([hidden]),#editor:not([hidden]){display:grid;gap:16px;min-width:0}.narrow{max-width:440px}
label{display:block;margin:10px 0 4px;font-weight:600;font-size:14px}label small{font-weight:400;color:var(--mute);display:block}
input:not([type=checkbox]),select{width:100%;font:inherit;padding:8px 10px;border-radius:10px;border:1px solid var(--line);background:var(--bg);color:var(--ink)}
input.err{border-color:var(--bad)}.ferr{color:var(--bad);font-size:13px}.chk{display:flex;gap:8px;align-items:center;font-weight:600}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(340px,100%),1fr));gap:16px}.bar2{display:flex;flex-wrap:wrap;gap:10px;align-items:center}
.sticky{position:sticky;bottom:0;background:var(--bg);padding:10px 0}button.primary{background:var(--acc);color:#fff;border-color:var(--acc);font-weight:600}
#alog{max-height:360px;overflow:auto;font-size:12px;background:var(--bg);padding:10px;border-radius:10px;white-space:pre-wrap}.small{font-size:13px}
.chg{font-weight:600}
#sched{padding:12px 22px 28px;display:grid;gap:16px}.row3{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(140px,100%),1fr));gap:0 14px}
button.mini{padding:3px 10px;font-size:13px;white-space:nowrap}tr.clash td{background:color-mix(in srgb,var(--bad) 22%,transparent)}tr.near td{background:color-mix(in srgb,var(--bad) 11%,transparent)}td.t{white-space:nowrap}tr.day td{font-weight:700;color:var(--mute);font-size:13px;text-transform:uppercase;letter-spacing:.05em;padding-top:12px;background:none}.clashnote{color:var(--bad);font-size:12px;font-weight:600}tr.dim td{opacity:.45}tr.dim td:last-child{opacity:1}.clashby{display:inline-flex;gap:6px;align-items:center;margin:0 6px 4px 0;flex-wrap:wrap}button.danger{border-color:var(--bad);color:var(--bad)}button.danger:hover{background:var(--bad);color:#fff}#sched select{min-width:160px}#sched select.txs{width:auto;min-width:0;max-width:100%}#sched .stale{margin:0 0 12px}
.stale{margin:6px 22px 0;padding:10px 14px;border-radius:10px;border-left:4px solid var(--warn);background:color-mix(in srgb,var(--warn) 12%,transparent);font-size:14px}
.rtpos{display:flex;gap:18px;align-items:center;margin:4px 0 10px}.rtpos>div{display:flex;flex-direction:column}.rtpos b{font-size:26px;font-variant-numeric:tabular-nums}.rtquick{margin:6px 0 2px}#sv_log ul{margin:8px 0 0;padding-left:18px}#sv_card .satpick input{min-width:0}

/* touch screens: 16px text in fields stops iPhone/iPad Safari zooming in when you tap one */
@media (pointer:coarse){input,select,textarea{font-size:16px}}
/* phones */
@media (max-width:640px){
header{padding:12px 14px 4px;gap:4px 10px}h1{font-size:19px;line-height:1.25;flex-basis:100%}
nav{margin-left:0;flex-basis:100%;order:9;gap:4px}nav .tab{flex:1;padding:7px 2px;font-size:14px;min-width:0}
main{padding:10px 12px 22px;gap:12px}.card{padding:13px 14px;border-radius:12px}
.grid2{gap:12px}.col{gap:12px}#stale,#updnote,#satnote{margin-left:12px;margin-right:12px}
.scroll{max-height:none;overflow-x:auto;-webkit-overflow-scrolling:touch}
table{font-size:13px}th,td{padding:5px 6px}
#passes td:first-child,#history td:first-child{white-space:nowrap}
.hrow{flex-wrap:wrap}details.fold>summary{flex-wrap:wrap;gap:4px 10px}details.fold>summary .sub{order:3;flex-basis:100%}
.kv{gap:3px 10px}
/* Find passes: each pass as a small card instead of eight squeezed columns */
#f_box table thead{display:none}
#f_box tr:not(.day){display:grid;grid-template-columns:30px 1fr auto;column-gap:8px;row-gap:3px;padding:8px 0;border-bottom:1px solid var(--line)}
#f_box tr:not(.day) td{border:0;padding:0}
#f_box tr:not(.day) td:nth-child(1){grid-row:1/span 3}
#f_box tr:not(.day) td:nth-child(2){grid-column:2}
#f_box tr:not(.day) td:nth-child(3){grid-column:2;grid-row:2}
#f_box tr:not(.day) td:nth-child(4){grid-column:3;grid-row:1;text-align:right}
#f_box tr:not(.day) td:nth-child(5){grid-column:3;grid-row:2;text-align:right}
#f_box tr:not(.day) td:nth-child(6){grid-column:2/span 2;grid-row:3}
#f_box tr:not(.day) td:nth-child(7){display:none}
#f_box tr:not(.day) td:nth-child(8){grid-column:2/span 2;grid-row:4}
#f_box tr:not(.day) td:nth-child(6) select{width:100%;max-width:100%}
#f_box tr.day td{padding-top:12px}
#f_box tr td[colspan]{grid-column:1/-1}
/* Upcoming passes: two short lines per pass */
#passes table thead{display:none}
#passes tr{display:grid;grid-template-columns:1fr auto auto;column-gap:10px;padding:6px 6px;border-bottom:1px solid var(--line)}
#passes tr td{border:0;padding:0;background:none!important}
#passes tr.other,#passes tr.me{background:color-mix(in srgb,var(--acc) 7%,transparent)}
#passes td:nth-child(1){grid-column:1/span 2}#passes td:nth-child(2){grid-column:3;text-align:right;color:var(--mute)}
#passes td:nth-child(3){grid-row:2;grid-column:1;font-weight:600}#passes td:nth-child(4){grid-row:2;grid-column:2;text-align:right}
#passes td:nth-child(5){display:none}#passes td:nth-child(6){grid-row:2;grid-column:3;text-align:right}
#passes tr.now{background:color-mix(in srgb,var(--warn) 14%,transparent)}
}
#askdlg{border:1px solid var(--line);border-radius:14px;background:var(--card);color:var(--ink);padding:18px 20px;max-width:min(460px,92vw);box-shadow:0 10px 40px rgba(0,0,0,.35)}#askdlg::backdrop{background:rgba(0,0,0,.45)}#askmsg{margin:0 0 14px;white-space:pre-line}
.txall{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;margin:0 0 8px;font-weight:600}.txall select{width:auto;min-width:0;max-width:100%}
#digimap{height:340px;border-radius:10px;margin:4px 0 10px;border:1px solid var(--line);z-index:0}#digilist td.call{white-space:nowrap;font-weight:600}#digilist td.path{color:var(--mute);font-size:12px;max-width:180px;word-break:break-all}#digilist tr.own td{opacity:.6}#digilist tr.sel td{background:color-mix(in srgb,var(--acc) 14%,transparent)}.kind{display:inline-block;font-size:11px;font-weight:700;border-radius:6px;padding:0 5px;margin-right:4px;border:1px solid currentColor;color:var(--mute)}.kind.msg{color:var(--acc)}.kind.pos{color:var(--ok)}.leaflet-container{font:inherit}
@media (max-width:640px){#digimap{height:260px}#digilist thead{display:none}
#digilist tr{display:grid;grid-template-columns:auto 1fr auto;column-gap:10px;row-gap:2px;padding:7px 4px;border-bottom:1px solid var(--line)}
#digilist tr td{border:0;padding:0}#digilist td:nth-child(1){grid-column:1/span 2;color:var(--mute)}#digilist td:nth-child(2){grid-column:3;text-align:right;color:var(--mute)}
#digilist td:nth-child(3){grid-row:2;grid-column:1}#digilist td:nth-child(4){display:none}#digilist td:nth-child(5){grid-row:2;grid-column:2/span 2}}
.logcard{flex:1;display:flex;flex-direction:column;min-height:0}.logcard #s_log{flex:1;overflow:auto;max-height:340px}
.kind.k-sstv{color:#b05cff}.kind.k-digi{color:var(--acc)}.kind.k-voice{color:var(--ok)}.kind.k-cw{color:var(--warn)}
.rtparkrow input{width:72px}.rtparkrow{margin-top:6px}
header{position:sticky;top:0;z-index:30;background:var(--bg);transition:padding .15s}
body.scrolled header{padding-top:8px;padding-bottom:8px;border-bottom:1px solid var(--line);box-shadow:0 4px 14px rgba(0,0,0,.18)}
body.scrolled h1{font-size:18px}body.scrolled #upd{display:none}
@media (max-width:640px){body.scrolled header>:not(nav){display:none}body.scrolled header{padding:6px 12px}}
.tlpick{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:2px 12px}
.cltlm{margin-top:14px}.cltlm h3{margin:0 0 8px}
body.classroom header nav,body.classroom header #upd,body.classroom header #refresh,body.classroom header .seg,body.classroom #lv_full,body.classroom #lv_help,body.classroom .tabs{display:none!important}
body.classroom #dash>*:not(#f_live):not(#cl_idle){display:none!important}
body.classroom #f_live>summary .chev{display:none}
body.classroom .live{grid-template-columns:minmax(0,1fr) minmax(0,.8fr) minmax(300px,.9fr);gap:3vw}
body.classroom .live canvas{max-height:62vh;width:100%;object-fit:contain}
body.classroom .lvbig{font-size:clamp(28px,3.4vw,56px)}body.classroom .livestats .kv{font-size:clamp(15px,1.5vw,24px)}
body.classroom .cltlm .tiles{grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}
@media (max-width:900px){body.classroom .cltlm .tiles{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (min-width:1500px){body.classroom .cltlm .tiles{grid-template-columns:repeat(8,minmax(0,1fr))}}
body.classroom main{padding-bottom:48px}
body.classroom #updnote,body.classroom #satnote{display:none!important}
body.classroom .cltlm .tile{padding:10px 14px;min-width:0;overflow:hidden}
body.classroom .cltlm .tile>.sub{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:clamp(12px,.95vw,16px)}
body.classroom .cltlm .tile .tv{font-size:clamp(18px,1.7vw,30px);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
body.classroom .cltlm .tile .tv.txt{font-size:clamp(15px,1.25vw,22px)}
body.classroom .livestats{display:block!important}body.classroom #lv_orbit{border-left:0!important;padding-left:0!important;margin-left:0!important;margin-top:14px!important;padding-top:12px!important;border-top:1px solid var(--line)!important}
body.classroom .livestats dd{white-space:nowrap}body.classroom .live canvas{max-height:50vh}
.clbar{position:fixed;right:14px;bottom:12px;display:flex;gap:12px;align-items:center;font-size:13px;opacity:.55}.clbar:hover{opacity:1}
.clidle{font-size:22px;color:var(--mute);padding:20vh 0;text-align:center}
@media (max-width:900px){body.classroom .live{grid-template-columns:1fr 1fr}}
.tlmsat{border-top:1px solid var(--line);padding:12px 0}.tlmsat:first-child{border-top:0}
.tlmhead{margin-bottom:8px}.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px}
.tile{background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:8px 10px}.tile .tv{font-size:20px;font-weight:600;margin-top:2px}
.tile .tv.txt{font-size:13px;font-weight:500}.sparkbox{display:flex;align-items:center;gap:10px;margin:8px 0}.spark{display:block}
.tlmsat table.kv{margin-top:6px;border-collapse:collapse}.tlmsat table.kv td{padding:2px 12px 2px 0;font-size:12px}
.txh{margin-top:3px;display:flex;gap:6px;align-items:center;flex-wrap:wrap;min-height:6px}
.txbar{display:inline-flex;width:70px;height:6px;border-radius:3px;overflow:hidden;background:var(--line)}.txbar i{display:block;height:100%}
.txbar .g{background:var(--ok)}.txbar .u{background:var(--warn)}.txbar .b{background:var(--bad)}
.live{display:grid;grid-template-columns:minmax(0,440px) minmax(0,360px) minmax(260px,1fr);gap:24px;align-items:center;margin-top:10px}
.live canvas{width:100%;height:auto;aspect-ratio:1}
.livestats{min-width:0}
@media (min-width:1500px){.livestats{display:grid;grid-template-columns:auto auto;column-gap:36px;justify-content:start;align-items:start}
.livestats .lvbig,#lv_note{grid-column:1/-1}.lvbig{font-size:28px}#lv_orbit{margin-top:0;padding-top:0;border-top:0;padding-left:36px;border-left:1px solid var(--line)}}
@media (max-width:900px){.live{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}.livestats{grid-column:1/-1}}
@media (max-width:480px){.live{grid-template-columns:minmax(0,1fr)}.live canvas{max-width:360px;margin:0 auto}}.lvbig{font-size:22px;font-weight:600;font-variant-numeric:tabular-nums;margin-bottom:6px}
#lv_now dd,#lv_orbit dd{font-variant-numeric:tabular-nums}#lv_orbit{margin-top:10px;padding-top:10px;border-top:1px solid var(--line)}
#sh_log{margin:6px 0 0;padding-left:18px}#sh_status{margin-bottom:8px}#sh_status .mini{margin-left:6px}input.changed,select.changed{outline:2px solid var(--acc)}
.sharepill{cursor:pointer}
#updrun{position:relative;padding-right:40px}#updx{position:absolute;top:6px;right:8px;border:0;background:none;color:var(--mute);font-size:20px;line-height:1;padding:2px 6px;cursor:pointer}#updx:hover{color:var(--ink)}
#updrun pre{max-height:240px;overflow:auto;white-space:pre-wrap;margin:6px 0 0}#updnote details{margin-top:6px}
.subtabs{margin:0 0 2px;align-self:start;justify-self:start}.subtabs button{padding:6px 16px;font-size:14px}
.setpane:not([hidden]){display:grid;gap:16px;min-width:0}details.more{margin:-4px 0 8px}details.more>summary{cursor:pointer;color:var(--acc);list-style:none;display:inline}details.more>summary::-webkit-details-marker{display:none}details.more[open]>summary{display:block;margin-bottom:4px}
.rotgroup{display:contents}

.live canvas.lvelev{aspect-ratio:auto;width:100%;height:86px;display:block;margin-top:14px;max-width:560px}
@media (min-width:1500px){.livestats .lvelev{grid-column:1/-1}}
body.classroom .live canvas.lvelev{height:130px;max-height:none;max-width:none}

.wflist{display:grid;gap:4px;margin:8px 0}.wflist button{display:flex;justify-content:space-between;gap:10px;text-align:left;width:100%;border-radius:10px;padding:8px 12px}
.wflist button.on{border-color:var(--ok)}.wflist .sig{font-variant-numeric:tabular-nums;white-space:nowrap}
</style></head><body>
<header><h1><svg class="kitlogo" aria-hidden="true" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200" ><g transform="translate(100 100) scale(1.1) translate(-90 -111.75)"><g stroke="#ffb35c" stroke-width="6"><line x1="65" y1="78.5" x2="4.5" y2="43.5"/><line x1="115" y1="78.5" x2="175.5" y2="43.5"/></g><g transform="matrix(50,29,0,58,40,93)"><rect width="1" height="1" fill="#ff4a1c"/><g fill="#000" fill-opacity=".55"><rect x=".07" y=".06" width=".4" height=".26"/><rect x=".53" y=".06" width=".4" height=".26"/><rect x=".07" y=".37" width=".4" height=".26"/><rect x=".53" y=".37" width=".4" height=".26"/><rect x=".07" y=".68" width=".4" height=".26"/><rect x=".53" y=".68" width=".4" height=".26"/></g></g><g transform="matrix(50,-29,0,58,90,122)"><rect width="1" height="1" fill="#c7330f"/><g fill="#000" fill-opacity=".55"><rect x=".07" y=".06" width=".4" height=".26"/><rect x=".53" y=".06" width=".4" height=".26"/><rect x=".07" y=".37" width=".4" height=".26"/><rect x=".53" y=".37" width=".4" height=".26"/><rect x=".07" y=".68" width=".4" height=".26"/><rect x=".53" y=".68" width=".4" height=".26"/></g></g><g transform="matrix(50,-29,50,29,40,93)"><rect width="1" height="1" fill="#ff7a45"/><g fill="#000" fill-opacity=".55"><rect x=".12" y=".12" width=".35" height=".35"/><rect x=".53" y=".12" width=".35" height=".35"/><rect x=".12" y=".53" width=".35" height=".35"/><rect x=".53" y=".53" width=".35" height=".35"/></g><g fill="#d9d2cc"><rect width=".1" height=".1"/><rect x=".9" width=".1" height=".1"/><rect y=".9" width=".1" height=".1"/><rect x=".9" y=".9" width=".1" height=".1"/></g></g><g stroke="#ffb35c" stroke-width="6"><line x1="115" y1="107.5" x2="175.5" y2="142.5"/><line x1="65" y1="107.5" x2="4.5" y2="142.5"/></g></g></svg><span id="title">SatNOGS station</span></h1><span class="sub" id="net"></span><span id="verpill"></span><span class="sub" id="upd"></span>
<button id="refresh" type="button">Refresh</button><button id="theme" type="button" title="Colours: follow this device, always dark, or always light"></button>
<nav><button type="button" id="tab_dash" class="tab on">Dashboard</button><button type="button" id="tab_res" class="tab">Results</button><button type="button" id="tab_sched" class="tab">Scheduler</button><button type="button" id="tab_set" class="tab">Settings</button></nav></header>
<div id="stale" class="stale" hidden></div>
<div id="updnote" class="stale" hidden></div>
<div id="updrun" class="stale" hidden><button type="button" class="x" id="updx" title="Close" aria-label="Close">&times;</button><div id="updmsg"></div><details id="updlogbox"><summary class="small sub">Installer output</summary><pre id="updlog" class="small"></pre></details></div>
<div id="satnote" class="stale" hidden></div>
<main id="dash">
<details class="card wide fold" id="f_live" data-open="1" hidden><summary><h2 id="lv_title">Live pass</h2><span class="sub small" id="lv_sub"></span><span class="chev">&#9662;</span></summary>
<div class="live">
  <canvas id="lv_globe" width="300" height="300" role="img" aria-label="Globe with the satellite's orbit and footprint"></canvas>
  <canvas id="lv_sky" width="240" height="240" role="img" aria-label="Sky plot of the pass"></canvas>
  <div class="livestats">
    <div class="lvbig" id="lv_big"></div>
    <dl class="kv" id="lv_now"></dl>
    <dl class="kv" id="lv_orbit"></dl>
    <canvas id="lv_elev" class="lvelev" role="img" aria-label="The satellite's elevation during the pass"></canvas>
    <p class="sub small" id="lv_note"></p>
  </div>
</div>
<div id="cl_tlm" class="cltlm" hidden></div>
<p class="small" id="lv_full"><a href="/view" target="_blank" rel="noopener" title="Globe, sky plot and the satellite's own telemetry, large, for a projector or TV">Full-screen view &#8599;</a></p>
<details class="more small sub" id="lv_help"><summary>What am I looking at?</summary>
<p><b>The globe</b> is the Earth seen from above this station (the green house). The orange line is the satellite's path, and the little cubesat is where it is right now. The shaded circle around it is its <b>footprint</b>: everyone inside it can see the satellite above their horizon, so this station can hear it whenever the house is inside the circle. The fainter dotted ring inside it is where the satellite is high enough for this station to use (above its minimum elevation, set in SatNOGS); the outer circle is where it's above the horizon at all. During a pass the globe zooms in on the house and the satellite; click it to switch between the close-up and the whole globe.</p>
<p><b>The sky plot</b> is the sky above the station, as if you lay on your back with your head to the north: the outer ring is the horizon, the centre is straight overhead. The line is the satellite's path across the sky from where it rises (AOS) to where it sets (LOS); the antenna follows it.</p>
<p><b>Doppler</b>: as the satellite races towards us at several kilometres a second its signal arrives slightly higher in frequency, and lower as it moves away, like a passing siren. The station corrects for it while recording.</p>
<p><b>The orbit</b>: height above the Earth at its lowest and highest points, the tilt of its path to the equator (inclination), and the time for one trip round the Earth (period).</p>
</details></details>
<div class="wide grid2"><div class="col"><section class="card"><h2>Station health</h2><dl class="kv" id="health"></dl></section>
<section class="card usecard"><div class="hrow"><h2>Who uses this station</h2><div class="seg" id="useseg"><button type="button" data-p="week">Week</button><button type="button" data-p="month">Month</button><button type="button" data-p="year">Year</button></div></div><div id="usage" class="empty">Loading…</div></section></div>
<div class="col"><section class="card"><h2>Latest grade</h2><div id="latest" class="empty">Loading…</div></section>
<section class="card wfcard"><h2>Last pass waterfall</h2><div id="wf" class="empty">Loading…</div></section></div></div>
<details class="card wide fold" id="f_passes" data-open="1"><summary><h2>Upcoming passes</h2><span class="sub small" id="passcount"></span><span class="chev">&#9662;</span></summary><div class="scroll" id="passes" style="margin-top:10px"></div></details>
</main>
<main id="res" hidden>
<details class="card wide fold" id="f_history" data-open="1"><summary><h2>Grade history</h2><span class="sub small" id="tograde"></span><span class="chev">&#9662;</span></summary><div class="scroll" id="history" style="margin-top:10px"></div></details>
<details class="card wide fold" id="f_pics" data-open="1"><summary><h2>Pictures</h2><span class="sub small" id="picnote"></span><span class="chev">&#9662;</span></summary><div id="pics" class="empty" style="margin-top:10px">Loading…</div></details>
<details class="card wide fold" id="f_tlm" data-open="1" hidden><summary><h2>Telemetry from space</h2><span class="sub small" id="tlmnote"></span><span class="chev">&#9662;</span></summary>
  <p class="sub small" style="margin-top:8px">Numbers the satellites sent about themselves (battery, temperatures, solar panels, their own messages), decoded from this station's own recordings with SatNOGS's decoder for each satellite. Values are turned into real units (volts, amps, °C…) with the conversions on SatNOGS's telemetry dashboard for each satellite, written by the satellite teams and the SatNOGS community; where a satellite has none, its decoder's own units are used, and anything left without a known unit says "raw value".</p>
  <div id="tlm" class="empty">Loading…</div></details>
<details class="card wide fold" id="f_digi" data-open="1" hidden><summary><h2>Digipeater traffic</h2><span class="sub small" id="diginote"></span><span class="chev">&#9662;</span></summary>
<div style="margin-top:10px"><div class="hrow"><div class="seg" id="digiseg"><button type="button" data-d="1">24 h</button><button type="button" data-d="7">7 days</button><button type="button" data-d="30">30 days</button></div>
<label class="chk small" style="margin:0"><input type="checkbox" id="digibeac"> Show satellite beacons</label></div>
<div id="digimap" hidden></div><p class="sub small" id="digimapnote" hidden></p>
<div class="scroll" id="digilist"></div></div></details>
<details class="card wide fold" id="f_sstvlog" data-open="1"><summary><h2>SSTV checks</h2><span class="sub small" id="svlognote"></span><span class="chev">&#9662;</span></summary><div id="sv_log" class="sub small" style="margin-top:10px">Loading…</div></details>
<details class="card wide fold" id="f_bysat" data-open="1"><summary><h2>Signal % by satellite</h2><span class="sub small" id="bysatnote"></span><span class="chev">&#9662;</span></summary><div id="bysat" style="margin-top:10px"></div></details>
</main>
<section id="sched" hidden>
  <div id="s_login" class="card narrow" hidden>
    <h2>Scheduler</h2>
    <p>Scheduling changes what the station does, so it needs the same login as Settings.</p>
    <button type="button" class="primary" id="s_gologin">Log in</button>
  </div>
  <div id="s_main" hidden>
    <div id="s_warn" class="stale" hidden></div>
    <div class="grid2">
      <div class="col">
      <div class="card">
        <h2>Automatic hourly scheduling</h2>
        <label class="chk"><input type="checkbox" id="s_auto"> Every hour, fill free time with satellites from my priority list</label>
        <div class="row3">
          <label>Look ahead<select id="s_hours"><option value="1">1 hour</option><option value="2">2 hours</option><option value="3">3 hours</option><option value="6">6 hours</option></select></label>
          <label>Lowest max elevation<input id="s_minel" inputmode="numeric" value="20"></label>
        </div>
        <label class="chk"><input type="checkbox" id="s_rare" checked> Skip transmitters that rarely have a signal, or that SatNOGS refused on this station</label>
        <p class="sub small">Short look-aheads leave the later hours free for other SatNOGS users. Passes already scheduled are never overlapped. It never runs during an observation.</p>
        <button type="button" class="primary" id="s_saveauto">Save</button> <span id="s_automsg" class="sub"></span>
        <p class="sub small" id="s_autostate"></p>
      </div>
      <div class="card logcard"><h2>Scheduler log</h2><div id="s_log" class="sub small"></div></div>
      </div>
      <div class="card">
        <h2>Find passes to schedule</h2>
        <div class="row3">
          <label>Next<select id="f_hours"><option value="6">6 hours</option><option value="12" selected>12 hours</option><option value="24">24 hours</option><option value="48" data-only>2 days</option></select></label>
          <label>Lowest max elevation<input id="f_minel" inputmode="numeric" value="20"></label>
        </div>
        <label>Station
          <span class="bar2" style="margin:0;gap:6px;flex-wrap:nowrap">
            <select id="f_st"><option value="">This station</option></select>
            <button type="button" class="mini" id="f_fav" title="Star this station as a favourite" hidden>&#9734;</button>
          </span>
        </label>
        <p class="sub small" id="f_stinfo"></p>
        <label>Satellites <small class="sub">(optional: leave empty for all)</small>
          <div class="satpick"><span id="f_tags"></span><input id="f_sat" placeholder="Type a name, call sign or NORAD number" autocomplete="off"></div>
          <div id="f_sres" class="sres" hidden></div>
        </label>
        <label>Type <small class="sub">(what the transmitter is for)</small><select id="f_kind"><option value="">All transmitters</option><option value="sstv">SSTV pictures</option><option value="digi">APRS / digipeaters</option><option value="voice">Voice repeaters (FM, linear)</option><option value="data">Telemetry / data</option><option value="cw">CW beacons</option></select></label>
        <label class="chk"><input type="checkbox" id="f_prio"> Only satellites in my priority list</label>
        <label class="chk"><input type="checkbox" id="f_gr"> Only satellites gr-satellites decodes <small class="sub" id="f_grhint">(marked GR; their passes use the GR transmitter)</small></label>
        <label class="chk"><input type="checkbox" id="f_rare" checked> Hide transmitters that rarely have a signal <small class="sub">(heard on under 10% of graded passes, by this station's own record when it has one, else across SatNOGS; or refused on that station before. Satellites you pick by name are always shown.)</small></label>
        <label class="chk"><input type="checkbox" id="f_guard"> Wait while this station is recording <small id="f_guardhint"></small></label>
        <p class="sub small" id="f_hint">Lists satellites with an active transmitter your antenna can hear, using the latest orbit data from SatNOGS DB.</p>
        <button type="button" class="primary" id="f_go">Find passes</button> <span id="f_msg" class="sub"></span>
      </div>
    </div>
    <div class="card" id="f_box" hidden>
      <h2 id="f_title">Passes</h2>
      <p class="sub small" id="f_note" hidden></p>
      <label id="f_txall" class="txall" hidden>Transmitter for all passes <select id="f_txallsel"></select></label>
      <div class="scroll"><table><thead><tr><th></th><th>Time (yours)</th><th>Satellite</th><th>Max el</th><th>Len</th><th>Transmitter</th><th>Priority</th><th></th></tr></thead><tbody id="f_rows"></tbody></table></div>
      <div class="bar2" style="margin-top:10px"><button type="button" class="primary" id="f_sched">Schedule ticked passes</button><span id="f_smsg"></span></div>
    </div>
    <div class="card">
      <h2>Priority list</h2>
      <p class="sub small">Used by automatic scheduling on this station, and to pre-tick passes when you pick another station: higher numbers win when passes overlap. Pick the transmitter to observe for each satellite.</p>
      <p class="sub small" id="p_grnote"></p>
      <div class="scroll"><table><thead><tr><th>Satellite</th><th>Transmitter</th><th title="Use the transmitter gr-satellites can decode">GR</th><th>Priority (1&ndash;100)</th><th></th></tr></thead><tbody id="p_rows"></tbody></table></div>
      <div class="bar2" style="margin-top:10px">
        <input id="p_add" list="p_sats" placeholder="Add a satellite: type its name" style="max-width:320px">
        <datalist id="p_sats"></datalist>
        <button type="button" id="p_addbtn">Add</button>
        <button type="button" id="p_load">Load satellite list</button>
        <button type="button" class="primary" id="p_save">Save list</button>
        <span id="p_msg" class="sub"></span>
      </div>
    </div>
    <div class="card" id="o_box" hidden>
      <h2>My observations on other stations</h2>
      <p class="sub small">Scheduled from this dashboard, from the last 3 days and upcoming. Your station-side grader only sees your own stations, so vet these on the SatNOGS site.</p>
      <div class="scroll"><table><thead><tr><th>Time</th><th>Station</th><th>Satellite</th><th>Status</th><th>Obs</th></tr></thead><tbody id="o_rows"></tbody></table></div>
    </div>
  </div>
</section>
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
    <div class="seg subtabs" id="setnav"><button type="button" data-pane="station" class="on">Station</button><button type="button" data-pane="rotor">Rotator</button><button type="button" data-pane="dec">Decoders</button><button type="button" data-pane="kit">Kit</button></div>
    <div class="setpane" data-pane="station">
    <div id="groups" class="grid2"></div>
    <div class="card" id="wf_card"><h2>Wi-Fi</h2>
      <p class="sub small">See the Wi-Fi networks this Pi can hear and choose the one it uses. If the new network doesn't work (a wrong password, or it's out of range), the Pi goes back to the old one by itself within about 2 minutes.</p><details class="more small sub"><summary>More</summary>The password goes only to the Pi, into a NetworkManager file only root can read; it's never shown again or sent back to the browser. If the new network gives the Pi a different address, open the dashboard at that address. "2.4 GHz only" locks it to the longer-range band, which helps a Pi that keeps dropping on 5 GHz. Needs NetworkManager (Raspberry Pi OS bookworm, Debian 13).</details>
      <p class="small" id="wf_now"></p>
      <div class="bar2"><button type="button" id="wf_scan">Scan for networks</button><span id="wf_msg" class="small"></span></div>
      <div id="wf_list" class="wflist"></div>
      <div id="wf_pick" hidden>
        <p class="small"><b id="wf_ssid"></b> <span class="sub" id="wf_info"></span></p>
        <label id="wf_pwbox">Password<input id="wf_pw" type="password" autocomplete="new-password" spellcheck="false"></label>
        <label>Band<select id="wf_band"><option value="">Either (automatic)</option><option value="bg">2.4 GHz only (longer range)</option><option value="a">5 GHz only</option></select></label>
        <div class="bar2"><button type="button" class="primary" id="wf_go">Connect</button><button type="button" id="wf_cancel">Cancel</button></div>
      </div>
    </div>
    <div class="card"><h2>Other settings in config.yml</h2><p class="sub" id="other"></p></div>
    </div>
    <div class="setpane grid2" data-pane="rotor" hidden>
    <div id="rotgroup" class="rotgroup"></div>
    <div class="card" id="sh_card"><h2>Shared rotator</h2>
      <div id="sh_status" class="small"></div>
      <div id="sh_flipbox" class="small" hidden>
        <label class="chk"><input type="checkbox" id="sh_flip"> Track passes that cross the end stop over the top, from the other side</label>
        <small class="sub">A pass across the end stop makes the rotator swing all the way round in the middle of it. With this on, those passes are tracked at azimuth + 180° and elevation past 90°, so the antenna never reaches the stop. Needs a rotator that tilts to 180° (the Yaesu G-5500 does). Applies from the next pass, for both stations.</small>
        <label>End stop (where the rotator is fully anticlockwise)<select id="sh_stop"><option value="N">North</option><option value="S">South</option></select></label>
        <span id="sh_fmsg" class="small"></span>
      </div>
      <p id="sh_moves" class="small sub" hidden></p>
      <div id="sh_form">
      <p class="sub small">One rotator for two stations (say a VHF and a UHF yagi on one mast), first come, first served. A station that finds it busy still records.</p>
      <label>This station<select id="sh_mode"><option value="off">Doesn't share a rotator</option><option value="host">Has the rotator: share it</option><option value="client">Uses the rotator of another station</option></select></label>
      <div id="sh_host" hidden>
        <label>Controller model<input id="sh_model" list="rotmodels" spellcheck="false" placeholder="e.g. ROT_MODEL_GS232B"></label>
        <label>Controller device<input id="sh_dev" spellcheck="false" placeholder="/dev/ttyUSB0"></label>
        <label>Controller baud<select id="sh_baud"></select></label>
      </div>
      <div id="sh_client" hidden><label>Rotator address <small>host:port</small><input id="sh_addr" spellcheck="false" placeholder="192.168.0.224:4533"></label></div>
      <label id="sh_linkbox" hidden>Other station's number<input id="sh_linked" inputmode="numeric" placeholder="e.g. 1920"></label>
      <div class="bar2"><button type="button" class="primary" id="sh_save">Save</button></div>
      </div>
      <p id="sh_msg" class="small"></p>
      <details id="sh_logbox" hidden><summary class="small sub">Log</summary><ul id="sh_log" class="small sub"></ul></details>
    </div>
    <div class="card" id="rt_card"><h2>Rotator test</h2>
      <p class="sub small">Moves the rotator through the SatNOGS client, exactly as a pass would, so you can check it works without waiting for one.</p><details class="more small sub"><summary>More</summary>Locked during passes and for 10 minutes before one. Azimuth goes up to 450° and elevation up to 180°, for rotators that turn past north and tip over the top (the Yaesu G-5500 does both): 400° is north-east reached clockwise through north, and elevation 100° points 10° past straight up. A rotator that can't do that refuses or stops at its own limit.</details>
      <p class="small" id="rt_none" hidden></p>
      <div id="rt_form">
        <div class="rtpos"><div><span class="sub small">Azimuth</span><b id="rt_az">–</b></div><div><span class="sub small">Elevation</span><b id="rt_el">–</b></div><button type="button" class="mini" id="rt_read">Read</button></div>
        <div class="row3"><label>Azimuth<input id="rt_taz" inputmode="decimal" value="180"></label><label>Elevation<input id="rt_tel" inputmode="decimal" value="45"></label></div>
        <div class="bar2 rtquick"><span class="sub small">Quick:</span><button type="button" class="mini" data-q="0,0">N 0°</button><button type="button" class="mini" data-q="90,0">E</button><button type="button" class="mini" data-q="180,0">S</button><button type="button" class="mini" data-q="270,0">W</button><button type="button" class="mini" data-q="0,90">Up</button></div>
        <div class="bar2"><button type="button" class="primary" id="rt_go">Go</button><button type="button" id="rt_stop" class="danger">Stop</button><button type="button" id="rt_park">Park</button></div>
        <div class="bar2 rtparkrow"><span class="sub small">Park position:</span><input id="rt_paz" inputmode="decimal" placeholder="az" aria-label="Park azimuth"><input id="rt_pel" inputmode="decimal" placeholder="el" aria-label="Park elevation"><button type="button" class="mini" id="rt_psave">Save</button><span class="sub small" id="rt_pnote"></span></div>
        <label class="chk"><input type="checkbox" id="rt_after"> Park after each pass</label>
        <label class="chk"><input type="checkbox" id="rt_wait"> Wait at the next pass's starting point</label>
        <small class="sub">The SatNOGS client only starts moving the rotator when a pass begins, so the first 15-30 seconds (a minute for a pass tracked over the top) go by while the antenna travels. With this on, the rotator goes to where the next pass starts, already turned round if that pass is tracked over the top: straight after a pass if the next one (on either station sharing it) is within 30 minutes, instead of parking; otherwise 4 minutes before it. The station with the rotator does this.</small>
        <p id="rt_msg" class="small"></p>
      </div>
    </div>
</div>
    <div class="setpane" data-pane="dec" hidden>
    <div class="grid2">
    <div class="card" id="sv_card"><h2>SSTV pictures</h2>
      <p class="sub small">After each pass of a satellite on this list, the station-side grader looks for SSTV pictures in the recording (Robot 36/72, Martin, Scottie, PD 90/120/180), at low priority.</p><details class="more small sub"><summary>More</summary>Pictures show in the dashboard's Pictures box. Schedule the satellite's SSTV or FM transmitter: other modes don't record FM audio.</details>
      <p class="bad small" id="sv_none" hidden></p>
      <div id="sv_form">
        <label class="chk"><input type="checkbox" id="sv_on"> Decode SSTV pictures after each pass</label>
        <label class="chk"><input type="checkbox" id="sv_up"> Also upload them to the observation on SatNOGS</label>
        <label>Satellites <small class="sub">(NORAD numbers)</small><div class="satpick"><span id="sv_tags"></span><input id="sv_add" inputmode="numeric" placeholder="Add a NORAD number, e.g. 57172" autocomplete="off"></div></label>
        <div class="bar2"><button type="button" class="primary" id="sv_save">Save</button><button type="button" id="sv_reset">Default list</button><span id="sv_msg" class="small"></span></div>
      </div>
    </div>
    <div class="card" id="mt_card"><h2>Meteor weather pictures</h2>
      <p class="sub small">Pictures of the Earth from the Russian weather satellites METEOR M2-3 and M2-4 (LRPT on 137 MHz). During each Meteor pass the station records the radio signal to the SD card; afterwards SatDump turns it into pictures at the lowest priority (paused while another pass is received), and the recording is deleted.</p><details class="more small sub"><summary>More</summary>Needs a 137 MHz antenna and SatDump, which Debian 13 (trixie) provides: it's installed when you switch this on. Passes must be scheduled on SatNOGS's "LRPT IQ recording usage" transmitter (the normal LRPT ones only record 48 kHz, too narrow): with this on, the Scheduler picks it for Meteor passes. A recording takes about 0.6 GB while it waits; decoding takes a few minutes on a Pi 4, longer on a Pi 3. Switching on or off sets the SatNOGS client's before/after-pass scripts and restarts it.</details>
      <p class="bad small" id="mt_none" hidden></p>
      <div id="mt_form">
        <label class="chk"><input type="checkbox" id="mt_on"> Record and decode Meteor passes</label>
        <label class="chk"><input type="checkbox" id="mt_up"> Also upload the pictures to the observation on SatNOGS</label>
        <label class="chk" id="mt_prio_l"><input type="checkbox" id="mt_prio"> Add METEOR M2-3 and M2-4 to the Scheduler's priority list</label>
        <div class="bar2"><button type="button" class="primary" id="mt_save">Save</button><span id="mt_msg" class="small"></span></div>
        <p class="small" id="mt_state"></p>
        <div id="mt_log" class="sub small"></div>
      </div>
    </div>
    <div class="card" id="dg_card"><h2>Digipeater traffic</h2>
      <p class="sub small">Shows the APRS and AX.25 packets this station hears through satellite digipeaters (ISS, now on 437.825; ERMINAZ-2U on 435.900 and about 25 more, read from SatNOGS DB): who was heard, their path, position on a map, messages.</p><details class="more small sub"><summary>More</summary>The grader keeps each pass's frames; the last week's passes come from SatNOGS.</details>
      <p class="bad small" id="dg_none" hidden></p>
      <label class="chk"><input type="checkbox" id="dg_on"> Show digipeater traffic on the dashboard</label>
      <label class="chk"><input type="checkbox" id="dg_mqtt"> Also send each new packet to MQTT <small class="sub" id="dg_mqhint"></small></label>
      <label>MQTT topic <small class="sub">(leave empty for the default)</small><input id="dg_topic" autocomplete="off"></label>
      <div class="bar2"><button type="button" class="primary" id="dg_save">Save</button><span id="dg_msg" class="small"></span></div>
    </div>
    </div>
    <div class="card" id="tl_card"><h2>Telemetry from space</h2>
      <p class="sub small">Decodes the packets this station receives into readable values (battery, temperatures, solar panels, messages) for every satellite SatNOGS has a decoder for, and shows them on Results.</p><details class="more small sub"><summary>More</summary>It installs SatNOGS's own decoder package (satnogs-decoders, about 17 MB) into the dashboard's folder and refreshes it monthly as decoders for new satellites arrive. Decoding runs after passes, at low priority, never during a recording. The grader keeps each pass's packets; the last week's passes come from SatNOGS.</details>
      <label class="chk"><input type="checkbox" id="tl_on"> Decode satellite telemetry from this station's passes</label>
      <p class="sub small" id="tl_state"></p>
      <div id="tl_pick" hidden><p class="small" style="margin:8px 0 4px"><b>Show on Results and in the full-screen view</b> <span class="sub">(newly heard satellites start ticked)</span></p><div id="tl_list" class="tlpick"></div></div>
      <div class="bar2"><button type="button" class="primary" id="tl_save">Save</button><button type="button" id="tl_refetch" title="Read this station's passes from the last 7 days on SatNOGS again and decode all their packets from scratch">Fetch the last week again</button><span id="tl_msg" class="small"></span></div>
      <p class="sub small" id="tl_rf"></p>
    </div>
    <div class="card" id="mq_card"><h2>Grade publishing (MQTT)</h2>
      <div id="mq_none" hidden><p class="sub">The station-side grader isn't installed on this Pi, so there are no grades to publish. To install it (and keep this dashboard), log in with PuTTY and run:</p>
        <pre id="mq_cmd" class="small" style="white-space:pre-wrap">curl -fLO https://raw.githubusercontent.com/Karl-VE6KDX/SatNOGS-Station-Kit/main/install.sh &amp;&amp; sudo sh install.sh</pre>
        <button type="button" class="mini" id="mq_copy">Copy</button></div>
      <div id="mq_form" hidden>
        <p class="sub small">The grader grades each pass on this Pi. With MQTT on, it also sends every grade to your broker (Node-RED, Home Assistant…).</p><details class="more small sub"><summary>More</summary>These settings only restart the grader, never the SatNOGS client, so saving is safe during a pass.</details>
        <label class="chk"><input type="checkbox" id="mq_on"> Send grades to an MQTT broker</label>
        <div class="row3">
          <label>Broker address<input id="mq_host" placeholder="192.168.0.158" autocomplete="off"><span class="ferr" id="mqe_host"></span></label>
          <label>Port<input id="mq_port" inputmode="numeric" placeholder="1883"><span class="ferr" id="mqe_port"></span></label>
        </div>
        <label>Topic<input id="mq_topic" autocomplete="off"><span class="ferr" id="mqe_topic"></span></label>
        <div class="row3">
          <label>User name <small>only if your broker needs a login</small><input id="mq_user" autocomplete="off"><span class="ferr" id="mqe_user"></span></label>
          <label>Password <small id="mq_pwhint">leave blank to keep the saved one</small><input id="mq_pass" type="password" autocomplete="new-password"><span class="ferr" id="mqe_password"></span></label>
        </div>
        <label class="chk" id="mq_clearbox" hidden><input type="checkbox" id="mq_clear"> Remove the saved password</label>
        <p class="sub small" id="mq_client"></p>
        <div class="bar2"><button type="button" class="primary" id="mq_save">Save</button><button type="button" id="mq_test">Send test message</button><button type="button" id="mq_undo">Undo last change</button></div>
        <p id="mq_msg" class="small"></p>
      </div>
    </div>
    </div>
    <div class="setpane grid2" data-pane="kit" hidden>
    <div class="card" id="ku_card"><h2>Kit updates</h2>
      <p class="sub small" id="ku_ver"></p>
      <div class="bar2"><button type="button" id="ku_check">Check for updates</button><button type="button" class="primary" id="ku_go" hidden>Update now</button></div>
      <label class="chk"><input type="checkbox" id="ku_auto"> Update automatically</label>
      <p class="sub small">Installs each new release by itself, when no pass is due in the next 30 minutes. The SatNOGS client keeps running; only the dashboard and the grader restart.</p>
      <p id="ku_msg" class="small"></p>
    </div>
    <div class="card" id="wd_card"><h2>Watchdogs</h2>
      <p class="sub small">For stations nobody can get to quickly.</p>
      <label class="chk"><input type="checkbox" id="wd_freeze"> Reboot if the Pi freezes</label>
      <p class="sub small">The Pi's built-in hardware watchdog: if the system stops responding for 15 seconds, it reboots by itself.</p>
      <label class="chk"><input type="checkbox" id="wd_net"> Recover if the network is lost</label>
      <p class="sub small">Checked every minute. After 5 minutes with no reply from the router or the internet it restarts the network (and the Wi-Fi driver, which can get stuck on a Pi 4); after 10 minutes it reboots, but not during a recording, at most once an hour and three times a day.</p>
      <p id="wd_msg" class="small"></p>
      <details id="wd_logbox" hidden><summary class="small sub">Network watchdog log</summary><ul id="wd_log" class="small sub"></ul></details>
    </div>
    <div class="card" id="ct_card"><h2>Kit user count</h2>
      <p class="sub small">Once a day the station checks GitHub for a new kit version. Counted stations read the version file attached to the latest release, and GitHub counts those downloads, so the kit's author can see roughly how many stations use it.</p><details class="more small sub"><summary>More</summary>Nothing about the station is sent: it's the same file for everyone.</details>
      <label class="chk"><input type="checkbox" id="ct_on"> Count this station</label>
      <div class="bar2"><button type="button" class="primary" id="ct_save">Save</button><span id="ct_msg" class="small"></span></div>
    </div>
    </div>
    <div class="setpane" data-pane="station rotor" id="stationtail">
    <div class="bar2 sticky"><button type="button" id="review" class="primary">Review changes</button><span id="emsg" class="bad"></span></div>
    <div id="diff" class="card" hidden><h2>About to change</h2><ul id="difflist"></ul>
      <p class="sub" id="diffnote">Applying restarts the SatNOGS client for a few seconds. The old settings are saved, so Undo can put them back.</p>
      <button type="button" id="go" class="primary">Apply now</button> <button type="button" id="cancel">Cancel</button>
      <label class="chk" id="forcebox" hidden><input type="checkbox" id="force"> I've checked no observation is running</label></div>
    <div id="applybox" class="card" hidden><h2>Applying</h2><div id="astatus"></div><pre id="alog"></pre></div>
    </div>
  </div>
</section>
<dialog id="askdlg"><p id="askmsg"></p><div class="bar2"><button type="button" class="primary" id="askok">OK</button><button type="button" id="askno">Cancel</button></div></dialog>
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
    + '<div class="legend" style="font-size:12px"><span class="ok">■</span> packet at centre &nbsp; <span class="warn">■</span> full-width burst &nbsp; pass start → end</div>';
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
    pill = 'Network: <span class="net ' + cls + '"' + (notAvail ? ' title="The station is checking in, but Available is unticked on its SatNOGS page: your own observations still run, other users can\'t schedule on it."' : '') + '>' + esc(txt) + '</span>';
  }
  $('net').innerHTML = pill;
  $('upd').textContent = 'Updated ' + new Date(data.now).toLocaleTimeString();
  const n = data.network || {};
  const stale = n.error && (!n.ok_at || n.error_at > n.ok_at);
  $('stale').hidden = !stale;
  if (stale) $('stale').textContent = 'SatNOGS Network data may be out of date: ' + n.error + (n.ok_at ? '. Last good update ' + new Date(n.ok_at * 1000).toLocaleTimeString() + '.' : '.') + ' Station health is live.';
  // compact: related readings share a line (they wrap on a narrow screen); problems keep full text
  const rows = [], dot = ' <span class="sub">·</span> ';
  if (h.model) rows.push(['Board', esc(h.model.replace(/^Raspberry Pi/, 'Pi'))]);
  const sys = [];
  if (h.temp_c != null) sys.push(`CPU <span class="${h.temp_c >= 80 ? 'bad' : h.temp_c >= 70 ? 'warn' : 'ok'}">${h.temp_c} °C</span>`);
  if (h.throttled) sys.push('Power ' + (h.throttle_flags.length ? `<span class="${h.throttle_flags.some(f => f.includes('now')) ? 'bad' : 'warn'}">${esc(h.throttle_flags.join(', '))}</span>` : '<span class="ok">OK</span>'));
  if (h.load != null) sys.push('Load ' + esc(h.load));
  if (h.mem_used_pct != null) sys.push('Memory ' + h.mem_used_pct + '%');
  if (h.disk_free_gb != null) sys.push(`Disk <span class="${h.disk_free_gb < 2 ? 'bad' : h.disk_free_gb < 5 ? 'warn' : ''}">${h.disk_free_gb} GB free</span>`);
  if (h.uptime_s != null) sys.push('Up ' + Math.floor(h.uptime_s / 86400) + ' d ' + Math.floor(h.uptime_s % 86400 / 3600) + ' h');
  if (sys.length) rows.push(['System', sys.join(dot)]);
  const w = h.wifi;                                  // Wi-Fi signal (or Wired)
  if (w && w.wired) rows.push(['Network', 'Wired <span class="sub">(' + esc(w.wired) + ')</span>']);
  else if (w) {
    const q = v => v == null ? '' : v >= -60 ? 'ok' : v >= -70 ? 'warn' : 'bad', word = v => v >= -60 ? 'good' : v >= -70 ? 'fair' : 'weak';
    const wl = [];
    if (!w.ok) wl.push('<span class="bad">not connected</span>');
    else if (w.dbm != null) wl.push(`<span class="${q(w.dbm)}" title="Signal at the Pi: better than −60 dBm is good, −60 to −70 fair, below −70 weak">${w.dbm} dBm</span> <span class="sub">(${word(w.dbm)})</span>`);
    if (w.band) wl.push(esc(w.band));
    if (w.weakest != null && w.weakest < (w.dbm == null ? 0 : w.dbm) - 3) wl.push(`weakest today <span class="${q(w.weakest)}">${w.weakest}</span>`);
    if (w.drops != null) wl.push(w.drops ? `<span class="${w.drops > 2 ? 'bad' : 'warn'}">${w.drops} drop${w.drops > 1 ? 's' : ''} in 24 h</span>` + (w.last_drop ? ` <span class="sub">(last ${esc(fmtT(w.last_drop * 1000))})</span>` : '') : 'no drops in 24 h');
    if (w.aos && w.aos.dbm != null) wl.push(`at last AOS <span class="${q(w.aos.dbm)}" title="${esc(w.aos.sat || '')}, ${esc(fmtT(w.aos.t * 1000))}">${w.aos.dbm}</span>`);
    rows.push(['Wi-Fi', wl.join(dot)]);
  }
  if (h.rotor_moves) rows.push(['Rotator', movesText(h.rotor_moves).replace('Rotator today: ', 'today ')]);
  const img = (h.containers || []).find(c => c.name === 'satnogs_satnogs-client');
  const S = (data.versions || {}).satnogs || {};
  const cli = [];
  if (h.client) cli.push(h.client.state === 'running' && !h.client.restarts ? '<span class="ok">running</span>' : `<span class="bad">${esc(h.client.state)}, ${h.client.restarts} restarts</span>`);
  let notes = '';
  if (img) {
    const cl = S.client;
    let tag = '';
    if (S.track === 'development') tag = S.dev_update ? ' <span class="warn">(Development: newer build available)</span>' : ' <span class="warn">(Development)</span>';
    else if (S.track === 'fixed') tag = ' <span class="sub">(fixed version chosen in Settings)</span>';
    else if (S.behind && S.behind.length) tag = ' <span class="warn">SatNOGS update available</span>';
    else if (cl && cl.running === cl.pinned) tag = ' <span class="sub">(Stable, latest)</span>';
    cli.push(esc(img.image.replace(/^librespace\/satnogs-client:/, '')) + tag);
    if (S.start_error) notes += `<div class="bad">The SatNOGS client couldn't start: ${esc(startWhy(S.start_error))}</div>`;
    else if (S.trouble) notes += `<div class="bad">The client isn't running properly on this version. Settings > SatNOGS software > choose Stable and apply to go back.</div>`;
    if (h.client_restart && h.client_restart.at && Date.now() / 1000 - h.client_restart.at < 7 * 86400)
      notes += `<div class="sub small">Started again by the grader ${esc(fmtT(h.client_restart.at * 1000))}: ${esc(h.client_restart.why || '')}</div>`;
    const more = [];
    if (S.track === 'stable' && S.published) more.push(`${esc(S.published)} on Docker Hub (not in SatNOGS setup yet)`);
    if (S.dev_available) more.push(`Dev build ${esc(S.dev_available)} available in Settings`);
    if (more.length) notes += `<div class="sub small">${more.join(' · ')}</div>`;
  }
  if (st.client_version || st.last_seen) cli.push('SatNOGS sees ' + esc(st.client_version || '?') + (st.last_seen ? ', heard ' + esc(fmtT(st.last_seen)) : ', <span class="warn">never heard from</span>'));
  if (cli.length || notes) rows.push(['Client', cli.join(dot) + notes]);
  if (st.status === 'Offline' && st.is_connected === true && st.is_available === false)
    rows.push(['SatNOGS', '<span class="warn">Connected, but <b>Available</b> is unticked on the station\'s SatNOGS page: observations you schedule still run, but other SatNOGS users can\'t schedule on it.</span>']);
  const add = [];
  const GS = data.grsat;
  if (GS) add.push('gr-satellites ' + (GS.on ? (GS.feed ? '<span class="ok">on</span>' : '<span class="warn">on, but no signal feed (udp_dump_host is empty): switch it off and on in Settings</span>') : '<span class="sub">off</span>'));
  const gr = data.grader;
  let mq = '';
  if (gr && gr.installed) {
    add.push('Grader ' + (gr.active === 'active' ? '<span class="ok">running</span>' : `<span class="bad">${esc(gr.active)}</span>`));
    if (!gr.mqtt) mq = 'MQTT <span class="sub">off</span>';
    else {
      const tgt = esc(gr.mqtt.host + (gr.mqtt.port !== '1883' ? ':' + gr.mqtt.port : '') + ' → ' + gr.mqtt.topic);
      const failing = gr.last_err && (!gr.last_ok || gr.err_at > gr.last_ok);
      mq = 'MQTT ' + tgt + (failing ? `<div class="warn">Last send failed${gr.err_at ? ' ' + esc(fmtT(gr.err_at * 1000)) : ''}: ${esc(gr.last_err)}${gr.waiting ? ` (${gr.waiting} grade${gr.waiting > 1 ? 's' : ''} waiting)` : ''}</div>`
        : gr.last_ok ? ` <span class="sub">· last sent ${esc(fmtT(gr.last_ok * 1000))}${gr.last_obs ? ' (#' + esc(gr.last_obs) + ')' : ''}</span>` : ' <span class="sub">· nothing sent yet</span>');
    }
  } else if (gr) add.push('Grader <span class="sub">not installed</span>');
  if (add.length) rows.push(['Add-ons', add.join(dot)]);
  if (mq) rows.push(['MQTT', mq.replace(/^MQTT /, '')]);
  const short = t => t.replace(/^Up /, 'up ').replace(/About an? /i, '1 ').replace(/ hours?/, ' h').replace(/ days?/, ' d').replace(/ minutes?/, ' min').replace(/ weeks?/, ' wk').replace(/ seconds?/, ' s');
  rows.push(['Containers', (h.containers || []).map(c => `<span class="${/^Up/.test(c.status) && !/Restarting/.test(c.status) ? '' : 'bad'}" title="${esc(c.status)}">${esc(c.name.replace(/^(satnogs|ansible)_/, ''))} ${esc(short(c.status))}</span>`).join(dot) || '<span class="empty">none</span>']);
  const V = data.versions || {};
  const verTxt = v => v === null || v === undefined ? '' : v === '' ? '<span class="warn">older (before version numbers)</span>' : esc(v);
  const ver = [];
  if (V.kit) ver.push('Kit ' + esc(V.kit) + (V.latest && !V.update.length ? ' <span class="sub">(latest)</span>' : ''));
  if ('grader' in V) { const gv = V.grader === '' || V.watcher === '' ? '' : V.grader; ver.push('Grader ' + verTxt(gv)); }
  if (ver.length) rows.push(['Versions', ver.join(dot)]);
  $('health').innerHTML = rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('');
  if (V.kit) {                                       // the station was updated (by hand or automatically): load the new page
    if (!PAGE_KIT) PAGE_KIT = V.kit;
    else if (V.kit !== PAGE_KIT && !UPD.busy) {
      const sec = $('settings'), busy = !sec.hidden && (sec.querySelector('.changed') || PLdirty || SH_EDIT || (sec.contains(document.activeElement) && /INPUT|SELECT|TEXTAREA/.test(document.activeElement.tagName)));
      if (!busy) { location.reload(); return; }
    }
  }
  const upd = V.update && V.update.length;
  const satUpd = (S.behind && S.behind.length) || S.dev_update;
  $('verpill').innerHTML = (upd ? `<span class="net update" data-go="updnote" title="Station Kit version ${esc(V.latest)} is available: click for the update command">Update available</span>`
    : V.kit ? `<span class="net ver" title="SatNOGS Station Kit version${V.latest ? ' (up to date)' : ''}">v${esc(V.kit)}</span>` : '')
    + (satUpd ? ` <span class="net update" data-go="satnote" title="Newer SatNOGS software is available: click for details">${S.dev_update ? 'SatNOGS dev update' : 'SatNOGS update'}</span>` : '')
    + (S.start_error || S.trouble ? ` <span class="net offline" data-go="satnote" title="${S.start_error ? 'The SatNOGS client couldn\'t start' : 'The client isn\'t running properly on the chosen version'}">Client problem</span>` : '')
    + (!satUpd && !S.trouble && S.dev_available ? ` <span class="net ver" data-go="health" title="Development build ${esc(S.dev_available)} is published. For testing only: choose it in Settings > SatNOGS software if you want to try it.">Dev build available</span>` : '');
  $('verpill').insertAdjacentHTML('beforeend', sharePill(data.share));
  $('verpill').querySelectorAll('[data-go]').forEach(el => el.onclick = () => $(el.dataset.go).scrollIntoView({behavior: 'smooth', block: 'center'}));
  $('verpill').querySelectorAll('[data-share]').forEach(el => el.onclick = () => { showTab('set'); setPane('rotor'); setTimeout(() => $('sh_card').scrollIntoView({behavior: 'smooth', block: 'center'}), 600); });
  $('satnote').hidden = !(satUpd || S.trouble || S.start_error);
  let sn = '';
  if (S.start_error) sn += `<b>Client problem:</b> the SatNOGS client couldn't start: ${esc(startWhy(S.start_error))}<br>`;
  else if (S.trouble) sn += `<b>Client problem:</b> the SatNOGS client keeps stopping on the version chosen in Settings (${esc(S.chosen)}). To go back: Settings > SatNOGS software > <b>Stable</b> > Review > Apply.<br>`;
  if (S.dev_update) sn += `<b>SatNOGS dev update:</b> development build <b>${esc(S.dev_update.newest)}</b> is available (this station runs ${esc(S.dev_update.running)}). To update: Settings > SatNOGS software > <b>Development</b> > Review > Apply, between passes.`;
  else if (S.behind && S.behind.length) sn += `<b>SatNOGS update available:</b> SatNOGS's setup tool now installs `
    + S.behind.map(b => `${esc(b.image.replace(/^librespace\//, ''))} <b>${esc(b.pinned)}</b> (this station runs ${esc(b.running)})`).join(', ')
    + `. To update, log in to this Pi with PuTTY, run <code>sudo satnogs-setup</code>, choose <b>Update</b>, then <b>Apply</b>. Do it between passes, and read the release notes on community.libre.space first.`;
  if (sn) $('satnote').innerHTML = sn;
  $('updnote').hidden = !upd;
  if (upd && !UPD.busy) $('updnote').innerHTML = `<b>Update available:</b> version ${esc(V.latest)} is on GitHub (this station's ${esc(V.update.join(' and '))} ${V.update.length > 1 ? 'are' : 'is'} older). `
    + `<button type="button" class="primary mini" id="upd_go">Update now</button>`
    + `<details class="small"><summary class="sub">Or update with PuTTY</summary>Log in to this Pi and run:<br><code style="user-select:all;word-break:break-all">${esc(V.command)}</code></details>`;
  if ($('upd_go')) $('upd_go').onclick = updateNow;
  $('updnote').hidden = !upd || UPD.busy;

  const G = data.grades, TG = data.to_grade;
  // only say "everything graded" when SatNOGS actually answered with none waiting
  $('tograde').innerHTML = !TG ? '<span class="sub">checking SatNOGS for passes waiting to be graded…</span>'
    : typeof TG.n === 'number' && TG.n > 0
    ? `<a href="${esc(TG.link)}" target="_blank" rel="noopener" title="Observations SatNOGS still lists as not graded (with a waterfall)">${TG.n}${TG.more ? '+' : ''} waiting to be graded on SatNOGS &#8599;</a>`
      + (TG.error ? ' <span class="sub" title="' + esc(TG.error) + '">(last check failed, count from earlier)</span>' : '')
    : TG.n === 0 && !TG.error ? '<span class="ok">Everything graded on SatNOGS</span>'
    : `<span class="warn" title="${esc(TG.error || '')}">Couldn't check SatNOGS for passes waiting to be graded</span>`;
  WFK = new Set(data.waterfalls || []);
  showWF(G);
  if (G === null) {
    $('latest').innerHTML = '<span class="empty">The station-side grader isn\'t installed on this station, so there are no grades to show.</span>';
    $('history').innerHTML = $('bysat').innerHTML = '<span class="empty">No grader installed.</span>';
  } else if (!G.length) {
    $('latest').innerHTML = '<span class="empty">No observations graded yet.</span>';
    $('history').innerHTML = $('bysat').innerHTML = '<span class="empty">Nothing yet.</span>';
  } else {
    const g = G[0];
    // one compact line (wraps on a narrow screen), so the waterfall below gets the room
    $('latest').innerHTML = `<div class="lgline"><span class="pill ${vcls(g.verdict)}">${esc(vtxt(g.verdict))}</span>
      <b>${esc(g.sat || 'Observation ' + g.obs_id)}</b> <a href="${esc(obsUrl(g))}" target="_blank" rel="noopener">#${esc(g.obs_id)}</a>
      <span class="sub">${esc(fmtT(g.start))}${g.max_alt != null ? ' · max ' + esc(g.max_alt) + '°' : ''}${g.mode ? ' · ' + esc(g.mode) : ''}${g.confidence ? ' · ' + esc(g.confidence) + ' confidence' : ''} · ${g.packets.length} packet${g.packets.length === 1 ? '' : 's'}</span></div>
      ${strip(g)}${g.note ? '<div class="warn small" style="margin-top:4px">' + esc(g.note) + '</div>' : ''}`;
    $('history').innerHTML = '<table><thead><tr><th>When</th><th>Satellite</th><th>Max el</th><th>Verdict</th><th>Packets</th><th>Notes</th><th></th></tr></thead><tbody>'
      + G.map(g => `<tr><td>${esc(fmtT(g.start || g.graded_at))}</td><td><a href="https://network.satnogs.org/observations/${esc(g.obs_id)}/" target="_blank" rel="noopener">${esc(g.sat || '#' + g.obs_id)}</a></td><td>${g.max_alt != null ? esc(g.max_alt) + '°' : ''}</td><td class="${vcls(g.verdict)}">${esc(vtxt(g.verdict))}</td><td>${g.packets.length}</td><td>${esc(g.note)}</td>`
        + `<td class="t">${WFK.has(+g.obs_id) ? `<button type="button" class="mini" data-wf="${esc(g.obs_id)}" title="Show this waterfall in the Last pass waterfall box">waterfall</button> ` : ''}<a href="${esc(obsUrl(g))}" target="_blank" rel="noopener" class="small" title="Opens this observation on SatNOGS Network, where you grade it">Grade &#8599;</a></td></tr>`).join('') + '</tbody></table>';
    const by = {};
    G.filter(g => g.sat).forEach(g => { const k = g.sat; (by[k] = by[k] || {n: 0, s: 0}).n++; if (g.verdict === 'signal') by[k].s++; });
    const pend = G.filter(g => !g.sat).length;
    $('bysat').innerHTML = (pend ? `<div class="sub" style="margin-bottom:6px">${pend} observation${pend > 1 ? 's' : ''} still being looked up; they'll appear after the next refresh or two.</div>` : '') + Object.entries(by).sort((a, b) => b[1].s / b[1].n - a[1].s / a[1].n || b[1].n - a[1].n)
      .map(([k, v]) => { const p = Math.round(100 * v.s / v.n); return `<div class="bar"><span title="${esc(k)}">${esc(k)}</span><div><i style="width:${p}%"></i></div><span>${p}% <span class="sub">(${v.s}/${v.n})</span></span></div>`; }).join('');
    { const E = Object.entries(by), best = E.filter(e => e[1].n >= 3).sort((a, b) => b[1].s / b[1].n - a[1].s / a[1].n)[0];
      $('bysatnote').textContent = E.length + ' satellite' + (E.length === 1 ? '' : 's') + (best ? ` · best with 3+ passes: ${best[0]} ${Math.round(100 * best[1].s / best[1].n)}%` : ''); }
  }
  renderPasses();
}
function renderPasses() {
  const U = (data.upcoming || []).filter(p => new Date(p.end).getTime() > Date.now());
  if (data.upcoming && data.upcoming.error) { $('passes').innerHTML = '<span class="empty">Couldn\'t reach SatNOGS Network: ' + esc(data.upcoming.error) + '</span>'; return; }
  const day = U.filter(p => new Date(p.start).getTime() < Date.now() + 86400000), mine = day.filter(p => isMe(p.observer)).length;
  $('passcount').textContent = U.length ? `${U.length} scheduled · ${day.length} in the next 24 h` : '';
  $('passes').innerHTML = U.length ? '<table><thead><tr><th>Start</th><th>Countdown</th><th>Satellite</th><th>Max el</th><th>Mode</th><th>Scheduled by</th></tr></thead><tbody>'
    + U.map(p => { const c = countdown(p.start, p.end); return `<tr class="${c.now ? 'now' : p.observer && !isMe(p.observer) ? 'other' : ''}"><td>${esc(fmtT(p.start))}</td><td>${esc(c.txt)}</td><td><a href="https://network.satnogs.org/observations/${esc(p.id)}/" target="_blank" rel="noopener">${esc(p.sat || '#' + p.id)}</a></td><td class="${p.max_altitude >= 35 ? 'hi' : ''}">${esc(p.max_altitude)}°</td><td>${esc(p.transmitter_mode)}</td><td>${who(p.observer)}</td></tr>`; }).join('') + '</tbody></table>'
    + (day.length && OWNER() ? `<div class="sub small" style="margin-top:8px">Next 24 h: ${mine} pass${mine === 1 ? '' : 'es'} by you, ${day.length - mine} by other operators (lightly tinted).</div>` : '')
    : '<span class="empty">No passes scheduled.</span>';
}
// ---------- who scheduled / who uses this station ----------
// Docker's start error in plain words (a missing rotator device is the usual one after a reboot)
function startWhy(e) {
  const m = /(\/dev\/[\w\/.-]+)/.exec(e || '');
  if (m && /no such file|not found|error gathering device/i.test(e)) return `the device ${m[1]} isn't there (rotator unplugged, switched off or not ready yet). The grader starts the client again once it appears. (Docker said: ${e})`;
  return e;
}
const OWNER = () => ((data && data.station) || {}).owner || '';
const isMe = u => !!u && !!OWNER() && u.toLowerCase() === OWNER().toLowerCase();
const who = u => !u ? '<span class="sub">?</span>' : isMe(u) ? `<b class="you" title="${esc(u)}">You</b>`
  : `<a href="https://network.satnogs.org/users/${encodeURIComponent(u)}/" target="_blank" rel="noopener" title="SatNOGS profile">${esc(u)}</a>`;
let USE = null, UP = 'week';
try { UP = localStorage.getItem('dash_useperiod') || 'week'; } catch (e) {}
async function loadUsage() {
  try { USE = await (await fetch('/api/usage', {cache: 'no-store'})).json(); renderUsage(); } catch (e) {}
}
const hrs = s => s >= 36000 ? Math.round(s / 3600) + ' h' : (s / 3600).toFixed(1) + ' h';
function renderUsage() {
  document.querySelectorAll('#useseg button').forEach(b => b.classList.toggle('on', b.dataset.p === UP));
  if (!USE) return;
  const P = USE.periods[UP], el = $('usage'), lbl = {week: '7 days', month: '30 days', year: '365 days'}[UP];
  if (!P.rows.length) { el.className = 'empty'; el.textContent = USE.at ? 'No finished observations in the last ' + lbl + '.' : 'Collecting this station\'s history from SatNOGS: the week shows within a few minutes.' + (USE.err ? ' (' + USE.err + ')' : ''); return; }
  const top = P.rows[0].secs || 1, total = P.busy || 1;
  el.className = '';
  el.innerHTML = '<table><thead><tr><th>#</th><th>Operator</th><th>Passes</th><th>Time</th><th>Share</th><th title="Share of rated passes SatNOGS rated good">Good</th></tr></thead><tbody>'
    + P.rows.slice(0, 10).map((r, i) => { const sh = Math.round(100 * r.secs / total), g = r.rated ? Math.round(100 * r.good / r.rated) : null;
      return `<tr class="${isMe(r.user) ? 'me' : ''}"><td>${i + 1}</td><td>${who(r.user)}</td><td>${r.passes}</td><td class="t">${hrs(r.secs)}</td>`
        + `<td class="t"><span class="shb" style="width:${Math.max(2, Math.round(70 * r.secs / top))}px"></span>${sh}%</td><td class="${g != null && g >= 50 ? 'hi' : ''}">${g == null ? '<span class="sub">&ndash;</span>' : g + '%'}</td></tr>`; }).join('')
    + '</tbody></table>'
    + (P.rows.length > 10 ? `<div class="sub small">…and ${P.rows.length - 10} more</div>` : '')
    + `<div class="sub small" style="margin-top:8px">Last ${lbl}: recording <b>${Math.round(100 * P.busy / P.span)}%</b> of the time (${hrs(P.busy)} of ${Math.round(P.span / 3600)} h) · ${P.rows.reduce((a, r) => a + r.passes, 0)} passes by ${P.rows.length} operator${P.rows.length === 1 ? '' : 's'}</div>`
    + (P.complete ? '' : `<div class="warn small">Still collecting: ${P.have_days} of ${UP === 'month' ? 30 : 365} days so far.</div>`);
}
$('useseg').addEventListener('click', e => { const p = e.target.dataset.p; if (!p) return; UP = p; try { localStorage.setItem('dash_useperiod', p); } catch (x) {} renderUsage(); });
// ---------- pictures the station decoded (SSTV, weather images, ...) ----------
let PICS = null;
async function loadPics() {
  try { PICS = (await (await fetch('/api/pictures', {cache: 'no-store'})).json()).pictures || []; renderPics(); } catch (e) {}
}
function renderPics() {
  if (!PICS) return;
  const el = $('pics');
  if (!PICS.length) { el.className = 'empty'; $('picnote').textContent = 'none yet';
    el.textContent = 'No pictures yet. Pictures your station decodes (for example ISS SSTV in PD-120, or images someone else decoded from your recordings) show here.'; return; }
  el.className = 'strip2';
  $('picnote').textContent = PICS.length + ' picture' + (PICS.length === 1 ? '' : 's') + ` · newest ${PICS[0].sat || 'observation'}, ${fmtT(PICS[0].t * 1000)}` + ($('f_pics').open ? ' · click one to open it full size' : '');
  el.innerHTML = PICS.map(p => `<div class="pic"><a href="${esc(p.url)}" target="_blank" rel="noopener"><img src="${esc(p.url)}" alt="" loading="lazy"></a>`
    + `<div><b>${esc(p.sat || 'Observation')}</b></div><div>${esc(fmtT(p.t * 1000))}</div>`
    + `<div><a href="https://network.satnogs.org/observations/${esc(p.obs)}/" target="_blank" rel="noopener">#${esc(p.obs)}</a>${p.who && !isMe(p.who) ? ' · ' + esc(p.who) : ''}</div></div>`).join('');
}
// folding cards (Upcoming passes on the Dashboard; the Results tab's cards) start open;
// after that each browser remembers how you left them
['f_live', 'f_passes', 'f_history', 'f_pics', 'f_tlm', 'f_bysat', 'f_digi'].forEach(id => { const d = $(id);
  let v = null; try { v = localStorage.getItem('dash_' + id); } catch (e) {}
  d.open = v === null ? d.dataset.open === '1' : v === '1';
  d.addEventListener('toggle', () => { try { localStorage.setItem('dash_' + id, d.open ? '1' : '0'); } catch (e) {} if (id === 'f_pics') renderPics(); if (id === 'f_digi' && d.open) renderDigi(); }); });
// ---------- digipeater traffic (APRS / AX.25 heard through satellites) ----------
let DG = null, DGD = 7, MAP = null, MAPL = null, MARK = {};
try { DGD = +localStorage.getItem('dash_digidays') || 7; } catch (e) {}
async function loadDigi() {
  try { DG = await (await fetch('/api/digi?days=30&beacons=1', {cache: 'no-store'})).json(); } catch (e) { return; }
  $('f_digi').hidden = !DG.on; if (DG.on) renderDigi();
}
function digiPk() { const cut = Date.now() / 1000 - DGD * 86400; return (DG.packets || []).filter(p => p.t >= cut && ($('digibeac').checked || !p.own)); }
function digiWhat(p) {
  if (p.kind === 'msg') return `<span class="kind msg">MSG</span>to <b>${esc(p.to)}</b>: ${esc(p.text)}`;
  if (p.kind === 'pos') return `<span class="kind pos">POS</span>${esc(p.grid)}${p.km != null ? ' · ' + esc(p.km) + ' km' : ''}${p.object ? ' · object ' + esc(p.object) : ''}${p.text ? ' · ' + esc(p.text) : ''}`;
  if (p.kind === 'status') return `<span class="kind">STATUS</span>${esc(p.text)}`;
  if (p.kind === 'ack') return `<span class="kind">ACK</span>to ${esc(p.to)}`;
  return esc(p.text || '');
}
function renderDigi() {
  if (!DG) return;
  [...$('digiseg').children].forEach(b => b.classList.toggle('on', +b.dataset.d === DGD));
  const P = digiPk(), users = new Set(P.filter(p => !p.own).map(p => p.src)), sats = new Set(P.map(p => p.sat || p.norad));
  const span = DGD === 1 ? '24 h' : DGD + ' days';
  $('diginote').textContent = P.length ? `${users.size} station${users.size === 1 ? '' : 's'} via ${sats.size} satellite${sats.size === 1 ? '' : 's'} · last ${span}` : `nothing heard in the last ${span}`;
  if (!$('f_digi').open) return;
  $('digilist').innerHTML = P.length ? '<table><thead><tr><th>Time</th><th>Satellite</th><th>From</th><th>Path</th><th>Heard</th></tr></thead><tbody>'
    + P.slice(0, 400).map((p, i) => `<tr data-k="${i}" class="${p.own ? 'own' : ''}"><td class="t">${esc(fmtT(p.t * 1000))}</td><td>${esc(p.sat || '#' + p.norad)}</td>`
      + `<td class="call"><a href="https://aprs.fi/#!call=a%2F${encodeURIComponent(p.src)}" target="_blank" rel="noopener">${esc(p.src)}</a>${p.own ? ' <span class="sub small">(satellite)</span>' : ''}</td>`
      + `<td class="path">${esc([p.dst].concat(p.path || []).join(','))}</td><td>${digiWhat(p)}</td></tr>`).join('') + '</tbody></table>'
    : `<span class="empty">No packets in the last ${span}. Schedule passes of a digipeater satellite (ISS APRS 145.825, ERMINAZ-2U 435.900…) on its digipeater transmitter.</span>`;
  digiMap(P);
}
$('digiseg').addEventListener('click', e => { const d = +e.target.dataset.d; if (!d) return; DGD = d; try { localStorage.setItem('dash_digidays', d); } catch (x) {} renderDigi(); });
$('digibeac').addEventListener('change', renderDigi);
$('digilist').addEventListener('click', e => { const tr = e.target.closest('tr[data-k]'); if (!tr || e.target.tagName === 'A') return;
  const p = digiPk()[+tr.dataset.k]; if (MAP && p && p.lat != null) { MAP.setView([p.lat, p.lon], Math.max(MAP.getZoom(), 6)); const m = MARK[p.src]; if (m) m.openPopup(); } });
let LEAFLET = null;
function leaflet() {   // the map library loads only when this card is opened with positions to show
  if (LEAFLET) return LEAFLET;
  LEAFLET = new Promise((res, rej) => {
    const css = document.createElement('link'); css.rel = 'stylesheet'; css.href = 'https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.css';
    css.integrity = 'sha512-Zcn6bjR/8RZbLEpLIeOwNtzREBAJnUKESxces60Mpoj+2okopSAcSUIUOseddDm0cxnGQzxIR7vJgsLZbdLE3w=='; css.crossOrigin = 'anonymous'; document.head.appendChild(css);
    const js = document.createElement('script'); js.src = 'https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.js';
    js.integrity = 'sha512-BwHfrr4c9kmRkLw6iXFdzcdWV/PGkVgiIyIWLLlTSXzWQzxuSg4DiQUCpauz/EWjgk5TYQqX/kvn9pG1NpYfqg=='; js.crossOrigin = 'anonymous';
    js.onload = () => res(window.L); js.onerror = () => { LEAFLET = null; rej(); }; document.head.appendChild(js);
  });
  return LEAFLET;
}
async function digiMap(P) {
  const pos = {}; P.filter(p => p.lat != null).forEach(p => { if (!pos[p.src] || pos[p.src].t < p.t) pos[p.src] = p; });
  const list = Object.values(pos);
  $('digimap').hidden = !list.length; $('digimapnote').hidden = true;
  if (!list.length) return;
  let L; try { L = await leaflet(); } catch (e) { $('digimap').hidden = true; $('digimapnote').hidden = false; $('digimapnote').textContent = 'The map needs internet access in this browser (it loads from cdnjs and OpenStreetMap).'; return; }
  if (!MAP) {
    MAP = L.map('digimap', {worldCopyJump: true});
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {maxZoom: 12, attribution: '&copy; OpenStreetMap contributors'}).addTo(MAP);
    MAPL = L.layerGroup().addTo(MAP);
  }
  MAPL.clearLayers(); MARK = {};
  const acc = getComputedStyle(document.documentElement).getPropertyValue('--acc').trim() || '#ff4a1c', b = [];
  if (DG.me) { L.circleMarker(DG.me, {radius: 7, color: '#fff', weight: 2, fillColor: '#111', fillOpacity: 1}).bindPopup('This station').addTo(MAPL); b.push(DG.me); }
  list.forEach(p => { const m = L.circleMarker([p.lat, p.lon], {radius: 6, color: p.own ? '#888' : acc, weight: 2, fillOpacity: .6})
    .bindPopup(`<b>${esc(p.src)}</b> via ${esc(p.sat || '')}<br>${esc(fmtT(p.t * 1000))}<br>${esc(p.grid)}${p.km != null ? ' · ' + esc(p.km) + ' km' : ''}${p.text ? '<br>' + esc(p.text) : ''}`).addTo(MAPL);
    MARK[p.src] = m; b.push([p.lat, p.lon]); });
  setTimeout(() => { MAP.invalidateSize(); if (b.length > 1) MAP.fitBounds(b, {padding: [24, 24], maxZoom: 7}); else MAP.setView(b[0], 5); }, 50);
}
// ---------- last pass waterfall (the picture the grader kept) ----------
const obsUrl = g => g.url || ('https://network.satnogs.org/observations/' + g.obs_id + '/');
let WFK = new Set(), WFsel = null, WFshown = null, WFG = null;
function showWF(G) {
  WFG = G;
  if (G === null) { WFshown = null; $('wf').className = 'empty'; $('wf').textContent = 'Needs the station-side grader: it keeps a copy of each waterfall.'; return; }
  const list = (G || []).filter(x => WFK.has(+x.obs_id));       // passes with a kept picture, newest first
  let n = WFsel ? list.findIndex(x => +x.obs_id === WFsel) : 0;
  if (n < 0) { WFsel = null; n = 0; }
  const g = list[n];
  if (!g) { WFshown = null; $('wf').className = 'empty'; $('wf').textContent = 'The waterfall of the next graded pass will show here. The grader keeps the last 10.'; return; }
  const key = [g.obs_id, g.sat, g.verdict, g.packets.length, n, list.length].join('|');
  if (key === WFshown) return;
  WFshown = key; $('wf').className = '';
  const latest = +g.obs_id === +(G[0] || {}).obs_id;
  $('wf').innerHTML = `<div id="wfbox" tabindex="0" title="Click to open the full waterfall. Left/right arrow keys: older/newer"><canvas id="wfc"></canvas></div>
    <div class="wfcap"><button type="button" class="mini" id="wfold" ${n >= list.length - 1 ? 'disabled' : ''} title="Older pass">&#8249; Older</button>
    <span style="flex:1;text-align:center"><b>${esc(g.sat || '#' + g.obs_id)}</b> <span class="sub">${g.sat ? '#' + esc(g.obs_id) + ' · ' : ''}${esc(fmtT(g.start || g.graded_at))}</span>
    · <span class="${vcls(g.verdict)}">${esc(vtxt(g.verdict))}</span> <span class="sub">(${n + 1} of ${list.length}${latest ? ', latest' : ''})</span></span>
    <button type="button" class="mini" id="wfnew" ${n <= 0 ? 'disabled' : ''} title="Newer pass">Newer &#8250;</button></div>
    <div class="sub small">Time runs upward (start at the bottom). The satellite's signal is near the centre line${g.packets.length ? '; green marks: packets the grader found' : ''}.
    <a href="${esc(obsUrl(g))}" target="_blank" rel="noopener" title="Opens this observation on SatNOGS Network, where you grade it (With / Without signal)"><b>Grade on SatNOGS &#8599;</b></a></div>`;
  const go = k => { const t = list[n + k]; if (!t) return; WFsel = k === -n ? null : +t.obs_id; WFshown = null; showWF(WFG); $('wfbox').focus(); };
  $('wfold').onclick = () => go(1); $('wfnew').onclick = () => go(-1);
  $('wfbox').onkeydown = e => { if (e.key === 'ArrowLeft') { e.preventDefault(); go(1); } else if (e.key === 'ArrowRight') { e.preventDefault(); go(-1); } };
  $('wfbox').onclick = () => window.open('/waterfall/' + g.obs_id + '.png', '_blank', 'noopener');
  const img = new Image();
  img.onload = () => { WFimg = {img, g}; drawWF(); };
  img.onerror = () => { $('wf').className = 'empty'; $('wf').textContent = 'Couldn\'t load the waterfall picture.'; WFshown = null; };
  img.src = '/waterfall/' + g.obs_id + '.png';
}
let WFimg = null;
function drawWF() {
  const c = $('wfc'); if (!c || !WFimg) return;
  const {img, g} = WFimg, box = $('wfbox'), dpr = window.devicePixelRatio || 1;
  // hidden (another tab showing): its box has no size, and a picture drawn now would come out
  // 50 x 50 and look blurry once shown. Draw it when the box is visible again (see showTab, resize).
  if (!box || box.clientWidth < 20 || box.clientHeight < 20) { drawWF.pending = true; return; }
  drawWF.pending = false;
  const W = Math.max(50, Math.round(box.clientWidth * dpr)), H = Math.max(50, Math.round(box.clientHeight * dpr));
  c.width = W; c.height = H;
  // plot area of a SatNOGS waterfall picture (832 x 1603: x 75-677, y 10-1590), scaled if the size differs
  const sx = img.naturalWidth / 832, sy = img.naturalHeight / 1603;
  let x0 = Math.round(75 * sx), x1 = Math.round(677 * sx), y0 = Math.round(10 * sy), y1 = Math.round(1590 * sy);
  const src = document.createElement('canvas'); src.width = img.naturalWidth; src.height = img.naturalHeight;
  const sc = src.getContext('2d', {willReadFrequently: true}); sc.drawImage(img, 0, 0);
  // some pictures' plot ends a little short of those lines: trim any white border left inside
  const isW = p => p[0] > 235 && p[1] > 235 && p[2] > 235;
  const rowW = y => { const p = sc.getImageData(x0, y, x1 - x0, 1).data; let n = 0; for (let i = 0; i < p.length; i += 4) n += isW(p.subarray(i, i + 3)); return n * 4 > p.length / 2; };
  const colW = x => { const p = sc.getImageData(x, y0, 1, y1 - y0).data; let n = 0; for (let i = 0; i < p.length; i += 4) n += isW(p.subarray(i, i + 3)); return n * 4 > p.length / 2; };
  while (y1 - y0 > 100 && rowW(y1 - 1)) y1--;
  while (y1 - y0 > 100 && rowW(y0)) y0++;
  while (x1 - x0 > 100 && colW(x1 - 1)) x1--;
  while (x1 - x0 > 100 && colW(x0)) x0++;
  const d = sc.getImageData(x0, y0, x1 - x0, y1 - y0).data, PW = x1 - x0, PH = y1 - y0;
  // smooth each row a little (3 pixels across) so wide packets stand out of the speckle, then
  // squeeze the pass into the box: each output pixel is the average of its group of rows, unless
  // the group holds something much brighter than the noise (a packet or CW line), which is kept,
  // so short bursts don't vanish and the background doesn't get brighter
  const sm = new Float32Array(PW * PH * 3);
  for (let r = 0; r < PH; r++) for (let x = 0; x < PW; x++) for (let ch = 0; ch < 3; ch++) {
    const k = (r * PW + x) * 4 + ch; let t = d[k], n = 1;
    if (x > 0) { t += d[k - 4]; n++; } if (x < PW - 1) { t += d[k + 4]; n++; }
    sm[(r * PW + x) * 3 + ch] = t / n;
  }
  const N = W * H, avg = new Float32Array(N * 3), mx = new Int32Array(N), jump = new Float32Array(N);
  for (let y = 0; y < H; y++) {
    const ra = Math.floor(y * PH / H), rb = Math.max(ra + 1, Math.floor((y + 1) * PH / H));
    for (let x = 0; x < W; x++) {
      const px = Math.min(PW - 1, Math.floor(x * PW / W));
      let best = -1, bk = 0, r0 = 0, g0 = 0, b0 = 0, lsum = 0;
      for (let r = ra; r < rb; r++) { const k = (r * PW + px) * 3, l = 3 * sm[k] + 6 * sm[k + 1] + sm[k + 2];
        r0 += sm[k]; g0 += sm[k + 1]; b0 += sm[k + 2]; lsum += l; if (l > best) { best = l; bk = k; } }
      const n = rb - ra, i = y * W + x;
      avg[i * 3] = r0 / n; avg[i * 3 + 1] = g0 / n; avg[i * 3 + 2] = b0 / n; mx[i] = bk; jump[i] = best - lsum / n;
    }
  }
  const sorted = Float32Array.from(jump).sort(), med = sorted[N >> 1];
  const mad = Float32Array.from(jump, v => Math.abs(v - med)).sort()[N >> 1] || 1, lim = med + 4 * 1.4826 * mad;
  const ctx = c.getContext('2d'), out = ctx.createImageData(W, H), o = out.data;
  for (let i = 0; i < N; i++) {
    const q = i * 4;
    if (jump[i] > lim) { const k = mx[i]; o[q] = sm[k]; o[q + 1] = sm[k + 1]; o[q + 2] = sm[k + 2]; }
    else { o[q] = avg[i * 3]; o[q + 1] = avg[i * 3 + 1]; o[q + 2] = avg[i * 3 + 2]; }
    o[q + 3] = 255;
  }
  ctx.putImageData(out, 0, 0);
  ctx.fillStyle = 'rgba(255,255,255,.55)';
  ctx.fillRect(Math.round(W / 2), 0, Math.max(1, dpr), 6 * dpr); ctx.fillRect(Math.round(W / 2), H - 6 * dpr, Math.max(1, dpr), 6 * dpr);
  ctx.fillStyle = '#5fd38d';
  ;(g.packets || []).forEach(f => { const y = Math.round(H * ((1590 - f * 1580) * sy - y0) / (y1 - y0));  /* grader positions use rows 10-1590 */ ctx.fillRect(0, y - dpr, 7 * dpr, 2 * dpr); ctx.fillRect(W - 7 * dpr, y - dpr, 7 * dpr, 2 * dpr); });
}
window.addEventListener('resize', () => { clearTimeout(drawWF.t); drawWF.t = setTimeout(drawWF, 150); });
$('history').addEventListener('click', e => { const id = e.target.dataset.wf; if (!id) return;
  WFsel = +id === +((WFG || [])[0] || {}).obs_id ? null : +id; WFshown = null; showTab('dash'); showWF(WFG); $('wf').scrollIntoView({behavior: 'smooth', block: 'center'}); });
async function load() {
  try { const r = await fetch('/api/status', {cache: 'no-store'}); data = await r.json(); render(); renderUsage(); }
  catch (e) { $('upd').textContent = 'Can\'t reach the station page server'; }
}
$('refresh').addEventListener('click', load);
// the header stays at the top; once the page is scrolled it shrinks to save room (on a phone, to the tabs)
{ let was = null; const onScroll = () => { const sc = window.scrollY > 30; if (sc !== was) { document.body.classList.toggle('scrolled', sc); was = sc; } };
  window.addEventListener('scroll', onScroll, {passive: true}); onScroll(); }
// colours: Auto follows the device's Light/Dark setting; Dark or Light is remembered per browser
function themeShow() { const t = document.documentElement.dataset.theme || 'auto'; $('theme').textContent = {auto: '◐ Auto', dark: '● Dark', light: '○ Light'}[t];
  const m = document.querySelectorAll('meta[name=theme-color]'); if (t !== 'auto') m.forEach(x => x.content = t === 'dark' ? '#120d0b' : '#f6f4f1'); }
$('theme').addEventListener('click', () => { const order = ['auto', 'dark', 'light'], cur = document.documentElement.dataset.theme || 'auto', nx = order[(order.indexOf(cur) + 1) % 3];
  if (nx === 'auto') delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = nx;
  try { localStorage.setItem('dash_theme', nx); } catch (e) {} themeShow(); if (MAP) MAP.invalidateSize(); });
themeShow();

// ---------- settings ----------
// The page's own yes/no box. Browser confirm() pop-ups can be switched off ("don't let this page
// create more dialogs", or inside a frame), and then silently answer Cancel.
function ask(msg, ok) {
  return new Promise(res => {
    const d = $('askdlg');
    if (!d || typeof d.showModal !== 'function') return res(window.confirm(msg));
    $('askmsg').textContent = msg; $('askok').textContent = ok || 'OK';
    const done = v => { $('askok').onclick = $('askno').onclick = d.oncancel = null; if (d.open) d.close(); res(v); };
    $('askok').onclick = () => done(true); $('askno').onclick = () => done(false);
    d.oncancel = e => { e.preventDefault(); done(false); };
    d.showModal(); $('askok').focus();
  });
}
const post = (u, b) => fetch(u, {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Dash': '1'}, body: JSON.stringify(b || {})}).then(async r => ({ok: r.ok, status: r.status, j: await r.json().catch(() => ({}))}));
const PAT = {int: /^\d{1,6}$/, num: /^-?\d+(\.\d+)?$/, rate: /^\d+(\.\d+)?([eE]\d+)?$/, token: /^[0-9a-fA-F]{40}$/, device: /^[A-Za-z0-9_=,.:\/ -]{1,120}$/, word: /^[A-Za-z0-9_. -]{1,40}$/, rotmodel: /^(ROT_MODEL_[A-Z0-9_]+|\d{1,6})$/, baud: /^(1200|2400|4800|9600|19200|38400|57600|115200)$/, rotstep: /^([2-9]|10)$/, port: /^[A-Za-z0-9_.:\/-]{1,120}$/, opts: /^[A-Za-z0-9_.:\/= -]{1,200}$/, image: /^librespace\/satnogs-client:[A-Za-z0-9][A-Za-z0-9._-]{0,60}$/};
const PRESETS = [['', 'SDR presets…'], ['rtl', 'RTL-SDR', 'driver=rtlsdr', '2.048e6', 'RX', '42'], ['rtl3', 'RTL-SDR on a Pi 3', 'driver=rtlsdr', '1.024e6', 'RX', '42'], ['airspyr2', 'Airspy R2', 'driver=airspy', '2.5e6', '', '43'], ['airspymini', 'Airspy Mini', 'driver=airspy', '3e6', '', '43'], ['lime', 'LimeSDR Mini', 'driver=lime', '2.048e6', 'LNAW', '20'], ['pluto', 'PlutoSDR', 'driver=plutosdr', '2e6', 'A_BALANCED', '50'], ['sdrplay', 'SDRplay', 'driver=sdrplay', '2e6', 'Tuner 1 50 ohm', '34'], ['usrp', 'USRP B200/B210', 'driver=uhd', '2e6', 'RX2', '50']];
let S = null, applyTimer = null;
function setPane(name) {
  document.querySelectorAll('#setnav button').forEach(b => b.classList.toggle('on', b.dataset.pane === name));
  document.querySelectorAll('.setpane').forEach(p => { p.hidden = !p.dataset.pane.split(' ').includes(name); });   // the Review/Apply bar shows on Station and Rotator
  try { localStorage.setItem('set_pane', name); } catch (e) {}
}
document.querySelectorAll('#setnav button').forEach(b => b.addEventListener('click', () => setPane(b.dataset.pane)));
try { setPane(localStorage.getItem('set_pane') || 'station'); } catch (e) { setPane('station'); }
async function openSstvLog() {
  const r = await fetch('/api/sstv', {cache: 'no-store'}).catch(() => null);
  if (!r || !r.ok) { $('sv_log').textContent = ''; return; }
  SV = await r.json(); svLog();
}
function showTab(name) {
  [['dash', 'tab_dash', 'dash'], ['res', 'tab_res', 'res'], ['sched', 'tab_sched', 'sched'], ['set', 'tab_set', 'settings']].forEach(([n, b, sec]) => {
    $(b).classList.toggle('on', n === name); $(sec).hidden = n !== name; });
  $('refresh').hidden = name !== 'dash' && name !== 'res';
  try { if (name === 'dash' || name === 'res') localStorage.setItem('dash_tab', name); } catch (e) {}
  if (name === 'res') { loadTlm(); if ($('f_digi').open) renderDigi(); openSstvLog(); }
  if (name === 'dash' && drawWF.pending) setTimeout(drawWF, 0);
  if (name === 'set') openSettings();
  if (name === 'sched') openSched();
}
$('tab_dash').addEventListener('click', () => showTab('dash'));
$('tab_sched').addEventListener('click', () => showTab('sched'));
$('tab_res').addEventListener('click', () => showTab('res'));
try { if (localStorage.getItem('dash_tab') === 'res') showTab('res'); } catch (e) {}
$('tab_set').addEventListener('click', () => showTab('set'));
async function openSettings() {
  const r = await fetch('/api/settings', {cache: 'no-store'});
  if (r.status === 401) { $('login').hidden = false; $('editor').hidden = true; $('lp').focus(); return; }
  S = await r.json(); $('login').hidden = true; $('editor').hidden = false;
  const who = await (await fetch('/api/session')).json(); $('who').textContent = who.user || '';
  drawFields(); $('diff').hidden = true; $('emsg').textContent = '';
  openMqtt(); openSstv(); openMeteor(); openRotor(); openWifi(); openDigi(); openTlm(); openCount(); openShare(); openKit(); openWatchdog();
  if (S.apply && (S.apply.running || S.apply.started)) showApply(S.apply);
  $('undo').disabled = !S.backups.length; $('undo').title = S.backups.length ? 'Restore the settings from before the last change' : 'Nothing to undo yet';
}
$('loginf').addEventListener('submit', async e => {
  e.preventDefault(); $('lmsg').textContent = '';
  const r = await post('/api/login', {user: $('lu').value.trim(), password: $('lp').value});
  $('lp').value = '';
  if (r.ok) { const back = afterLogin; afterLogin = null; if (back) showTab(back); else openSettings(); } else $('lmsg').textContent = r.j.error || 'Login failed';
});
$('logout').addEventListener('click', async () => { await post('/api/logout'); openSettings(); });

// ---------- grade publishing (MQTT) ----------
let MQ = null;
async function openMqtt() {
  const r = await fetch('/api/mqtt', {cache: 'no-store'});
  if (!r.ok) return;
  MQ = await r.json();
  $('mq_none').hidden = MQ.installed; $('mq_form').hidden = !MQ.installed;
  if (!MQ.installed) return;
  $('mq_on').checked = MQ.enabled; $('mq_host').value = MQ.host; $('mq_port').value = MQ.port;
  $('mq_topic').value = MQ.topic; $('mq_user').value = MQ.user; $('mq_pass').value = ''; $('mq_clear').checked = false;
  $('mq_pwhint').textContent = MQ.pass_set ? 'saved; leave blank to keep it' : 'none saved';
  $('mq_clearbox').hidden = !MQ.pass_set;
  $('mq_client').textContent = MQ.have_client ? '' : 'mosquitto-clients isn\'t installed yet; turning MQTT on or sending a test installs it (about a minute on a Pi 3).';
  $('mq_undo').disabled = !MQ.backups.length;
  mqState(); mqErr({});
}
function mqState() { ['mq_host', 'mq_port', 'mq_topic', 'mq_user', 'mq_pass'].forEach(i => $(i).disabled = !$('mq_on').checked); $('mq_test').disabled = !$('mq_on').checked; }
function mqErr(f) { ['host', 'port', 'topic', 'user', 'password'].forEach(k => { $('mqe_' + k).textContent = f[k] || ''; const i = $(k === 'password' ? 'mq_pass' : 'mq_' + k); if (i) i.classList.toggle('err', !!f[k]); }); }
function mqBody() { return {enabled: $('mq_on').checked, host: $('mq_host').value.trim(), port: $('mq_port').value.trim(), topic: $('mq_topic').value.trim(), user: $('mq_user').value.trim(), password: $('mq_pass').value, clear_pass: $('mq_clear').checked}; }
async function mqSend(url, busy) {
  const btns = ['mq_save', 'mq_test', 'mq_undo'].map($); btns.forEach(b => b.disabled = true);
  $('mq_msg').className = 'small sub'; $('mq_msg').textContent = busy;
  const r = await post(url, url.endsWith('undo') ? {} : mqBody());
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  mqErr(r.j.fields || {});
  $('mq_msg').className = 'small ' + (r.ok ? 'ok' : 'bad'); $('mq_msg').textContent = r.j.msg || r.j.error || (r.ok ? 'Done.' : 'Failed.');
  btns.forEach(b => b.disabled = false); mqState();
  if (r.ok && !url.endsWith('test')) { const m = $('mq_msg').textContent, c = $('mq_msg').className; await openMqtt(); $('mq_msg').textContent = m; $('mq_msg').className = c; load(); }
}
$('mq_on').addEventListener('change', mqState);
$('mq_save').addEventListener('click', () => mqSend('/api/mqtt', 'Saving…'));
$('mq_test').addEventListener('click', () => mqSend('/api/mqtt/test', 'Sending a test message…'));
$('mq_undo').addEventListener('click', async () => { if (await ask('Put back the MQTT settings from before the last change?')) mqSend('/api/mqtt/undo', 'Restoring…'); });
$('mq_copy').addEventListener('click', () => navigator.clipboard && navigator.clipboard.writeText($('mq_cmd').textContent));
// ---------- SSTV pictures ----------
let SV = null;
async function openSstv() {
  const r = await fetch('/api/sstv', {cache: 'no-store'}); if (!r.ok) return;
  SV = await r.json();
  const why = !SV.grader ? 'Needs the station-side grader, which runs the decoder after each pass. Install it with the install.sh line shown under Grade publishing.'
    : !SV.decoder ? 'The SSTV decoder (kit_sstv.py) isn\'t on this station yet: re-run install.sh to add it.' : '';
  $('sv_none').hidden = !why; $('sv_none').textContent = why; $('sv_form').hidden = !SV.grader;
  $('sv_on').checked = SV.on; $('sv_up').checked = SV.upload; svTags(); svLog();
}
function svName(n) { return (SV.names && SV.names[n]) || ('#' + n); }
function svTags() { $('sv_tags').innerHTML = SV.sats.map((n, i) => `<span class="tag" title="NORAD ${esc(n)}">${esc(svName(n))}<button type="button" data-unsv="${i}" title="Remove">&times;</button></span>`).join(''); }
function svLog() {
  const L = SV.log || [];
  $('svlognote').textContent = L.length ? `last ${L.length}` : ''; $('sv_log').innerHTML = L.length ? '<ul>' + L.map(e => `<li>${esc(new Date(e.at * 1000).toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'}))} · <a href="https://network.satnogs.org/observations/${esc(e.obs)}/" target="_blank" rel="noopener">#${esc(e.obs)}</a> ${esc(svName(e.norad))}: ${esc(e.note || '')}${(e.pictures || []).length ? ' (' + esc(e.pictures.map(p => p.mode).join(', ')) + ')' : ''}</li>`).join('') + '</ul>'
    : (SV.on ? 'No SSTV passes checked yet.' : '');
}
$('sv_tags').addEventListener('click', e => { const i = e.target.dataset.unsv; if (i === undefined) return; SV.sats.splice(+i, 1); svTags(); });
$('sv_add').addEventListener('keydown', e => {
  if (e.key !== 'Enter' && e.key !== ',') return; e.preventDefault();
  const n = parseInt($('sv_add').value, 10); if (n > 0 && !SV.sats.includes(n)) { SV.sats.push(n); svTags(); } $('sv_add').value = '';
});
$('sv_add').addEventListener('blur', () => { const n = parseInt($('sv_add').value, 10); if (n > 0 && !SV.sats.includes(n)) { SV.sats.push(n); svTags(); } $('sv_add').value = ''; });
$('sv_reset').addEventListener('click', () => { SV.sats = SV.default.slice(); svTags(); $('sv_msg').className = 'small sub'; $('sv_msg').textContent = 'Default list back: click Save.'; });
$('sv_save').addEventListener('click', async () => {
  $('sv_msg').className = 'small sub'; $('sv_msg').textContent = 'Saving…';
  const r = await post('/api/sstv', {on: $('sv_on').checked, upload: $('sv_up').checked, sats: SV.sats});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('sv_msg').className = 'small ' + (r.ok ? 'ok' : 'bad'); $('sv_msg').textContent = r.j.msg || r.j.error || '';
  if (r.ok) { const m = $('sv_msg').textContent; await openSstv(); $('sv_msg').textContent = m; $('sv_msg').className = 'small ok'; }
});
// ---------- Wi-Fi: scan and choose (2026.48) ----------
let WF = null, WF_PICK = null, wfTimer = null;
function wfBars(sig) { return sig >= 70 ? '▂▄▆█' : sig >= 50 ? '▂▄▆<span class="sub">█</span>' : sig >= 30 ? '▂▄<span class="sub">▆█</span>' : '▂<span class="sub">▄▆█</span>'; }
function wfJob(j) {
  if (!j) return '';
  const cls = {ok: 'ok', rolledback: 'warn', failed: 'bad'}[j.state] || 'sub';
  return `<span class="${cls}">${esc(j.ssid ? j.ssid + ': ' : '')}${esc(j.msg || j.state)}</span>`;
}
async function openWifi() {
  const r = await fetch('/api/wifi', {cache: 'no-store'}).catch(() => null);
  if (!r || !r.ok) return;
  const d = await r.json();
  $('wf_card').hidden = !d.nm && !(d.now && d.now.iface);
  const w = d.now;
  $('wf_now').innerHTML = (w && w.wired ? 'Connected by cable (' + esc(w.wired) + ').' : w && w.ok ? `On Wi-Fi${w.band ? ', ' + esc(w.band) : ''}${w.dbm != null ? ', ' + w.dbm + ' dBm' : ''}.` : 'Not connected to Wi-Fi.')
    + (d.job && Date.now() / 1000 - d.job.at < 3600 ? ' ' + wfJob(d.job) : '')
    + (d.nm ? '' : ' <span class="sub">This Pi doesn\'t use NetworkManager, so Wi-Fi can\'t be changed here.</span>');
  $('wf_scan').hidden = !d.nm;
  clearTimeout(wfTimer);
  if (d.job && ['trying', 'rollback'].includes(d.job.state)) wfTimer = setTimeout(openWifi, 4000);
}
$('wf_scan').addEventListener('click', async () => {
  $('wf_msg').className = 'small sub'; $('wf_msg').textContent = 'Scanning (about 10 seconds)…';
  const r = await fetch('/api/wifi?scan=1', {cache: 'no-store'});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  WF = await r.json();
  if (WF.error) { $('wf_msg').className = 'small bad'; $('wf_msg').textContent = WF.error; return; }
  $('wf_msg').textContent = WF.networks.length ? '' : 'No networks heard.';
  $('wf_list').innerHTML = WF.networks.map((n, i) => `<button type="button" data-wf="${i}" class="${n.in_use ? 'on' : ''}"><span><b>${esc(n.ssid)}</b> <span class="sub small">${esc(n.bands.join(' + '))}${n.security === 'open' ? ' · open' : ''}${n.in_use ? ' · in use' + (WF.band_pin ? ' (' + (WF.band_pin === 'bg' ? '2.4 GHz only' : '5 GHz only') + ')' : '') : n.saved ? ' · saved' : ''}${n.enterprise ? ' · enterprise' : ''}</span></span><span class="sig" title="${n.signal}%">${wfBars(n.signal)} ${n.signal}%</span></button>`).join('');
});
$('wf_list').addEventListener('click', e => {
  const b = e.target.closest('[data-wf]'); if (!b) return;
  const n = WF.networks[+b.dataset.wf]; WF_PICK = n;
  $('wf_pick').hidden = false; $('wf_ssid').textContent = n.ssid;
  $('wf_info').textContent = `${n.signal}% · ${n.bands.join(' + ')} · ${n.security}` + (n.in_use ? ' · in use now: change its band here' : n.saved ? ' · saved: no password needed' : '');
  $('wf_pwbox').hidden = n.security === 'open' || n.saved || n.in_use; $('wf_pw').value = '';
  $('wf_band').value = n.in_use ? (WF.band_pin || '') : '';
  $('wf_go').textContent = n.in_use ? 'Save band' : 'Connect';
});
$('wf_cancel').addEventListener('click', () => { $('wf_pick').hidden = true; WF_PICK = null; });
$('wf_go').addEventListener('click', async () => {
  const n = WF_PICK; if (!n) return;
  if (!(await ask(n.in_use ? `Reconnect ${n.ssid} with the band set to "${$('wf_band').selectedOptions[0].text}"? The dashboard drops off for a few seconds.` : `Switch this Pi to ${n.ssid}? If it gets a different address, open the dashboard there. If it can't get online, it goes back to the current network within about 2 minutes.`, n.in_use ? 'Save band' : 'Connect'))) return;
  $('wf_msg').className = 'small sub'; $('wf_msg').textContent = 'Starting…';
  const r = await post('/api/wifi', {ssid: n.ssid, security: n.security, band: $('wf_band').value, password: $('wf_pw').value || null});
  $('wf_pw').value = '';
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('wf_msg').className = 'small ' + (r.ok ? 'ok' : 'bad'); $('wf_msg').textContent = r.j.msg || r.j.error || '';
  if (r.ok) { $('wf_pick').hidden = true; setTimeout(openWifi, 3000); }
});
// ---------- Meteor weather pictures ----------
let MT = null, mtTimer = null;
async function openMeteor() {
  const r = await fetch('/api/meteor', {cache: 'no-store'}); if (!r.ok) return;
  MT = await r.json();
  const why = !MT.grader ? 'Needs the station-side grader, which records and decodes the passes. Install it with the install.sh line shown under Grade publishing.' : '';
  $('mt_none').hidden = !why; $('mt_none').textContent = why; $('mt_form').hidden = !MT.grader;
  if (!mtTimer) { $('mt_on').checked = MT.on; $('mt_up').checked = MT.upload; }
  const missing = MT.sats.filter(n => !MT.in_prio.includes(n));
  $('mt_prio_l').hidden = !missing.length; if (!missing.length) $('mt_prio').checked = false;
  const I = MT.install || {}, st = [];
  if (I.state === 'busy') st.push(['sub', I.msg || 'Installing SatDump…']);
  else if (I.state === 'failed') st.push(['bad', 'SatDump install failed: ' + I.msg]);
  if (MT.satdump) st.push(['ok', 'SatDump ' + MT.satdump + ' installed']);
  else if (MT.on && I.state !== 'busy') st.push(['warn', 'SatDump isn\'t installed yet: Save again to retry.']);
  if (MT.on) {
    if (MT.applying) st.push(['sub', 'Applying the settings…']);
    else if (MT.hooks === 'ours' && MT.hooks_live) st.push(['ok', 'Recorder hooked into the SatNOGS client']);
    else if (MT.hooks === 'ours') st.push(['warn', 'The SatNOGS client hasn\'t picked up the before-pass script yet (check Settings > Apply output).']);
    if (!MT.recorder) st.push(['warn', 'The recorder (kit_meteor.py) appears when the grader restarts: run Update now if it doesn\'t.']);
  }
  $('mt_state').innerHTML = st.map(([c, t]) => `<span class="${c}">${esc(t)}</span>`).join(' · ');
  const L = MT.log || [];
  $('mt_log').innerHTML = L.length ? 'Recent passes:<ul>' + L.map(e => `<li>${esc(new Date(e.at * 1000).toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'}))} · <a href="https://network.satnogs.org/observations/${esc(e.obs)}/" target="_blank" rel="noopener">#${esc(e.obs)}</a> ${esc((MT.names || {})[e.norad] || e.norad || '')}: ${esc(e.note || '')}${(e.pictures || []).length ? ' — ' + esc(e.pictures.map(p => p.what).join(', ')) : ''}</li>`).join('') + '</ul>'
    : (MT.on ? 'No Meteor passes recorded yet.' : '');
  clearTimeout(mtTimer); mtTimer = null;
  if (I.state === 'busy' || MT.applying || (MT.on && MT.hooks === 'ours' && !MT.hooks_live)) mtTimer = setTimeout(openMeteor, 5000);
}
$('mt_save').addEventListener('click', async () => {
  $('mt_msg').className = 'small sub'; $('mt_msg').textContent = 'Saving…';
  const r = await post('/api/meteor', {on: $('mt_on').checked, upload: $('mt_up').checked, add_prio: $('mt_prio').checked});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('mt_msg').className = 'small ' + (r.ok ? 'ok' : 'bad'); $('mt_msg').textContent = r.j.msg || r.j.error || '';
  if (r.ok) { clearTimeout(mtTimer); mtTimer = null; openMeteor(); }
});
// ---------- digipeater traffic settings ----------
async function openDigi() {
  const r = await fetch('/api/digi/config', {cache: 'no-store'}); if (!r.ok) return;
  const c = await r.json();
  $('dg_none').hidden = c.grader; $('dg_none').textContent = c.grader ? '' : 'Without the station-side grader only passes from SatNOGS (the last week) are shown; the grader keeps every pass\'s frames.';
  $('dg_on').checked = c.on; $('dg_mqtt').checked = c.mqtt; $('dg_topic').value = c.topic; $('dg_topic').placeholder = c.default_topic;
  $('dg_mqhint').textContent = c.mqtt_host ? `(broker ${c.mqtt_host}, set under Grade publishing)` : '(set up the broker under Grade publishing first)';
}
$('dg_save').addEventListener('click', async () => {
  $('dg_msg').className = 'small sub'; $('dg_msg').textContent = 'Saving…';
  const r = await post('/api/digi/config', {on: $('dg_on').checked, mqtt: $('dg_mqtt').checked, topic: $('dg_topic').value.trim()});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('dg_msg').className = 'small ' + (r.ok ? 'ok' : 'bad'); $('dg_msg').textContent = r.j.msg || r.j.error || '';
  if (r.ok) loadDigi();
});
// ---------- telemetry from space ----------
let TL = null;
async function loadTlm() {
  const r = await fetch('/api/telemetry', {cache: 'no-store'}); if (!r.ok) return;
  TL = await r.json(); renderTlm();
}
function tlmSpark(h) {
  if (!h || h.length < 3) return '';
  const v = h.map(x => x[1]), W = 220, H = 38, t0 = h[0][0], t1 = h[h.length - 1][0] || t0 + 1;
  // never stretch a tiny wobble to the full height: the line covers at least ~2% of the value (or 1 unit near zero)
  let lo = Math.min(...v), hi = Math.max(...v);
  const span = Math.max(hi - lo, Math.abs((hi + lo) / 2) * 0.04, 1), mid = (hi + lo) / 2;
  lo = Math.min(lo, mid - span / 2); hi = Math.max(hi, mid + span / 2);
  const pts = h.map(([t, y]) => `${((t - t0) / (t1 - t0 || 1) * W).toFixed(1)},${(H - 3 - (hi === lo ? .5 : (y - lo) / (hi - lo)) * (H - 6)).toFixed(1)}`).join(' ');
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}"><polyline points="${pts}" fill="none" stroke="var(--acc)" stroke-width="1.6"/></svg>`;
}
// a field called time / epoch holding a Unix time is shown as a date as well (the satellite's own clock)
function tlmVal(k, v) {
  if (typeof v === 'number' && /(^|_)(time|epoch|timestamp|unix)(_|$)/i.test(k)) {
    const ms = v > 1e12 && v < 3e12 ? v : v > 1e9 && v < 3e9 ? v * 1000 : null;
    if (ms) return v + '  (' + new Date(ms).toLocaleString([], {year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'}) + ')';
  }
  return String(v);
}
function renderTlm() {
  const box = $('tlm'), d = TL;
  $('f_tlm').hidden = !d || (!d.on && !d.sats.length);
  if (!d || $('f_tlm').hidden) return;
  const nh = d.sats.filter(s => s.hidden).length, shown = d.sats.filter(s => !s.hidden);
  $('tlmnote').textContent = (shown.length ? `${shown.length} satellite${shown.length > 1 ? 's' : ''}` : '') + (nh ? ` · ${nh} hidden (Settings → Decoders)` : '') + (d.at ? ' · checked ' + new Date(d.at * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'}) : '');
  if (!d.installed) { box.className = 'empty'; box.textContent = d.inst && d.inst.state === 'failed' ? 'The SatNOGS decoders couldn\'t be installed: ' + d.inst.msg : 'Installing the SatNOGS decoders… values appear within about 10 minutes.'; return; }
  if (!d.sats.length) { box.className = 'empty'; box.textContent = 'Nothing decoded yet. Values appear after passes of satellites SatNOGS has a decoder for (' + d.decoders + ' of them), for example FrontierSat, CANVAS, KNACKSAT-2 or SPRITE.'; return; }
  box.className = '';
  if (!shown.length) { box.className = 'empty'; box.textContent = 'All satellites are hidden: choose which to show under Settings → Decoders → Telemetry from space.'; return; }
  box.innerHTML = shown.map(s => {
    const when = s.t ? new Date(s.t * 1000).toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'}) : '';
    const tiles = s.hl.map(([label, key, val, unit]) => `<div class="tile" title="${esc(key)}"><div class="sub small">${esc(label)}</div><div class="tv${typeof val === 'string' ? ' txt' : ''}">${esc(String(val))}${unit ? ' <span class="sub">' + esc(unit) + '</span>' : ''}</div>${!unit && typeof val === 'number' ? '<div class="sub small" title="The decoder gives this number without a unit">raw value</div>' : ''}</div>`).join('');
    // the line shows something that changes with sunlight and use: battery first, never uptime or mode
    const sk = s.hl.find(h => !/^(Uptime|Mode)$/.test(h[0]) && s.hist[h[1]] && s.hist[h[1]].length >= 3 && typeof h[2] === 'number');
    const hv = sk ? s.hist[sk[1]].map(x => x[1]) : [];
    const spark = sk ? `<div class="sparkbox"><span class="sub small">${esc(sk[0])} over ${s.hist[sk[1]].length} packets</span>${tlmSpark(s.hist[sk[1]])}<span class="sub small">${esc(String(Math.min(...hv)))} – ${esc(String(Math.max(...hv)))}${sk[3] ? ' ' + esc(sk[3]) : ''}</span></div>` : '';
    const all = Object.entries(s.fields);
    return `<div class="tlmsat"><div class="tlmhead"><b>${esc(s.name || s.norad)}</b> <span class="sub small">last heard ${esc(when)} · ${s.frames} packet${s.frames === 1 ? '' : 's'} decoded · pass <a href="https://network.satnogs.org/observations/${esc(s.obs)}/" target="_blank" rel="noopener">#${esc(s.obs)}</a>${s.sat_id ? ` · <a href="https://db.satnogs.org/satellite/${esc(s.sat_id)}" target="_blank" rel="noopener">SatNOGS DB &#8599;</a>` : ''}${s.dash ? ` · <a href="${esc(s.dash)}" target="_blank" rel="noopener" title="SatNOGS's telemetry dashboard for this satellite: every station's packets, charted">charts &#8599;</a>` : ''}</span></div>
      <div class="tiles">${tiles || '<span class="sub small">No headline values recognised; see all values below.</span>'}</div>${spark}
      <details class="small"><summary>All ${all.length} values</summary><table class="kv">${all.map(([k, v]) => { const c = (s.shown || {})[k];
        return c ? `<tr><td class="sub">${c[0] ? esc(c[0]) + ' <span class="small">(' + esc(k) + ')</span>' : esc(k)}</td><td title="raw ${esc(String(v))}">${c[1] === 'out of range' ? '<span class="warn">out of range</span> <span class="sub">(raw ' + esc(String(v)) + ')</span>' : esc(String(c[1])) + (c[2] ? ' ' + esc(c[2]) : '')}</td></tr>`
                 : `<tr><td class="sub">${esc(k)}</td><td>${esc(tlmVal(k, v))}</td></tr>`; }).join('')}</table></details></div>`;
  }).join('');
}
async function openTlm() {
  const r = await fetch('/api/telemetry', {cache: 'no-store'}); if (!r.ok) return;
  const d = await r.json(); TL = d;
  $('tl_on').checked = d.on;
  $('tl_pick').hidden = !d.sats.length;
  if (!$('tl_list').contains(document.activeElement))
    $('tl_list').innerHTML = d.sats.slice().sort((a, b) => (a.name || '').localeCompare(b.name || '')).map(s =>
      `<label class="chk"><input type="checkbox" data-tn="${s.norad}" ${s.hidden ? '' : 'checked'}> ${esc(s.name || s.norad)} <span class="sub small">${s.frames} packets</span></label>`).join('');
  $('tl_state').textContent = d.installed ? `SatNOGS decoders ${d.ver || ''} installed: ${d.decoders} satellites have one.` + (d.err ? ' Last problem: ' + d.err : '')
    : d.inst && d.inst.state === 'busy' ? d.inst.msg : d.inst && d.inst.state === 'failed' ? 'Install failed: ' + d.inst.msg : 'Not installed yet: switching this on installs them.';
  const rf = d.refetch;
  $('tl_rf').textContent = rf ? rf.msg : ''; $('tl_rf').className = 'small ' + (rf && rf.state === 'failed' ? 'bad' : rf && rf.state === 'ok' ? 'ok' : 'sub');
  $('tl_refetch').disabled = !d.on || !d.installed || (rf && rf.state === 'busy');
  clearTimeout(openTlm.t);
  if (((d.on && !d.installed) || (rf && rf.state === 'busy')) && !$('settings').hidden) openTlm.t = setTimeout(openTlm, 3000);   // follow progress
}
$('tl_refetch').addEventListener('click', async () => {
  $('tl_msg').className = 'small sub'; $('tl_msg').textContent = '';
  const r = await post('/api/telemetry/refetch', {});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  if (!r.ok) { $('tl_msg').className = 'small bad'; $('tl_msg').textContent = r.j.error || ''; }
  setTimeout(openTlm, 800);
});
$('tl_save').addEventListener('click', async () => {
  $('tl_msg').className = 'small sub'; $('tl_msg').textContent = 'Saving…';
  const r = await post('/api/telemetry/config', {on: $('tl_on').checked, hidden: [...document.querySelectorAll('#tl_list input[data-tn]')].filter(x => !x.checked).map(x => +x.dataset.tn)});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('tl_msg').className = 'small ' + (r.ok ? 'ok' : 'bad'); $('tl_msg').textContent = r.j.msg || r.j.error || '';
  if (r.ok) setTimeout(openTlm, 1500);
});
// ---------- shared rotator ----------
let SH = null;
function sharePill(sh) {
  if (!sh) return '';
  const other = sh.linked ? 'station ' + sh.linked : 'the other station';
  const [cls, txt, tip] = {
    free: ['ver', `Rotator: shared with ${sh.linked || 'another station'}`, 'The shared rotator is free: the first pass to start takes it'],
    here: ['online', 'Rotator: in use here', "This station's pass has the shared rotator"],
    other: ['update', `Rotator: in use by ${sh.linked || 'another station'}`, `${other} has the shared rotator; a pass here records with the antenna where that pass points it`],
    down: ['offline', `Rotator: ${sh.linked || 'host'} not answering`, sh.err || "Can't reach the station that has the rotator"],
    trouble: ['offline', 'Rotator: problem', sh.err || "rotctld isn't running"],
  }[sh.state] || ['ver', 'Rotator: shared', ''];
  return ` <span class="net ${cls} sharepill" data-share="1" title="${esc(tip)}">${esc(txt)}</span>`;
}
let SH_EDIT = false;
function shDraw() {
  const m = $('sh_mode').value;
  $('sh_host').hidden = m !== 'host'; $('sh_client').hidden = m !== 'client'; $('sh_linkbox').hidden = m === 'off';
  if (!SH) return;
  const on = SH.mode && SH.mode !== 'off';
  $('sh_form').hidden = on && !SH_EDIT;
  if (!on) { $('sh_status').innerHTML = ''; $('sh_logbox').hidden = true; return; }
  const c = SH.conf || {}, ln = c.linked ? 'station ' + c.linked : 'the other station';
  const who = SH.holder ? (SH.holder_here ? 'this station' : SH.holder) : '';
  const st = [SH.mode === 'host' ? `<b>Sharing</b> this station's rotator with ${esc(ln)} (${esc(SH.address || '')})`
                                 : `<b>Using</b> the rotator of ${esc(ln)} (${esc(c.address || '')})`];
  st.push(SH.holder ? `In use by <b>${esc(who === 'this station' ? 'this station' : ln)}</b> since ${esc(hm(SH.since * 1000))}` : 'Free');
  if (SH.err) st.push(`<span class="bad">${esc(SH.err)}</span>`);
  if ((SH.pending || []).length) st.push('<span class="warn">settings apply after the pass</span>');
  $('sh_status').innerHTML = st.join(' · ') + (SH_EDIT ? '' : ' <button type="button" class="mini" id="sh_edit">Change</button>');
  if ($('sh_edit')) $('sh_edit').onclick = () => { SH_EDIT = true; shDraw(); };
  $('sh_flipbox').hidden = SH.mode !== 'host';
  if (SH.mode === 'host' && !SH_FLIPEDIT) { $('sh_flip').checked = !!SH.flip; $('sh_stop').value = SH.stop || 'N'; }
  const mv = SH.moves;
  $('sh_moves').hidden = !mv;
  if (mv) $('sh_moves').innerHTML = movesText(mv);
  $('sh_logbox').hidden = !(SH.log || []).length;
  $('sh_log').innerHTML = (SH.log || []).slice(0, 10).map(([t, msg]) => `<li>${esc(fmtT(t * 1000))} · ${esc(msg)}</li>`).join('');
}
let SH_FLIPEDIT = false;
function movesText(mv) {
  const t = mv.today || {}, a = mv.avg7, m = x => Math.round((x || 0) / 6) / 10;
  let s = `Rotator today: <b>${t.starts || 0}</b> moves, about ${m(t.secs)} min moving`
    + (t.swings ? `, <span class="warn">${t.swings} long swing${t.swings > 1 ? 's' : ''}</span>` : '');
  if (a) s += ` <span class="sub">· ${mv.days}-day average ${Math.round(a.starts)} moves, ${m(a.secs)} min${a.swings ? ', ' + a.swings + ' swings' : ''}</span>`;
  return s;
}
async function saveFlip() {
  SH_FLIPEDIT = true;
  $('sh_fmsg').className = 'small sub'; $('sh_fmsg').textContent = 'Saving…';
  const r = await post('/api/rotorshare/flip', {flip: $('sh_flip').checked, stop: $('sh_stop').value});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('sh_fmsg').className = 'small ' + (r.ok ? 'ok' : 'bad'); $('sh_fmsg').textContent = r.j.msg || r.j.error || '';
  SH_FLIPEDIT = false;
}
$('sh_flip').addEventListener('change', saveFlip);
$('sh_stop').addEventListener('change', saveFlip);
async function openShare() {
  const r = await fetch('/api/rotorshare', {cache: 'no-store'}); if (!r.ok) return;
  SH = await r.json();
  const c = SH.conf || {};
  $('sh_mode').value = SH.mode || 'off';
  $('sh_baud').innerHTML = BAUDS.map(b => `<option value="${b}">${b || 'Not set (Hamlib default)'}</option>`).join('');
  // host mode: start from this station's own USB rotator settings, if it has one
  const fv = k => (document.querySelector(`[data-k="${k}"]`) || {}).value || '';
  const direct = fv('satnogs_rot_port').startsWith('/dev/');
  $('sh_model').value = c.model || (direct ? fv('satnogs_rot_model') : '');
  $('sh_dev').value = c.device || (direct ? fv('satnogs_rot_port') : '');
  $('sh_baud').value = c.baud != null ? c.baud : (direct ? fv('satnogs_rot_baud') : '9600');
  $('sh_addr').value = c.address || ''; $('sh_linked').value = c.linked || '';
  shDraw();
}
$('sh_mode').addEventListener('change', shDraw);
$('sh_save').addEventListener('click', async () => {
  const mode = $('sh_mode').value;
  const apply = mode !== 'off' && await ask((mode === 'host'
    ? "Save, and point this station's own SatNOGS client at the shared rotator?"
    : "Save, and point this station's SatNOGS client at the shared rotator?")
    + ' Applying restarts the client for a few seconds; during a pass it waits until the pass ends.', 'Save and apply');
  $('sh_msg').className = 'small sub'; $('sh_msg').textContent = 'Saving…';
  const r = await post('/api/rotorshare', {mode, model: $('sh_model').value.trim(), device: $('sh_dev').value.trim(), apply,
    baud: $('sh_baud').value, address: $('sh_addr').value.trim(), linked: $('sh_linked').value.trim()});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('sh_msg').className = 'small ' + (r.ok ? 'ok' : 'bad'); $('sh_msg').textContent = r.j.msg || r.j.error || '';
  if (r.ok && r.j.fill) Object.entries(r.j.fill).forEach(([k, v]) => { const el = document.querySelector(`[data-k="${k}"]`); if (!el) return;
    if (el.type === 'checkbox') el.checked = !!v; else el.value = v; el.classList.add('changed'); });
  if (r.ok && r.j.applying) pollApply();
  if (r.ok) { SH_EDIT = false; setTimeout(openShare, 1500); }
});
// ---------- kit user count (opt out per station) ----------
// ---------- updating the kit from the page (2026.41.0) ----------
const UPD = {busy: false, timer: null, from: null};
let PAGE_KIT = null;                                 // the version this page came from
function updShow(d) {
  const st = d.state;
  UPD.busy = st === 'running' || st === 'restarting';
  let gone = null; try { gone = localStorage.getItem('upd_hide'); } catch (e) {}
  $('updrun').hidden = !(UPD.busy || ((st === 'done' || st === 'failed') && d.finished && Date.now() / 1000 - d.finished < 600 && gone !== String(d.finished)));
  $('updx').hidden = UPD.busy;
  $('updx').onclick = () => { try { localStorage.setItem('upd_hide', String(d.finished)); } catch (e) {} $('updrun').hidden = true; };
  if (!$('updrun').hidden) $('updnote').hidden = true;
  $('updmsg').innerHTML = st === 'running' ? `<b>Updating to ${esc(d.to)}…</b> <span class="sub">Installing; the dashboard restarts on its own when it's done. The SatNOGS client keeps running.</span>`
    : st === 'restarting' ? `<b>Updated to ${esc(d.to)}.</b> <span class="sub">The dashboard is restarting…</span>`
    : st === 'done' ? `<b class="ok">Updated to ${esc(d.to)}.</b>` + (d.auto ? ' <span class="sub">(automatic)</span>' : '')
    : st === 'failed' ? `<b class="bad">The update to ${esc(d.to)} didn't finish${d.why ? ': ' + esc(d.why) : ''}.</b> <span class="sub">This station still runs ${esc(d.kit)}. The installer output below says why.</span>` : '';
  if (d.log) $('updlog').textContent = d.log.join('\n');
  $('updlogbox').open = st === 'failed';
}
async function updPoll() {
  clearTimeout(UPD.timer);
  let d = null;
  try { const r = await fetch('/api/update', {cache: 'no-store'}); if (r.ok) d = await r.json(); } catch (e) {}
  if (!d) {                                          // the dashboard is restarting: keep asking
    $('updmsg').innerHTML = '<b>The dashboard is restarting…</b>';
    UPD.timer = setTimeout(updPoll, 2000);
    return;
  }
  if (UPD.from && d.kit !== UPD.from) {              // the new dashboard is answering: load its page
    $('updmsg').innerHTML = `<b class="ok">Updated to ${esc(d.kit)}.</b> Reloading…`;
    setTimeout(() => location.reload(), 1500);
    return;
  }
  updShow(d);
  kuShow(d);
  if (UPD.busy) UPD.timer = setTimeout(updPoll, 2000);
}
async function updateNow() {
  const r0 = await fetch('/api/update', {cache: 'no-store'}).then(r => r.json()).catch(() => ({}));
  if (!(await ask(`Update this station to ${r0.latest || 'the latest version'}? It takes a minute or two. The dashboard and the grader restart; the SatNOGS client keeps running.`, 'Update now'))) return;
  const r = await post('/api/update', {action: 'start'});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  if (!r.ok) {
    $('updrun').hidden = false; $('updnote').hidden = true;
    $('updmsg').innerHTML = `<b class="bad">${esc(r.j.error || 'The update didn\'t start.')}</b>`;
    return;
  }
  UPD.from = r0.kit;
  UPD.busy = true;
  updPoll();
}
function kuShow(d) {
  const newer = d.newer && !UPD.busy;
  $('ku_ver').innerHTML = `This station runs <b>${esc(d.kit)}</b>. ` + (d.latest ? (newer ? `Version <b>${esc(d.latest)}</b> is available.` : 'That\'s the latest.') : (d.check_error ? 'Couldn\'t check GitHub: ' + esc(d.check_error) : ''));
  $('ku_go').hidden = !newer;
  $('ku_auto').checked = !!d.auto;
}
function wdShow(d) {
  $('wd_freeze').checked = !!d.freeze;
  $('wd_net').checked = !!d.net;
  const m = [];
  if (d.freeze) m.push(`Freeze watchdog on (${esc(d.freeze_sec)})` + (d.freeze_by === 'by hand' ? ', set up by hand' : ''));
  if (d.net) m.push(d.net_timer === 'active' ? 'Network watchdog running' : `<span class="bad">Network watchdog timer ${esc(d.net_timer || 'not installed')}</span>`);
  $('wd_msg').className = 'small sub'; $('wd_msg').innerHTML = m.join(' · ');
  $('wd_logbox').hidden = !(d.net_log || []).length;
  $('wd_log').innerHTML = (d.net_log || []).map(l => `<li>${esc(l)}</li>`).join('');
}
async function openWatchdog() {
  const d = await fetch('/api/watchdog', {cache: 'no-store'}).then(r => r.json()).catch(() => null);
  if (d) wdShow(d);
}
for (const [id, key] of [['wd_freeze', 'freeze'], ['wd_net', 'net']]) {
  $(id).addEventListener('change', async () => {
    const r = await post('/api/watchdog', {[key]: $(id).checked});
    if (r.status === 401) { afterLogin = 'set'; $(id).checked = !$(id).checked; return openSettings(); }
    if (r.ok) wdShow(r.j); else { $('wd_msg').className = 'small bad'; $('wd_msg').textContent = r.j.error || 'Failed'; }
  });
}
async function openKit() {
  const d = await fetch('/api/update', {cache: 'no-store'}).then(r => r.json()).catch(() => null);
  if (d) kuShow(d);
}
$('ku_go').addEventListener('click', updateNow);
$('ku_check').addEventListener('click', async () => {
  $('ku_msg').className = 'small sub'; $('ku_msg').textContent = 'Checking GitHub…';
  const r = await post('/api/update', {action: 'check'});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('ku_msg').textContent = r.j.error ? 'Couldn\'t check: ' + r.j.error : '';
  openKit();
  load();
});
$('ku_auto').addEventListener('change', async () => {
  const r = await post('/api/update', {action: 'auto', on: $('ku_auto').checked});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('ku_msg').className = 'small ' + (r.ok ? 'ok' : 'bad');
  $('ku_msg').textContent = r.ok ? (r.j.auto ? 'This station installs new releases by itself.' : 'Updates only when you click Update now.') : (r.j.error || 'Failed');
});
fetch('/api/update', {cache: 'no-store'}).then(r => r.json()).then(d => {           // an update under way when the page opened
  if (d.state === 'running' || d.state === 'restarting') { UPD.from = d.from; UPD.busy = true; updPoll(); }
  else updShow(d);
}).catch(() => {});

async function openCount() { const r = await fetch('/api/count', {cache: 'no-store'}); if (r.ok) $('ct_on').checked = (await r.json()).count; }
$('ct_save').addEventListener('click', async () => {
  const r = await post('/api/count', {count: $('ct_on').checked});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('ct_msg').className = 'small ' + (r.ok ? 'ok' : 'bad'); $('ct_msg').textContent = r.j.msg || r.j.error || '';
});
// ---------- rotator test ----------
let RT_POLL = null;
let RTP = null;
function rtShow(j) {
  if (j.az !== undefined) { $('rt_az').textContent = Math.round(j.az) + '°'; $('rt_el').textContent = Math.round(j.el) + '°'; }
  if (j.error) { $('rt_msg').className = 'small bad'; $('rt_msg').textContent = j.error; }
  else if (j.warn) { $('rt_msg').className = 'small warn'; $('rt_msg').textContent = j.warn; }
}
async function openRotor() {
  const r = await fetch('/api/rotor', {cache: 'no-store'}); if (!r.ok) return;
  const j = await r.json();
  $('rt_none').hidden = j.enabled; $('rt_form').hidden = !j.enabled;
  $('rt_none').className = 'small sub';
  $('rt_none').textContent = j.enabled ? '' : 'No rotator is set up on this station ("Rotator in use" is off above).';
  $('rt_tel').max = j.flip ? 180 : 90;
  if (j.enabled) { $('rt_msg').className = 'small sub'; $('rt_msg').textContent = j.model ? `${j.model}${j.port ? ' on ' + j.port : ''}` : ''; rtShow(j); }
  $('rt_after').checked = !!j.park_after;
  $('rt_wait').checked = !!j.wait;
  RTP = j.park; $('rt_paz').value = RTP ? RTP.az : ''; $('rt_pel').value = RTP ? RTP.el : '';
  $('rt_pnote').textContent = RTP ? '' : "not set: Park uses the controller's own park, if it has one";
}
async function rtCmd(cmd, extra, busy) {
  clearInterval(RT_POLL); RT_POLL = null;
  ['rt_go', 'rt_park', 'rt_read'].forEach(i => $(i).disabled = true);
  $('rt_msg').className = 'small sub'; $('rt_msg').textContent = busy;
  const r = await post('/api/rotor', Object.assign({cmd}, extra || {}));
  ['rt_go', 'rt_park', 'rt_read'].forEach(i => $(i).disabled = false);
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  rtShow(r.j);
  if (!r.ok) return;
  if (r.j.warn) return;                       // moved, but passes won't track until settings are applied
  $('rt_msg').className = 'small ok';
  if (cmd === 'goto' || cmd === 'park') {
    $('rt_msg').textContent = 'Moving… (position updates every 3 s; Stop halts it)';
    let n = 0, last = '';
    RT_POLL = setInterval(async () => {
      const p = await post('/api/rotor', {cmd: 'read'}); rtShow(p.j);
      const now = p.j.az + ',' + p.j.el;
      if (!p.ok || ++n > 60 || now === last) { clearInterval(RT_POLL); RT_POLL = null; if (p.ok) { $('rt_msg').className = 'small ok'; $('rt_msg').textContent = 'Stopped moving.'; } }
      last = now;
    }, 3000);
  } else $('rt_msg').textContent = cmd === 'stop' ? 'Stop sent.' : 'Position read.';
}
$('rt_read').addEventListener('click', () => rtCmd('read', null, 'Reading…'));
$('rt_go').addEventListener('click', () => rtCmd('goto', {az: $('rt_taz').value, el: $('rt_tel').value}, 'Sending…'));
$('rt_stop').addEventListener('click', () => rtCmd('stop', null, 'Stopping…'));
$('rt_park').addEventListener('click', async () => { if (await ask(RTP ? `Send the rotator to its park position (az ${RTP.az}°, el ${RTP.el}°)?` : "Send the rotator to the controller's own park position? (No park position is saved here.)", 'Park')) rtCmd('park', null, 'Parking…'); });
$('rt_psave').addEventListener('click', async () => {
  const r = await post('/api/rotor', {cmd: 'setpark', az: $('rt_paz').value, el: $('rt_pel').value});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  if (r.ok) { RTP = r.j.park; $('rt_pnote').className = 'small ok'; $('rt_pnote').textContent = 'Saved.'; }
  else { $('rt_pnote').className = 'small bad'; $('rt_pnote').textContent = r.j.error || 'Failed'; }
});
$('rt_after').addEventListener('change', async () => {
  const r = await post('/api/rotor', {cmd: 'parkafter', on: $('rt_after').checked});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('rt_pnote').className = 'small ' + (r.ok ? 'ok' : 'bad');
  $('rt_pnote').textContent = r.ok ? (r.j.park_after ? 'Parks 30 s after each pass (unless the next pass starts within 10 minutes).' : 'No parking after passes.') : (r.j.error || 'Failed');
});
$('rt_wait').addEventListener('change', async () => {
  const r = await post('/api/rotor', {cmd: 'wait', on: $('rt_wait').checked});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('rt_pnote').className = 'small ' + (r.ok ? 'ok' : 'bad');
  $('rt_pnote').textContent = r.ok ? (r.j.wait ? 'Waits at the start of the next pass.' : 'Doesn\'t wait at the next pass.') : (r.j.error || 'Failed');
});
document.querySelector('.rtquick').addEventListener('click', e => { const q = e.target.dataset.q; if (!q) return; const [a, b] = q.split(','); $('rt_taz').value = a; $('rt_tel').value = b; });
function drawFields() {
  const groups = {};
  S.fields.forEach(f => (groups[f.group] = groups[f.group] || []).push(f));
  const card = ([g, fs]) => `<div class="card"><h2>${esc(g === 'Rotator' ? 'Rotator settings' : g)}</h2>`
    + (g === 'Radio' ? `<label>Fill in from a preset<select id="preset">${PRESETS.map(p => `<option value="${p[0]}">${esc(p[1])}</option>`).join('')}</select></label>` : '')
    + fs.map(f => f.kind === 'image' ? imageField(f) : f.kind === 'bool'
      ? `<label class="chk"><input type="checkbox" data-k="${f.key}" ${f.value ? 'checked' : ''}> ${esc(f.label)}</label>${f.help ? '<small class="sub">' + esc(f.help) + '</small>' : ''}`
      : `<label for="f_${f.key}">${esc(f.label)}<small>${esc(f.help)}</small></label>`
        + (f.kind === 'token'
          ? `<input id="f_${f.key}" data-k="${f.key}" type="password" autocomplete="off" placeholder="${f.set ? 'Set. Leave blank to keep it' : 'Not set'}">`
          : f.kind === 'baud'
          ? `<select id="f_${f.key}" data-k="${f.key}">${BAUDS.map(b => `<option value="${b}" ${String(f.value) === b ? 'selected' : ''}>${b || 'Not set (the client uses 19200)'}</option>`).join('')}</select>`
          : f.kind === 'rotstep'
          ? `<select id="f_${f.key}" data-k="${f.key}"><option value="" ${f.value ? '' : 'selected'}>Not set (4°)</option>${[2, 3, 4, 5, 6, 7, 8, 9, 10].map(n => `<option value="${n}" ${String(f.value) === String(n) ? 'selected' : ''}>${n}°</option>`).join('')}</select>`
          : f.kind === 'rotmodel'
          ? `<input id="f_${f.key}" data-k="${f.key}" value="${esc(f.value)}" spellcheck="false" list="rotmodels" placeholder="Type to find: 232, spid, easycomm…"><datalist id="rotmodels"></datalist>`
          : `<input id="f_${f.key}" data-k="${f.key}" value="${esc(f.value)}" spellcheck="false">`) + `<div class="ferr" id="e_${f.key}"></div>`).join('') + '</div>';
  $('groups').innerHTML = Object.entries(groups).filter(([g]) => g !== 'Rotator').map(card).join('');
  $('rotgroup').innerHTML = groups.Rotator ? card(['Rotator', groups.Rotator]) : '';
  if ($('rotmodels')) rotModels();
  $('other').textContent = (S.other_keys.length ? S.other_keys.join(', ') + ' (kept as they are)' : 'None.')
    + ((S.old_keys || []).length ? ' Left over from older SatNOGS setups (current SatNOGS ignores them, harmless): ' + S.old_keys.join(', ') + '.' : '');
  $('preset').addEventListener('change', e => {
    const p = PRESETS.find(x => x[0] === e.target.value); if (!p || !p[0]) return;
    [['satnogs_soapy_rx_device', p[2]], ['satnogs_rx_samp_rate', p[3]], ['satnogs_antenna', p[4]], ['satnogs_rf_gain', p[5]]].forEach(([k, v]) => { const i = document.querySelector(`[data-k="${k}"]`); if (i) i.value = v; });
    $('emsg').textContent = 'Preset filled in device, sample rate, antenna and gain. Check the gain suits your setup before applying.';
  });
  const img = document.querySelector('[data-k="docker_satnogs_client_image"]');
  if (img) { img.addEventListener('change', imageNote); imageNote(); }
}
const BAUDS = ['', '1200', '2400', '4800', '9600', '19200', '38400', '57600', '115200'];
// Rotator model: the Hamlib models the SatNOGS client knows, shown by maker and name, saved as the name
let RMOD = null;
async function rotModels() {
  if (!RMOD) { try { const r = await fetch('/api/rotor/models', {cache: 'no-store'}); if (r.ok) RMOD = await r.json(); } catch (e) {} }
  if (!RMOD || !$('rotmodels')) return;
  const lab = m => (m[2] || m[3] ? `${m[2]} – ${m[3]}` : m[0].replace('ROT_MODEL_', '')) + ` (${m[1]})`;
  const com = RMOD.common.map(n => RMOD.models.find(m => m[0] === n)).filter(Boolean);
  const rest = RMOD.models.filter(m => !RMOD.common.includes(m[0])).sort((a, b) => (a[2] + a[3]).localeCompare(b[2] + b[3]));
  $('rotmodels').innerHTML = com.concat(rest).map(m => `<option value="${esc(m[0])}" label="${esc(lab(m))}">${esc(lab(m))}</option>`).join('');
}
const IMG = 'librespace/satnogs-client:';
function imageField(f) {
  const cur = f.value || '', opts = [['', 'Stable: what SatNOGS setup installs' + (f.stable ? ' (' + f.stable + ')' : '')]];
  if (f.dev) opts.push([IMG + f.dev, 'Development: newest test build (' + f.dev + ')']);
  (f.choices || []).forEach(t => { if (t !== f.dev) opts.push([IMG + t, (t.includes('unstable') ? 'Development build ' : 'Release ') + t]); });
  if (cur && !opts.some(o => o[0] === cur)) opts.push([cur, 'Current choice: ' + cur.replace(IMG, '')]);
  return `<label for="f_${f.key}">${esc(f.label)}<small>${esc(f.help)}</small></label>`
    + `<select id="f_${f.key}" data-k="${f.key}">${opts.map(o => `<option value="${esc(o[0])}" ${o[0] === cur ? 'selected' : ''}>${esc(o[1])}</option>`).join('')}</select>`
    + `<div class="ferr" id="e_${f.key}"></div><p class="small" id="imgnote"></p>`;
}
function imageNote() {
  const v = document.querySelector('[data-k="docker_satnogs_client_image"]').value;
  $('imgnote').className = 'small ' + (v.includes('unstable') ? 'warn' : 'sub');
  $('imgnote').textContent = !v ? 'The station follows SatNOGS\'s normal updates (sudo satnogs-setup > Update).'
    : v.includes('unstable') ? 'Development builds are for testing and can break observations. If the client keeps stopping, choose Stable here again. Applying downloads about 1 GB; on a Pi 3 that can take 10-20 minutes.'
    : 'The station stays on this release until you change it here; SatNOGS setup updates won\'t change it. Applying may download about 1 GB.';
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
    const imgTxt = v => v ? v.replace(IMG, '') : 'Stable (SatNOGS setup default)';
    const from = f.kind === 'image' ? imgTxt(f.value) : f.kind === 'token' ? (f.set ? '(set)' : '(not set)') : f.kind === 'bool' ? (f.value ? 'on' : 'off') : (f.value || '(empty)');
    const to = f.kind === 'image' ? imgTxt(ch[k]) : f.kind === 'token' ? '(new token)' : f.kind === 'bool' ? (ch[k] ? 'on' : 'off') : (ch[k] || '(removed)');
    return `<li><span class="chg">${esc(f.label)}</span>: ${esc(from)} → ${esc(to)}</li>`; }).join('');
  $('diffnote').textContent = keys.includes('docker_satnogs_client_image')
    ? 'Applying first downloads the chosen SatNOGS client (about 1 GB; 10-20 minutes on a Pi 3), then restarts the client with it. This needs a 30-minute gap before the next pass. The old settings are saved, so Undo can put them back.'
    : 'Applying restarts the SatNOGS client for a few seconds. The old settings are saved, so Undo can put them back.';
  $('diff').hidden = false; $('forcebox').hidden = true; $('force').checked = false; $('diff').scrollIntoView({behavior: 'smooth'});
});
$('cancel').addEventListener('click', () => { $('diff').hidden = true; });
$('go').addEventListener('click', () => doApply('/api/settings', {changes: changes().ch, force: $('force').checked}));
$('undo').addEventListener('click', async () => {
  if (!await ask('Put back the settings from before the last change, and apply them?', 'Undo and apply')) return;
  let r = await post('/api/undo', {force: false});
  if (!r.ok && r.j.can_force && await ask(r.j.error + ' Undo anyway? Only do this if no observation is running.')) r = await post('/api/undo', {force: true});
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

// ---------- scheduler ----------
let SS = null, SATS = null, PL = [], PLdirty = false, sTimer = null, afterLogin = null, STN = null;
const hm = t => new Date(t).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
const fmtLocal = t => new Date(t).toLocaleString([], {weekday: 'short', hour: '2-digit', minute: '2-digit'});
const txLabel = t => (t.mode || '?') + ' · ' + t.freq + (t.desc ? ' · ' + t.desc : '') + (t.gr ? ' · GR' : '');
const txShort = t => (t.fv ? '⚠ ' : '') + (t.mode || '?') + ' · ' + t.freq + (t.gr ? ' · GR' : '');
// pass list drop-downs: short label when closed, full labels while open, full one on hover
const txFull = (sel, full) => { [...sel.options].forEach(o => o.textContent = full ? o.dataset.full : o.dataset.short);
  sel.title = (sel.selectedOptions[0] || {}).dataset ? sel.selectedOptions[0].dataset.full : ''; };
const GRN = () => new Set((SS && SS.gr_norads) || []);
const grTx = (txs, fallback) => { const g = txs.filter(t => t.gr && !t.fv).concat(txs.filter(t => t.gr && t.fv)); return g.length ? g[0].uuid : fallback; };
async function openSched() {
  clearTimeout(sTimer);
  const r = await fetch('/api/sched/state', {cache: 'no-store'});
  if (r.status === 401) { afterLogin = 'sched'; showTab('set'); return; }
  SS = await r.json(); $('s_login').hidden = true; $('s_main').hidden = false;
  if (!STN) { STN = {stations: []}; loadStations(); loadOthers(); }
  const w = [];
  if (!SS.have_sgp4) w.push('The scheduler needs python3-sgp4 on this Pi: run sudo apt install python3-sgp4, then re-run the installer.');
  if (!SS.have_net_token) w.push('No Network API token in Settings.');
  if (!SS.have_db_token) w.push('No SatNOGS DB API token: add it in Settings under Artifacts (it is needed for orbit data).');
  $('s_warn').hidden = !w.length; $('s_warn').textContent = w.join(' ');
  $('f_grhint').textContent = SS.grsat_on ? '(marked GR; their passes use the GR transmitter)' : '(marked GR; gr-satellites is off on this station in Settings, so this only helps on other stations)';
  $('p_grnote').innerHTML = SS.grsat_on
    ? '<b>GR</b> ticked: passes use the transmitter gr-satellites ' + esc(SS.gr_version) + ' decodes (marked GR), so extra frames go to SatNOGS. Only satellites gr-satellites knows can be ticked.'
    : '<b>GR</b> ticks are greyed out: switch on <b>Decode with gr-satellites</b> in Settings to use them on this station. On other people\'s stations they still pick the gr-satellites frequency.';
  if (!PLdirty) { PL = JSON.parse(JSON.stringify(SS.cfg.priorities || [])); drawPL(); }
  if (document.activeElement !== $('s_minel')) { $('s_auto').checked = !!SS.cfg.auto; $('s_rare').checked = SS.cfg.skip_rare !== false; $('s_hours').value = String(SS.cfg.hours); $('s_minel').value = SS.cfg.min_el; }
  $('s_autostate').textContent = SS.cfg.auto
    ? (SS.last_auto ? 'Last automatic run ' + new Date(SS.last_auto * 1000).toLocaleTimeString() + '. ' : '') + (SS.next_auto ? 'Next about ' + new Date(SS.next_auto * 1000).toLocaleTimeString() + '.' : 'First run in a minute or two.')
    : 'Automatic scheduling is off.';
  $('s_log').innerHTML = SS.log.length ? SS.log.map(l => '<div>' + esc(new Date(l[0]).toLocaleString()) + ' &middot; ' + esc(l[1]) + '</div>').join('') : 'Nothing yet.';
  $('f_go').disabled = SS.busy;
  $('f_guard').checked = !!SS.guard_find;
  $('f_guardhint').textContent = SS.light_pi ? '(recommended on this Pi: it protects recordings; picked satellites can still be searched)' : '(optional on a Pi 4 or 5; also applies to automatic scheduling; picked satellites can still be searched)';
  $('f_msg').textContent = SS.busy ? SS.what + '…' : (SS.error ? SS.error : (SS.found_at ? 'Found ' + SS.found.length + ' passes at ' + new Date(SS.found_at * 1000).toLocaleTimeString() + '.' : ''));
  $('f_msg').className = SS.error && !SS.busy ? 'bad' : 'sub';
  if (SS.found && !SS.busy) drawFound();
  if (SS.busy) sTimer = setTimeout(openSched, 2000);
}
function drawFound() {
  const F = SS.found, FS = SS.found_station;
  $('f_box').hidden = false;
  $('f_title').textContent = FS ? `Passes for station ${FS.id} · ${FS.name}` + (FS.owner ? ` (${FS.owner})` : '') : 'Passes for this station';
  $('f_note').hidden = !FS;
  if (FS) $('f_note').textContent = F.some(p => p.preselect)
    ? 'Pre-ticked: the best free passes from your priority list (highest priority, then highest elevation, up to 10, never overlapping). Check them before scheduling. The station owner can delete observations on their station.'
    : 'Nothing pre-ticked: none of your priority satellites has a free pass there. Tick passes yourself. The station owner can delete observations on their station.';
  let lastDay = '';
  const dayRow = p => { const d = new Date(p.start).toLocaleDateString([], {weekday: 'long', day: 'numeric', month: 'short'});
    if (d === lastDay) return ''; lastDay = d; return `<tr class="day"><td colspan="8">${esc(d)}</td></tr>`; };
  $('f_rows').innerHTML = F.length ? F.map((p, i) => dayRow(p) + `<tr${p.conflict ? ' class="dim"' : ''}>
    <td><input type="checkbox" data-i="${i}" ${p.conflict ? 'disabled' : ''} ${p.preselect && !p.conflict ? 'checked' : ''}></td>
    <td class="t">${esc(hm(p.start))}&ndash;${esc(hm(p.end))}</td><td><span id="kb_${i}">${kindBadge(p.tx.find(t => t.uuid === p.pick))}</span><b>${esc(p.name)}</b>${hereRec(p)}<span class="gr" id="gr_${i}" title="gr-satellites decodes this transmitter on this station: extra frames go to SatNOGS" ${grBadge(p, p.pick) ? '' : 'hidden'}>GR</span><div class="clashnote" id="cl_${i}"></div></td>
    <td class="${p.max_el >= 35 ? 'hi' : ''}">${esc(p.max_el)}°</td><td class="t">${esc(p.mins)} min</td>
    <td><select data-tx="${i}" class="txs">${p.tx.map(t => `<option value="${esc(t.uuid)}" data-full="${esc(txLabel(t))}" data-short="${esc(txShort(t))}" ${t.uuid === p.pick ? 'selected' : ''}>${esc(txShort(t))}</option>`).join('')}</select><div class="txh" id="th_${i}">${txHealth(p.tx.find(t => t.uuid === p.pick), p)}</div></td>
    <td>${p.prio ? esc(p.prio) : ''}</td>
    <td>${p.scheduled ? '<span class="ok">scheduled</span> ' : p.conflict ? (!FS && p.clash && p.clash.length ? clashCell(p) : `<span class="sub">${FS ? 'already taken on that station' : 'overlaps a scheduled pass'}</span> `) : ''}<button type="button" class="mini" data-star="${i}" title="Add this satellite to the priority list">+ priority</button></td></tr>`).join('')
    : '<tr><td colspan="8" class="empty">No passes found. Try more hours or a lower elevation.</td></tr>';
  document.querySelectorAll('#f_rows select.txs').forEach(sel => txFull(sel, false));
  // all passes for one satellite: one choice of transmitter sets every row
  const one = F.length > 1 && new Set(F.map(p => p.norad)).size === 1 ? F[0] : null;
  $('f_txall').hidden = !one;
  if (one) {
    const picks = new Set(F.map(p => p.pick));
    $('f_txallsel').innerHTML = (picks.size > 1 ? '<option value="">(mixed)</option>' : '')
      + one.tx.map(t => `<option value="${esc(t.uuid)}" ${picks.size === 1 && picks.has(t.uuid) ? 'selected' : ''}>${esc(txLabel(t))}</option>`).join('');
  }
  markClashes();
}
function grBadge(p, uuid) {   // only on your own station, with gr-satellites switched on
  if (SS.found_station || !SS.grsat_on) return false;
  const t = p.tx.find(x => x.uuid === uuid); return !!(t && t.gr);
}
// same rule as pre-ticking and auto-scheduling: passes need 60 s between them (rotator time)
const near = (a, b) => Date.parse(a.start) < Date.parse(b.end) + 60000 && Date.parse(b.start) < Date.parse(a.end) + 60000;
function markClashes() {
  // red: ticked passes that overlap each other (must untick one); light red: passes you could
  // still tick that would overlap one already ticked, shown as soon as you tick
  const F = SS.found || [], on = [...document.querySelectorAll('#f_rows input[type=checkbox]:checked')].map(c => +c.dataset.i);
  let bad = false;
  F.forEach((p, i) => { const box = document.querySelector(`[data-i="${i}"]`); if (!box) return; const tr = box.closest('tr');
    const others = on.filter(j => j !== i && near(F[j], p)).map(j => F[j].name);
    const ticked = box.checked, hit = others.length > 0 && !box.disabled;
    tr.classList.toggle('clash', hit && ticked); tr.classList.toggle('near', hit && !ticked);
    if (hit && ticked) bad = true;
    $('cl_' + i).textContent = hit ? (ticked ? 'overlaps ' : 'would overlap ') + others.join(', ') : ''; });
  return bad;
}
$('f_txallsel').addEventListener('change', e => {
  const v = e.target.value; if (!v) return;
  (SS.found || []).forEach((p, i) => { p.pick = v; const sel = document.querySelector(`[data-tx="${i}"]`);
    if (sel) { sel.value = v; txFull(sel, false); const g = $('gr_' + i); if (g) g.hidden = !grBadge(p, v); const kb = $('kb_' + i); if (kb) kb.innerHTML = kindBadge(p.tx.find(t => t.uuid === v)); const th = $('th_' + i); if (th) th.innerHTML = txHealth(p.tx.find(t => t.uuid === v), p); } });
  const m = e.target.querySelector('option[value=""]'); if (m) m.remove();
});
$('f_rows').addEventListener('focusin', e => { if (e.target.classList.contains('txs')) txFull(e.target, true); });
$('f_rows').addEventListener('focusout', e => { if (e.target.classList.contains('txs')) txFull(e.target, false); });
$('f_rows').addEventListener('change', e => { if (e.target.classList.contains('txs')) txFull(e.target, false); if (e.target.dataset.tx !== undefined) { const i = +e.target.dataset.tx; SS.found[i].pick = e.target.value; $('kb_' + i).innerHTML = kindBadge(SS.found[i].tx.find(t => t.uuid === e.target.value)); $('th_' + i).innerHTML = txHealth(SS.found[i].tx.find(t => t.uuid === e.target.value), SS.found[i]); $('gr_' + i).hidden = !grBadge(SS.found[i], e.target.value);
    const ps = new Set(SS.found.map(p => p.pick)); if ($('f_txall').hidden === false) { if (ps.size === 1) $('f_txallsel').value = e.target.value; else if (!$('f_txallsel').querySelector('option[value=""]')) { $('f_txallsel').insertAdjacentHTML('afterbegin', '<option value="">(mixed)</option>'); $('f_txallsel').value = ''; } else $('f_txallsel').value = ''; } }
  if (e.target.dataset.i !== undefined) { const c = markClashes(); $('f_smsg').className = c ? 'bad' : 'sub'; $('f_smsg').textContent = c ? 'Passes marked in red overlap or are less than a minute apart: untick one of each pair.' : ''; } });
// what's in the way on your own station, with Delete (as the station owner can on the SatNOGS site)
function clashCell(p) {
  return p.clash.map(c => `<span class="clashby"><span class="sub">overlaps <a href="https://network.satnogs.org/observations/${esc(c.id)}/" target="_blank" rel="noopener">#${esc(c.id)}</a> ${esc(c.sat || '')}${c.station ? ' on station ' + esc(c.station) + ' (shares the rotator)' : ''}${c.observer ? ' by ' + esc(c.observer) + (isMe(c.observer) ? ' (you)' : '') : ''}</span>
    <button type="button" class="mini danger" data-del="${esc(c.id)}" title="Delete this observation from your station">Delete</button></span>`).join('') + ' ';
}
async function delObs(id, btn) {
  const c = SS.found.flatMap(p => p.clash || []).find(x => String(x.id) === String(id)) || {id};
  const when = c.start ? new Date(c.start).toLocaleString([], {weekday: 'short', hour: '2-digit', minute: '2-digit'}) : '';
  if (!await ask(`Delete observation #${id}${c.sat ? ' (' + c.sat + ')' : ''}${when ? ' at ' + when : ''}${c.observer ? ', scheduled by ' + c.observer : ''}, from your station?\n\nThis can't be undone. SatNOGS lets station owners do this; it's polite to only remove passes that really get in the way.`, 'Delete')) return;
  btn.disabled = true; $('f_smsg').className = 'sub'; $('f_smsg').textContent = `Deleting #${id}…`;
  const r = await post('/api/sched/delete', {id: +id});
  if (r.status === 401) { afterLogin = 'sched'; return openSettings(); }
  $('f_smsg').className = r.ok ? 'ok' : 'bad'; $('f_smsg').textContent = r.j.msg || r.j.error || (r.ok ? 'Deleted.' : 'Failed.');
  if (!r.ok) { btn.disabled = false; return; }
  SS.found.forEach(p => { if (p.clash) { p.clash = p.clash.filter(x => String(x.id) !== String(id)); if (!p.clash.length && !p.scheduled) { p.conflict = false; delete p.clash; } } });
  drawFound(); load();
}
$('f_rows').addEventListener('click', e => {
  if (e.target.dataset.del !== undefined) return delObs(e.target.dataset.del, e.target);
  const i = e.target.dataset.star; if (i === undefined) return;
  const p = SS.found[+i], tx = document.querySelector(`[data-tx="${i}"]`).value;
  if (!PL.some(x => x.norad === p.norad)) { PL.push({norad: p.norad, name: p.name, prio: 50, tx: (p.tx.find(t => t.uuid === tx) || {}).gr ? tx : grTx(p.tx, tx), txs: p.tx}); PLdirty = true; drawPL(); $('p_msg').textContent = p.name + ' added: click Save list.'; }
});
// ---------- satellite search in Find passes ----------
let FSEL = [], SRES = [], SHL = -1;
function drawTags() {
  $('f_tags').innerHTML = FSEL.map((x, i) => `<span class="tag">${esc(x.name)}<button type="button" data-untag="${i}" title="Remove">&times;</button></span>`).join('');
  // longer windows only make sense (and stay quick) for a few chosen satellites
  const light = FSEL.length > 0 || ['sstv', 'digi'].includes($('f_kind').value);
  [...$('f_hours').options].forEach(o => { if (o.dataset.only !== undefined) { o.disabled = !light; o.hidden = !light; } });
  if (!light && +$('f_hours').value > 24) $('f_hours').value = '24';
  $('f_prio').disabled = FSEL.length > 0;
}
$('f_tags').addEventListener('click', e => { const i = e.target.dataset.untag; if (i === undefined) return; FSEL.splice(+i, 1); drawTags(); $('f_sat').focus(); });
function pickRes(i) { const r = SRES[i]; if (!r || !r.ok) return;
  if (!FSEL.some(x => x.norad === r.norad) && FSEL.length < 10) FSEL.push({norad: r.norad, name: r.name});
  $('f_sat').value = ''; $('f_sres').hidden = true; drawTags(); $('f_sat').focus(); }
let sT = null, sSeq = 0;
$('f_sat').addEventListener('input', () => { clearTimeout(sT); const q = $('f_sat').value.trim();
  if (q.length < 2) { $('f_sres').hidden = true; return; }
  sT = setTimeout(async () => { const seq = ++sSeq;
    try { const r = await fetch('/api/sched/search?q=' + encodeURIComponent(q) + '&station=' + encodeURIComponent($('f_st').value || ''), {cache: 'no-store'});
      const j = await r.json(); if (seq !== sSeq) return;
      SRES = j.sats || []; SHL = SRES.findIndex(x => x.ok);
      $('f_sres').innerHTML = j.error ? `<div class="no">${esc(j.error)}</div>` : SRES.length ? SRES.map((x, i) => `<div data-ri="${i}" class="${x.ok ? '' : 'no'}${i === SHL ? ' hl' : ''}">`
        + `<b>${esc(x.name)}</b> <span class="sub">${esc(x.norad)}${x.aka.length ? ' · ' + esc(x.aka.join(', ')) : ''}</span>`
        + (x.ok ? '' : `<div class="sub small" style="border:0;padding:2px 0 0">Can't be scheduled here: ${esc(x.why)}</div>`) + '</div>').join('') : '<div class="no">No satellite matches that.</div>';
      $('f_sres').hidden = false;
    } catch (e) {} }, 250); });
$('f_sres').addEventListener('mousedown', e => { const el = e.target.closest('[data-ri]'); if (el) { e.preventDefault(); pickRes(+el.dataset.ri); } });
$('f_sat').addEventListener('keydown', e => {
  if (e.key === 'Enter') { e.preventDefault(); if (!$('f_sres').hidden) pickRes(SHL); }
  else if (e.key === 'Backspace' && !$('f_sat').value && FSEL.length) { FSEL.pop(); drawTags(); }
  else if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && SRES.length) { e.preventDefault();
    const ok = SRES.map((x, i) => x.ok ? i : -1).filter(i => i >= 0); if (!ok.length) return;
    const k = ok.indexOf(SHL); SHL = ok[(k + (e.key === 'ArrowDown' ? 1 : ok.length - 1)) % ok.length];
    $('f_sres').querySelectorAll('[data-ri]').forEach(d => d.classList.toggle('hl', +d.dataset.ri === SHL)); }
  else if (e.key === 'Escape') $('f_sres').hidden = true; });
$('f_sat').addEventListener('blur', () => setTimeout(() => { $('f_sres').hidden = true; }, 150));
$('f_st').addEventListener('change', () => { $('f_sres').hidden = true; });
drawTags();
// Type: SSTV, APRS/digipeaters, voice, data, CW (from SatNOGS DB modes and descriptions); remembered per browser
const KINDS = {sstv: 'SSTV', digi: 'APRS/DIGI', voice: 'VOICE', data: 'DATA', cw: 'CW'};
// how often a transmitter is heard: SatNOGS's Good / not graded / Bad counts, plus this station's own record
function txHealth(t, p) {
  if (!t) return '';
  const out = [];
  if (t.refused) out.push('<span class="bad small" title="SatNOGS refused permission for this transmitter on this station before (remembered for 30 days)">refused here before</span>');
  const n = t.net;
  if (n && n[3]) {
    const tot = n[0] + n[1] + n[2] || 1, g = 100 * n[0] / tot, u = 100 * n[2] / tot, b = 100 - g - u;
    const pct = n[0] + n[1] ? Math.round(100 * n[0] / (n[0] + n[1])) + '% of graded passes had a signal' : 'none graded yet';
    out.push(`<span class="txbar" title="Across SatNOGS: ${n[0]} Good · ${n[2]} not graded · ${n[1]} Bad of ${n[3]} observations (${pct})"><i class="g" style="width:${g.toFixed(1)}%"></i><i class="u" style="width:${u.toFixed(1)}%"></i><i class="b" style="width:${b.toFixed(1)}%"></i></span>`);
  }
  if (t.new) out.push('<span class="sub small" title="Fewer than 20 observations on SatNOGS so far">new</span>');
  else if (t.rare) out.push('<span class="warn small" title="Heard on under 10% of graded passes">rarely heard</span>');
  return out.join(' ');
}
function hereRec(p) {
  return p.here ? ` <span class="sub small" title="This station's graded passes of this satellite: with a signal / graded">here ${p.here[0]}/${p.here[1]}</span>` : '';
}
const kindBadge = t => t && t.kind ? `<span class="kind k-${esc(t.kind)}" title="Transmitter type">${esc(KINDS[t.kind] || t.kind)}</span>` : '';
try { const k = localStorage.getItem('dash_kind'); if (k !== null) $('f_kind').value = k; } catch (e) {}
$('f_kind').addEventListener('change', () => { try { localStorage.setItem('dash_kind', $('f_kind').value); } catch (e) {} drawTags(); });
$('f_go').addEventListener('click', async () => {
  $('f_msg').className = 'sub'; $('f_msg').textContent = 'Starting…';
  const r = await post('/api/sched/find', {hours: +$('f_hours').value, min_el: +$('f_minel').value || 0, prio_only: !FSEL.length && $('f_prio').checked, station: $('f_st').value, only: FSEL.map(x => x.norad), kind: $('f_kind').value, skip_rare: $('f_rare').checked, gr_only: $('f_gr').checked});
  if (r.status === 401) return openSched();
  if (!r.ok) { $('f_msg').className = 'bad'; $('f_msg').textContent = r.j.error || 'Failed'; return; }
  setTimeout(openSched, 800);
});
$('f_sched').addEventListener('click', async () => {
  const picks = [...document.querySelectorAll('#f_rows input[type=checkbox]:checked')].map(c => { const p = SS.found[+c.dataset.i];
    return {norad: p.norad, tx: document.querySelector(`[data-tx="${c.dataset.i}"]`).value, start: p.start, end: p.end}; });
  if (!picks.length) { $('f_smsg').className = 'bad'; $('f_smsg').textContent = 'Tick at least one pass.'; return; }
  if (markClashes()) { $('f_smsg').className = 'bad'; $('f_smsg').textContent = 'Passes marked in red overlap or are less than a minute apart: untick one of each pair.'; return; }
  const FS = SS.found_station;
  if (FS && picks.length > 20) { $('f_smsg').className = 'bad'; $('f_smsg').textContent = 'At most 20 at a time on someone else\'s station: untick some.'; return; }
  if (!await ask('Schedule ' + picks.length + ' observation' + (picks.length > 1 ? 's' : '') + ' on SatNOGS Network for '
    + (FS ? 'station ' + FS.id + ' (' + FS.name + (FS.owner ? ', owner ' + FS.owner : '') + ')' : 'this station') + '?', 'Schedule')) {
    $('f_smsg').className = 'sub'; $('f_smsg').textContent = 'Not scheduled (cancelled).'; return; }
  $('f_sched').disabled = true; $('f_smsg').className = 'sub'; $('f_smsg').textContent = 'Scheduling…';
  const r = await post('/api/sched/schedule', {passes: picks, station: FS ? FS.id : ''}); $('f_sched').disabled = false;
  $('f_smsg').className = r.ok ? 'ok' : 'bad'; $('f_smsg').textContent = r.j.msg || r.j.error || 'Failed';
  if (r.ok) { SS.found.forEach((p, i) => { if (picks.some(x => x.start === p.start && x.norad === p.norad)) { p.conflict = true; p.scheduled = true; p.preselect = false; } }); drawFound(); load(); if (FS) loadOthers(); }
});
$('s_saveauto').addEventListener('click', async () => {
  const r = await post('/api/sched/config', {auto: $('s_auto').checked, hours: +$('s_hours').value, min_el: +$('s_minel').value || 0, skip_rare: $('s_rare').checked});
  $('s_automsg').className = r.ok ? 'ok' : 'bad'; $('s_automsg').textContent = r.ok ? 'Saved.' : (r.j.error || 'Failed');
  if (r.ok && $('s_auto').checked && !PL.length) $('s_automsg').textContent = 'Saved. Add satellites to the priority list so it has something to schedule.';
  openSched();
});
function drawPL() {
  $('p_rows').innerHTML = PL.length ? PL.map((p, i) => {
    const txs = p.txs || (SATS && (SATS.find(s => s.norad === p.norad) || {}).tx) || [];
    // GR ticked: show the transmitter that will actually be used (the scheduler picks the GR one)
    if (SS && SS.grsat_on && p.gr !== false && GRN().has(p.norad) && txs.length && !(txs.find(t => t.uuid === p.tx) || {}).gr) p.tx = grTx(txs, p.tx);
    const meteor = SS && (SS.meteor_sats || []).includes(p.norad);
    const opts = meteor ? '<option value="">automatic: LRPT IQ recording (Meteor pictures)</option>' : txs.length ? txs.map(t => `<option value="${esc(t.uuid)}" ${t.uuid === p.tx ? 'selected' : ''}>${esc(txLabel(t))}</option>`).join('')
      : `<option value="${esc(p.tx)}">${p.tx ? 'saved transmitter' : 'first in range'}</option>`;
    const grc = GRN().has(p.norad)
      ? `<input type="checkbox" data-pgr="${i}" ${p.gr !== false ? 'checked' : ''} title="${SS && SS.grsat_on ? 'Use the transmitter gr-satellites decodes' : 'gr-satellites is off on this station (Settings). Still used on other people\'s stations.'}">`
      : '<span class="sub" title="gr-satellites doesn\'t know this satellite">&ndash;</span>';
    return `<tr><td><b>${esc(p.name)}</b> <span class="sub">${esc(p.norad)}</span></td>
      <td><select data-ptx="${i}" ${meteor ? 'disabled title="Meteor pictures (Settings > Decoders) always uses the LRPT IQ recording transmitter"' : ''}>${opts}</select></td>
      <td style="${SS && SS.grsat_on ? '' : 'opacity:.5'}">${grc}</td>
      <td><input data-pp="${i}" inputmode="numeric" value="${esc(p.prio)}" style="max-width:90px"></td>
      <td class="t"><button type="button" class="mini" data-pfind="${i}" title="Find passes for just this satellite">Find passes</button> <button type="button" class="mini" data-del="${i}">Remove</button></td></tr>`; }).join('')
    : '<tr><td colspan="5" class="empty">No satellites yet. Use "+ priority" on a found pass, or add one by name.</td></tr>';
}
$('p_rows').addEventListener('click', e => { const i = e.target.dataset.pfind; if (i === undefined) return;
  const p = PL[+i]; FSEL = [{norad: p.norad, name: p.name}]; drawTags(); $('f_sat').scrollIntoView({behavior: 'smooth', block: 'center'}); $('f_go').click(); });
$('p_rows').addEventListener('change', e => {
  PLdirty = true;
  if (e.target.dataset.ptx !== undefined) PL[+e.target.dataset.ptx].tx = e.target.value;
  if (e.target.dataset.pp !== undefined) PL[+e.target.dataset.pp].prio = Math.max(1, Math.min(100, parseInt(e.target.value) || 50));
  if (e.target.dataset.pgr !== undefined) {
    const p = PL[+e.target.dataset.pgr]; p.gr = e.target.checked;
    // ticking GR switches the transmitter to one gr-satellites decodes, so what you see is what gets scheduled
    const txs = p.txs || (SATS && (SATS.find(s => s.norad === p.norad) || {}).tx) || [];
    const cur = txs.find(t => t.uuid === p.tx), good = txs.filter(t => t.gr && !t.fv).concat(txs.filter(t => t.gr && t.fv));
    if (p.gr && good.length && !(cur && cur.gr)) { p.tx = good[0].uuid; drawPL(); }
    $('p_msg').className = 'sub'; $('p_msg').textContent = (p.gr ? 'GR on' : 'GR off') + ' for ' + p.name + ': click Save list.';
  }
});
$('p_rows').addEventListener('click', e => { if (e.target.dataset.del !== undefined) { PL.splice(+e.target.dataset.del, 1); PLdirty = true; drawPL(); $('p_msg').textContent = 'Removed: click Save list.'; } });
$('p_load').addEventListener('click', async () => {
  $('p_msg').className = 'sub'; $('p_msg').textContent = 'Loading satellites your antenna can hear…';
  const r = await fetch('/api/sched/sats', {cache: 'no-store'}); const j = await r.json().catch(() => ({}));
  if (!r.ok) { $('p_msg').className = 'bad'; $('p_msg').textContent = j.error || 'Failed'; return; }
  SATS = j.sats; $('p_sats').innerHTML = SATS.map(s => `<option value="${esc(s.name + ' (' + s.norad + ')')}">`).join('');
  $('p_msg').textContent = SATS.length + ' satellites in range. Type a name above and click Add.'; drawPL();
});
$('p_addbtn').addEventListener('click', () => {
  if (!SATS) { $('p_msg').className = 'bad'; $('p_msg').textContent = 'Click "Load satellite list" first.'; return; }
  const v = $('p_add').value.trim(), m = /\((\d+)\)\s*$/.exec(v);
  const s = SATS.find(x => m ? x.norad === +m[1] : x.name.toLowerCase() === v.toLowerCase());
  if (!s) { $('p_msg').className = 'bad'; $('p_msg').textContent = 'Not found in range: pick a name from the list.'; return; }
  if (!PL.some(x => x.norad === s.norad)) { PL.push({norad: s.norad, name: s.name, prio: 50, tx: grTx(s.tx, s.tx[0].uuid), txs: s.tx}); PLdirty = true; }
  $('p_add').value = ''; $('p_msg').className = 'sub'; $('p_msg').textContent = s.name + ' added: click Save list.'; drawPL();
});
$('p_save').addEventListener('click', async () => {
  const r = await post('/api/sched/config', {priorities: PL.map(p => ({norad: p.norad, name: p.name, prio: p.prio, tx: p.tx, gr: p.gr !== false}))});
  if (r.ok) PLdirty = false;
  $('p_msg').className = r.ok ? 'ok' : 'bad'; $('p_msg').textContent = r.ok ? 'Priority list saved (' + PL.length + ').' : (r.j.error || 'Failed');
});
$('s_gologin').addEventListener('click', () => { afterLogin = 'sched'; showTab('set'); });
// ---------- other people's stations ----------
const stLabel = x => `${x.id} · ${x.name} · ${x.km.toLocaleString()} km · ${x.bands}` + (x.mine ? ' (yours)' : '');
async function loadStations() {
  $('f_stinfo').textContent = 'Loading SatNOGS stations…';
  const r = await fetch('/api/sched/stations', {cache: 'no-store'}); const j = await r.json().catch(() => ({}));
  if (!r.ok) { $('f_stinfo').className = 'bad small'; $('f_stinfo').textContent = 'Other stations: ' + (j.error || 'couldn\'t load the list'); return; }
  STN = j; const keep = $('f_st').value, F = j.stations.filter(x => x.fav), A = j.stations.filter(x => !x.fav);
  $('f_st').innerHTML = '<option value="">This station' + (SS && SS.cfg ? '' : '') + '</option>'
    + (F.length ? '<optgroup label="&#9733; Favourites">' + F.map(x => `<option value="${x.id}">&#9733; ${esc(stLabel(x))}</option>`).join('') + '</optgroup>' : '')
    + `<optgroup label="Other green stations, nearest first (${A.length})">` + A.map(x => `<option value="${x.id}">${esc(stLabel(x))}</option>`).join('') + '</optgroup>';
  [...$('f_st').options].forEach(o => o.disabled = !!o.value && !j.can_others);
  $('f_st').value = j.stations.some(x => String(x.id) === keep) && j.can_others ? keep : '';
  stationInfo();
}
function stationInfo() {
  const id = $('f_st').value, x = STN && STN.stations.find(s => String(s.id) === id);
  $('f_fav').hidden = !x; $('f_stinfo').className = 'sub small';
  const off = STN && STN.favs_offline && STN.favs_offline.length ? ' Not green right now: favourite ' + STN.favs_offline.join(', ') + '.' : '';
  if (STN && STN.stations.length && !STN.can_others) {
    $('f_stinfo').className = 'warn small';
    $('f_stinfo').textContent = 'SatNOGS only lets you schedule on other people\'s stations while one of your own stations is online (green, not testing).' + off;
  } else if (x) {
    $('f_fav').innerHTML = x.fav ? '&#9733;' : '&#9734;'; $('f_fav').title = x.fav ? 'Remove from favourites' : 'Star this station as a favourite';
    $('f_stinfo').textContent = `Owner ${x.owner || '?'}` + (x.qth ? ` · ${x.qth}` : '') + ` · ${x.km.toLocaleString()} km away · antenna ${x.bands} · ${x.future} observations scheduled`
      + (x.target != null ? ` · owner's target use ${x.target}%` : '') + (x.success != null ? ` · success ${x.success}%` : '') + '.' + off;
  } else $('f_stinfo').textContent = STN && STN.stations.length ? 'Pick another station to schedule on it: ' + STN.stations.length + ' green stations.' + off : '';
  $('f_hint').textContent = x ? `Lists satellites station ${x.id}'s antenna can hear. Your best free priority passes are pre-ticked; passes already taken there can't be ticked.`
    : 'Lists satellites with an active transmitter your antenna can hear, using the latest orbit data from SatNOGS DB.';
}
$('f_st').addEventListener('change', stationInfo);
$('f_guard').addEventListener('change', async () => {
  const r = await post('/api/sched/config', {guard_find: $('f_guard').checked});
  $('f_msg').className = r.ok ? 'sub' : 'bad';
  $('f_msg').textContent = r.ok ? ($('f_guard').checked ? 'Finding passes now waits while this station records.' : 'Finding passes no longer waits for this station\'s passes.') : (r.j.error || 'Failed');
});
$('f_fav').addEventListener('click', async () => {
  const id = +$('f_st').value; if (!id || !STN) return;
  const favs = STN.stations.filter(x => x.fav).map(x => x.id).concat(STN.favs_offline || []);
  const next = favs.includes(id) ? favs.filter(f => f !== id) : favs.concat(id);
  const r = await post('/api/sched/config', {favs: next});
  if (r.ok) loadStations(); else { $('f_stinfo').className = 'bad small'; $('f_stinfo').textContent = r.j.error || 'Couldn\'t save the favourite.'; }
});
async function loadOthers() {
  const r = await fetch('/api/sched/others', {cache: 'no-store'}); if (!r.ok) return;
  const O = (await r.json()).obs || []; $('o_box').hidden = !O.length;
  const cls = {good: 'ok', bad: 'bad', failed: 'bad', future: 'sub', unknown: 'warn'};
  $('o_rows').innerHTML = O.map(o => `<tr><td>${esc(fmtLocal(o.start))}</td><td>${esc(o.station)} · ${esc(o.station_name)}</td><td><b>${esc(o.name)}</b></td>
    <td><span class="${cls[o.status] || 'sub'}">${esc(o.status === 'future' ? 'upcoming' : o.status || '')}</span></td>
    <td>${o.id ? `<a href="https://network.satnogs.org/observations/${esc(o.id)}/" target="_blank" rel="noopener">${esc(o.id)}</a>` : ''}</td></tr>`).join('');
}

load(); setInterval(load, 60000); loadUsage(); setInterval(loadUsage, 300000); loadPics(); setInterval(loadPics, 120000); loadDigi(); setInterval(loadDigi, 180000); loadTlm(); setInterval(loadTlm, 120000); setInterval(() => data && renderPasses(), 30000);

// ---------- live pass view (2026.43.0) ----------
const LAND = '-59.6,-80 -59.9,-80.5 -60.2,-81 -62.3,-80.9 -64.5,-80.9 -65.7,-80.6 -65.7,-80.5 -66.3,-80.3 -64,-80.3 -61.9,-80.4 -61.1,-80 -60.6,-79.6 -59.6,-80|-159.2,-79.5 -161.1,-79.6 -162.4,-79.3 -163,-78.9 -163.1,-78.9 -163.7,-78.6 -163.1,-78.2 -161.2,-78.4 -160.2,-78.7 -159.5,-79 -159.2,-79.5|-45.2,-78 -43.9,-78.5 -43.5,-79.1 -43.4,-79.5 -43.3,-80 -44.9,-80.3 -46.5,-80.6 -48.4,-80.8 -50.5,-81 -52.9,-81 -54.2,-80.6 -54,-80.2 -51.9,-79.9 -51,-79.6 -50.4,-79.2 -49.9,-78.8 -49.3,-78.5 -48.7,-78 -48.2,-78 -46.7,-77.8 -45.2,-78|-121.2,-73.5 -119.9,-73.7 -118.7,-73.5 -119.3,-73.8 -120.2,-74.1 -121.6,-74 -122.6,-73.7 -122.4,-73.3 -121.2,-73.5|-125.6,-73.5 -124,-73.9 -124.6,-73.8 -125.9,-73.7 -127.3,-73.5 -126.6,-73.2 -125.6,-73.5|-99,-71.9 -97.9,-72.1 -96.8,-72 -96.2,-72.5 -97,-72.4 -98.2,-72.5 -99.4,-72.4 -100.8,-72.5 -101.8,-72.3 -102.3,-71.9 -101.7,-71.7 -100.4,-71.9 -99,-71.9|-68.5,-71 -68.3,-71.4 -68.5,-71.8 -68.8,-72.2 -70,-72.3 -71.1,-72.5 -72.4,-72.5 -71.9,-72.1 -73.1,-72.2 -74.2,-72.4 -75,-72.1 -75,-71.7 -73.9,-71.3 -73.2,-71.2 -72.1,-71.2 -71.8,-70.7 -71.7,-70.3 -71.7,-69.5 -71.2,-69 -70.3,-68.9 -69.7,-69.3 -69.5,-69.6 -69.1,-70.1 -68.7,-70.5 -68.5,-71|-180,-84.7 -179.9,-84.7 -179.1,-84.1 -177.3,-84.5 -177.1,-84.4 -176.9,-84.3 -176.5,-84.2 -176.2,-84.1 -176.1,-84.1 -175.9,-84.1 -175.8,-84.1 -174.4,-84.5 -173.1,-84.1 -172.9,-84.1 -170,-83.9 -169,-84.1 -168.5,-84.2 -167,-84.6 -164.2,-84.8 -161.9,-85.1 -158.1,-85.4 -155.2,-85.1 -150.9,-85.3 -148.5,-85.6 -145.9,-85.3 -143.1,-85 -142.9,-84.6 -146.8,-84.5 -150.1,-84.3 -150.9,-83.9 -153.6,-83.7 -153.4,-83.2 -153,-82.8 -152.7,-82.5 -152.9,-82 -154.5,-81.8 -155.3,-81.4 -156.8,-81.1 -154.4,-81.2 -152.1,-81 -150.6,-81.3 -148.9,-81 -147.2,-80.7 -146.4,-80.3 -146.8,-79.9 -148.1,-79.7 -149.5,-79.4 -151.6,-79.3 -153.4,-79.2 -155.3,-79.1 -156,-78.7 -157.3,-78.4 -158.1,-78 -158.4,-76.9 -157.9,-77 -157,-77.3 -155.3,-77.2 -153.7,-77.1 -152.9,-77.5 -151.3,-77.4 -150,-77.2 -148.7,-76.9 -147.6,-76.6 -146.1,-76.5 -146.1,-76.1 -146.5,-75.7 -146.2,-75.4 -144.9,-75.2 -144.3,-75.5 -142.8,-75.3 -141.6,-75.1 -140.2,-75.1 -138.9,-75 -137.5,-74.7 -136.4,-74.5 -135.2,-74.3 -134.4,-74.4 -133.7,-74.4 -132.3,-74.3 -130.9,-74.5 -129.6,-74.5 -128.2,-74.3 -126.9,-74.4 -125.4,-74.5 -124,-74.5 -122.6,-74.5 -121.1,-74.5 -119.7,-74.5 -118.7,-74.2 -117.5,-74 -116.2,-74.2 -115,-74.1 -113.9,-73.7 -113.3,-74 -112.9,-74.4 -112.3,-74.7 -111.3,-74.4 -110.1,-74.8 -108.7,-74.9 -107.6,-75.2 -106.1,-75.1 -104.9,-74.9 -103.4,-75 -102,-75.1 -100.6,-75.3 -100.1,-74.9 -100.8,-74.5 -101.3,-74.2 -102.5,-74.1 -103.1,-73.7 -103.3,-73.4 -103.7,-72.6 -102.9,-72.8 -101.6,-72.8 -100.3,-72.8 -99.1,-72.9 -98.1,-73.2 -97.7,-73.6 -96.3,-73.6 -95,-73.5 -93.7,-73.3 -92.4,-73.2 -91.4,-73.4 -90.1,-73.3 -89.2,-72.6 -88.4,-73 -87.3,-73.2 -86,-73.1 -85.2,-73.5 -83.9,-73.5 -82.7,-73.6 -81.5,-73.9 -80.7,-73.5 -80.3,-73.1 -79.3,-73.5 -77.9,-73.4 -76.9,-73.6 -76.2,-74 -74.9,-73.9 -73.9,-73.7 -72.8,-73.4 -71.6,-73.3 -70.2,-73.1 -68.9,-73 -68,-72.8 -67.4,-72.5 -67.1,-72 -67.3,-71.6 -67.6,-71.2 -67.9,-70.9 -68.2,-70.5 -68.5,-70.1 -68.5,-69.7 -68.4,-69.3 -68,-69 -67.6,-68.5 -67.4,-68.2 -67.6,-67.7 -67.7,-67.3 -67.3,-66.9 -66.7,-66.6 -66.1,-66.2 -65.4,-65.9 -64.6,-65.6 -64.2,-65.2 -63.6,-64.9 -63,-64.6 -62,-64.6 -61.4,-64.3 -60.7,-64.1 -59.9,-64 -59.2,-63.7 -58.6,-63.4 -57.8,-63.3 -57.2,-63.5 -57.6,-63.9 -58.6,-64.2 -59,-64.4 -59.8,-64.2 -60.6,-64.3 -61.3,-64.5 -62,-64.8 -62.5,-65.1 -62.6,-65.5 -62.6,-65.9 -62.1,-66.2 -62.8,-66.4 -63.7,-66.5 -64.3,-66.8 -64.9,-67.1 -65.5,-67.6 -65.7,-68 -65.3,-68.4 -64.8,-68.7 -64,-68.9 -63.2,-69.2 -62.8,-69.6 -62.6,-70 -62.3,-70.4 -61.8,-70.7 -61.5,-71.1 -61.4,-72 -61.1,-72.4 -61,-72.8 -60.7,-73.2 -60.8,-73.7 -61.4,-74.1 -62,-74.4 -63.3,-74.6 -63.7,-74.9 -64.4,-75.3 -65.9,-75.6 -67.2,-75.8 -68.4,-76 -69.8,-76.2 -70.6,-76.6 -72.2,-76.7 -74,-76.6 -75.6,-76.7 -77.2,-76.7 -76.9,-77.1 -75.4,-77.3 -74.3,-77.6 -73.7,-77.9 -74.8,-78.2 -76.5,-78.1 -77.9,-78.4 -78,-78.8 -78,-79.2 -76.8,-79.5 -76.6,-79.9 -75.4,-80.3 -73.2,-80.4 -71.4,-80.7 -70,-81 -68.2,-81.3 -65.7,-81.5 -63.3,-81.7 -61.6,-82 -59.7,-82.4 -58.7,-82.8 -58.2,-83.2 -57,-82.9 -55.4,-82.6 -53.6,-82.3 -51.5,-82 -49.8,-81.7 -47.3,-81.7 -44.8,-81.8 -42.8,-82.1 -42.2,-81.7 -40.8,-81.4 -38.2,-81.3 -36.3,-81.1 -34.4,-80.9 -32.3,-80.8 -30.1,-80.6 -28.6,-80.3 -29.3,-80 -29.7,-79.6 -29.7,-79.3 -31.6,-79.3 -33.7,-79.5 -35.6,-79.5 -35.9,-79.1 -35.8,-78.3 -35.3,-78.1 -33.9,-77.9 -32.2,-77.7 -31,-77.4 -29.8,-77.1 -28.9,-76.7 -27.5,-76.5 -26.2,-76.4 -25.5,-76.3 -23.9,-76.2 -22.5,-76.1 -21.2,-75.9 -20,-75.7 -18.9,-75.4 -17.5,-75.1 -16.6,-74.8 -15.7,-74.5 -15.4,-74.1 -16.5,-73.9 -16.1,-73.5 -15.4,-73.1 -14.4,-73 -13.3,-72.7 -12.3,-72.4 -11.5,-72 -11,-71.5 -10.3,-71.3 -9.1,-71.3 -8.6,-71.7 -7.4,-71.7 -7.4,-71.3 -6.9,-70.9 -5.8,-71 -5.5,-71.4 -4.3,-71.5 -3,-71.3 -1.8,-71.2 -0.7,-71.2 -0.2,-71.6 0.9,-71.3 1.9,-71.1 3,-71 4.1,-70.9 5.2,-70.6 6.3,-70.5 7.1,-70.2 7.7,-69.9 8.5,-70.1 9.5,-70 10.3,-70.5 10.8,-70.8 12,-70.6 12.4,-70.2 13.4,-70 14.7,-70 15.1,-70.4 15.9,-70 17,-69.9 18.2,-69.9 19.3,-69.9 20.4,-70 21.5,-70.1 21.9,-70.4 22.6,-70.7 23.7,-70.5 24.8,-70.5 26,-70.5 27.1,-70.5 28.1,-70.3 29.2,-70.2 30,-69.9 31,-69.8 32,-69.7 32.8,-69.4 33.3,-68.8 33.9,-68.5 34.9,-68.7 35.3,-69 36.2,-69.2 37.2,-69.2 37.9,-69.5 38.6,-69.8 39.7,-69.5 40,-69.1 40.9,-68.9 42,-68.6 42.9,-68.5 44.1,-68.3 44.9,-68.1 45.7,-67.8 46.5,-67.6 47.4,-67.7 48.3,-67.4 49,-67.1 49.9,-67.1 50.8,-66.9 50.9,-66.5 51.8,-66.2 52.6,-66.1 53.6,-65.9 54.5,-65.8 55.4,-65.9 56.4,-66 57.2,-66.2 57.3,-66.7 58.1,-67 58.7,-67.3 59.9,-67.4 60.6,-67.7 61.4,-68 62.4,-68 63.2,-67.8 64.1,-67.4 65,-67.6 66,-67.7 66.9,-67.9 67.9,-67.9 68.9,-67.9 69.7,-69 69.7,-69.2 69.6,-69.7 68.6,-69.9 67.8,-70.3 67.9,-70.7 69.1,-70.7 68.9,-71.1 68.4,-71.4 67.9,-71.9 68.7,-72.2 69.9,-72.3 71,-72.1 71.6,-71.7 71.9,-71.3 72.5,-71 73.1,-70.7 73.3,-70.4 73.9,-69.9 74.5,-69.8 75.6,-69.7 76.6,-69.6 77.6,-69.5 78.1,-69.1 78.4,-68.7 79.1,-68.3 80.1,-68.1 80.9,-67.9 81.5,-67.5 82.1,-67.4 82.8,-67.2 83.8,-67.3 84.7,-67.2 85.7,-67.1 86.8,-67.1 87.5,-66.9 88,-66.2 88.4,-66.5 88.8,-67 89.7,-67.1 90.6,-67.2 91.6,-67.1 92.6,-67.2 93.5,-67.2 94.2,-67.1 95,-67.2 95.8,-67.4 96.7,-67.2 97.8,-67.2 98.7,-67.1 99.7,-67.2 100.4,-66.9 100.9,-66.6 101.6,-66.3 102.8,-65.6 103.5,-65.7 104.2,-66 104.9,-66.3 106.2,-66.9 107.2,-67 108.1,-67 109.2,-66.8 110.2,-66.7 111.1,-66.4 111.7,-66.1 112.9,-66.1 113.6,-65.9 114.4,-66.1 114.9,-66.4 115.6,-66.7 116.7,-66.7 117.4,-66.9 118.6,-67.2 119.8,-67.3 120.9,-67.2 121.7,-66.9 122.3,-66.6 123.2,-66.5 124.1,-66.6 125.2,-66.7 126.1,-66.6 127,-66.6 127.9,-66.7 128.8,-66.8 129.7,-66.6 130.8,-66.4 131.8,-66.4 132.9,-66.4 133.9,-66.3 134.8,-66.2 135,-65.7 135.1,-65.3 135.7,-65.6 135.9,-66 136.2,-66.4 136.6,-66.8 137.5,-67 138.6,-66.9 139.9,-66.9 140.8,-66.8 142.1,-66.8 143.1,-66.8 144.4,-66.8 145.5,-66.9 146.2,-67.2 146,-67.6 146.6,-67.9 147.7,-68.1 148.8,-68.4 150.1,-68.6 151.5,-68.7 152.5,-68.9 153.6,-68.9 154.3,-68.6 155.2,-68.8 155.9,-69.1 156.8,-69.4 158,-69.5 159.2,-69.6 159.7,-70 160.8,-70.2 161.6,-70.6 162.7,-70.7 163.8,-70.7 164.9,-70.8 166.1,-70.8 167.3,-70.8 168.4,-71 169.5,-71.2 170.5,-71.4 171.2,-71.7 171.1,-72.1 170.6,-72.4 170.1,-72.9 169.8,-73.2 169.3,-73.7 168,-73.8 167.4,-74.2 166.1,-74.4 165.6,-74.8 165,-75.1 164.2,-75.5 163.8,-75.9 163.6,-76.2 163.5,-76.7 163.5,-77.1 164.1,-77.5 164.3,-77.8 164.7,-78.2 166.6,-78.3 167,-78.8 165.2,-78.9 163.7,-79.1 161.8,-79.2 160.9,-79.7 160.7,-80.2 160.3,-80.6 159.8,-80.9 161.1,-81.3 161.6,-81.7 162.5,-82.1 163.7,-82.4 165.1,-82.7 166.6,-83 168.9,-83.3 169.4,-83.8 172.3,-84 172.5,-84.1 173.2,-84.4 176,-84.2 178.3,-84.5 -180,-84.7|-67.8,-53.8 -66.5,-54.5 -65.1,-54.7 -65.5,-55.2 -66.5,-55.2 -67,-54.9 -67.3,-55.3 -68.1,-55.6 -69.2,-55.5 -70,-55.2 -71,-55.1 -72.3,-54.5 -73.3,-54 -74.7,-52.8 -73.8,-53 -72.4,-53.7 -71.1,-54.1 -70.6,-53.6 -70.3,-52.9 -69.3,-52.5 -68.6,-52.6 -68.3,-53.1 -67.8,-53.8|-58.5,-51.1 -57.7,-51.5 -58,-51.9 -59.4,-52.2 -59.8,-51.8 -60.7,-52.3 -61.2,-51.8 -60,-51.3 -59.2,-51.5 -58.5,-51.1|70.3,-49.7 68.7,-49.8 68.7,-49.2 68.9,-48.8 68.9,-48.6 69.6,-48.9 70.5,-49.1 70.6,-49.3 70.3,-49.7|145.4,-40.8 146.4,-41.1 146.9,-41 147.7,-40.8 148.3,-40.9 148.4,-42.1 148,-42.4 147.9,-43.2 147.6,-42.9 146.9,-43.6 146.7,-43.6 146,-43.5 145.4,-42.7 145.3,-42 144.7,-41.2 144.7,-40.7 145.4,-40.8|173,-40.9 173.2,-41.3 174,-40.9 174.2,-41.3 174.2,-41.8 173.9,-42.2 173.2,-43 172.7,-43.4 173.1,-43.9 172.3,-43.9 171.5,-44.2 171.2,-44.9 170.6,-45.9 169.8,-46.4 169.3,-46.6 168.4,-46.6 167.8,-46.3 166.7,-46.2 166.5,-45.9 167,-45.1 168.3,-44.1 168.9,-43.9 169.7,-43.6 170.5,-43 171.1,-42.5 171.6,-41.8 172,-41.5 172.1,-41 172.8,-40.5 173,-40.9|174.6,-36.2 175.3,-37.2 175.4,-36.5 175.8,-36.8 176,-37.6 176.8,-37.9 177.4,-38 178,-37.6 178.5,-37.7 178.3,-38.6 178,-39.2 177.2,-39.1 176.9,-39.4 177,-39.9 176.9,-40.1 176.5,-40.6 176,-41.3 175.2,-41.7 175.1,-41.4 174.7,-41.3 175.2,-40.5 174.9,-39.9 173.8,-39.5 173.9,-39.1 174.6,-38.8 174.7,-38 174.7,-37.4 174.3,-36.7 174.3,-36.5 173.8,-36.1 173.1,-35.2 172.6,-34.5 173,-34.5 173.6,-35 174.3,-35.3 174.6,-36.2|167.1,-22.2 166.7,-22.4 166.2,-22.1 165.5,-21.7 164.8,-21.1 164.2,-20.4 164,-20.1 164.5,-20.1 165,-20.5 165.5,-20.8 165.8,-21.1 166.6,-21.7 167.1,-22.2|178.4,-17.3 178.7,-17.6 178.6,-18.2 177.9,-18.3 177.4,-18.2 177.3,-17.7 177.7,-17.4 178.1,-17.5 178.4,-17.3|-180,-16.6 179.4,-16.8 178.7,-17 178.6,-16.6 179.1,-16.4 179.4,-16.4 -180,-16.1 -179.8,-16 -179.9,-16.5 -180,-16.6|167.8,-16.5 167.5,-16.6 167.2,-16.2 167.2,-15.9 167.8,-16.5|167.1,-14.9 167.3,-15.7 167,-15.6 166.8,-15.7 166.7,-15.4 166.6,-14.6 167.1,-14.9|50.1,-13.6 50.2,-14.8 50.5,-15.2 50.4,-15.7 50.2,-16 49.9,-15.4 49.7,-15.7 49.9,-16.5 49.8,-16.9 49.5,-17.1 49.4,-18 49,-19.1 48.5,-20.5 47.9,-22.4 47.5,-23.8 47.1,-24.9 46.3,-25.2 45.4,-25.6 44.8,-25.3 44,-25 43.8,-24.5 43.7,-23.6 43.3,-22.8 43.3,-22.1 43.4,-21.3 43.9,-21.2 43.9,-20.8 44.4,-20.1 44.5,-19.4 44.2,-19 44,-18.3 44,-17.4 44.3,-16.9 44.4,-16.2 44.9,-16.2 45.5,-16 45.9,-15.8 46.3,-15.8 46.9,-15.2 47.7,-14.6 48,-14.1 47.9,-13.7 48.3,-13.8 48.8,-13.1 48.9,-12.5 49.2,-12 49.5,-12.5 49.8,-12.9 50.1,-13.6|143.6,-13.8 143.9,-14.5 144.6,-14.2 144.9,-14.6 145.4,-15 145.3,-15.4 145.5,-16.3 145.6,-16.8 145.9,-16.9 146.2,-17.8 146.1,-18.3 146.4,-19 147.5,-19.5 148.2,-20 148.8,-20.4 148.7,-20.6 149.3,-21.3 149.7,-22.3 150.1,-22.1 150.5,-22.6 150.7,-22.4 150.9,-23.5 151.6,-24.1 152.1,-24.5 152.9,-25.3 153.1,-26.1 153.2,-26.6 153.1,-27.3 153.6,-28.1 153.5,-29 153.3,-29.5 153.1,-30.4 153.1,-30.9 152.9,-31.6 152.4,-32.6 151.7,-33 151.3,-33.8 151,-34.3 150.7,-35.2 150.3,-35.7 150.1,-36.4 149.9,-37.1 150,-37.4 149.4,-37.8 148.3,-37.8 147.4,-38.2 146.9,-38.6 146.3,-39 145.5,-38.6 144.9,-38.4 145,-37.9 144.5,-38.1 143.6,-38.8 142.7,-38.5 142.2,-38.4 141.6,-38.3 140.6,-38 140,-37.4 139.8,-36.6 139.6,-36.1 139.1,-35.7 138.1,-35.6 138.4,-35.1 138.2,-34.4 137.7,-35.1 136.8,-35.3 137.4,-34.7 137.5,-34.1 137.9,-33.6 137.8,-32.9 137,-33.8 136.4,-34.1 136,-34.9 135.2,-34.5 135.2,-33.9 134.6,-33.2 134.1,-32.8 134.3,-32.6 133,-32 132.3,-32 131.3,-31.5 129.5,-31.6 128.2,-31.9 127.1,-32.3 126.1,-32.2 125.1,-32.7 124.2,-33 124,-33.5 123.7,-33.9 122.8,-33.9 122.2,-34 121.3,-33.8 120.6,-33.9 119.9,-34 119.3,-34.5 119,-34.5 118.5,-34.7 118,-35.1 117.3,-35 116.6,-35 115.6,-34.4 115,-34.2 115,-33.6 115.5,-33.5 115.7,-33.3 115.7,-32.9 115.8,-32.2 115.7,-31.6 115.2,-30.6 115,-30 115,-29.5 114.6,-28.8 114.6,-28.5 114.2,-28.1 114,-27.3 113.5,-26.5 113.3,-26.1 113.8,-26.5 113.4,-25.6 113.9,-25.9 114.2,-26.3 114.2,-25.8 113.7,-25 113.6,-24.7 113.4,-24.4 113.5,-23.8 113.7,-23.6 113.8,-23.1 113.7,-22.5 114.1,-21.8 114.2,-22.5 114.6,-21.8 115.5,-21.5 115.9,-21.1 116.7,-20.7 117.2,-20.6 117.4,-20.7 118.2,-20.4 118.8,-20.3 119,-20 119.3,-20 119.8,-20 120.9,-19.7 121.4,-19.2 121.7,-18.7 122.2,-18.2 122.3,-17.8 122.3,-17.3 123,-16.4 123.4,-17.3 123.9,-17.1 123.5,-16.6 123.8,-16.1 124.3,-16.3 124.4,-15.6 124.9,-15.1 125.2,-14.7 125.7,-14.5 125.7,-14.2 126.1,-14.3 126.1,-14.1 126.6,-14 127.1,-13.8 127.8,-14.3 128.4,-14.9 129,-14.9 129.6,-15 129.4,-14.4 129.9,-13.6 130.3,-13.4 130.2,-13.1 130.6,-12.5 131.2,-12.2 131.7,-12.3 132.6,-12.1 132.6,-11.6 131.8,-11.3 132.4,-11.1 133,-11.4 133.6,-11.8 134.4,-12 134.7,-11.9 135.3,-12.2 135.9,-12 136.3,-12 136.5,-11.9 137,-12.4 136.7,-12.9 136.3,-13.3 136,-13.3 136.1,-13.7 135.8,-14.2 135.4,-14.7 135.5,-15 136.3,-15.6 137.1,-15.9 137.6,-16.2 138.3,-16.8 138.6,-16.8 139.1,-17.1 139.3,-17.4 140.2,-17.7 140.9,-17.4 141.1,-16.8 141.3,-16.4 141.4,-15.8 141.7,-15 141.6,-14.6 141.6,-14.3 141.5,-13.7 141.7,-12.9 141.8,-12.7 141.7,-12.4 141.9,-11.9 142.1,-11.3 142.1,-11 142.5,-10.7 142.8,-11.2 142.9,-11.8 143.1,-11.9 143.2,-12.3 143.5,-12.8 143.6,-13.4 143.6,-13.8|162.1,-10.5 162.4,-10.8 161.7,-10.8 161.3,-10.2 161.9,-10.4 162.1,-10.5|120.7,-10.2 120.3,-10.3 119,-9.6 119.9,-9.4 120.4,-9.7 120.8,-10 120.7,-10.2|160.9,-9.9 160.5,-9.9 159.9,-9.8 159.6,-9.6 159.7,-9.2 160.4,-9.4 160.7,-9.6 160.9,-9.9|161.7,-9.6 161.5,-9.8 160.8,-8.9 160.6,-8.3 160.9,-8.3 161.3,-9.1 161.7,-9.6|124.4,-10.1 123.6,-10.4 123.5,-10.2 123.6,-9.9 124,-9.3 125,-8.9 125.1,-8.7 125.9,-8.4 126.6,-8.4 127,-8.3 127.3,-8.4 127,-8.7 125.9,-9.1 125.1,-9.4 124.4,-10.1|117.9,-8.1 118.3,-8.4 118.9,-8.3 119.1,-8.7 118,-8.9 117.3,-9 116.7,-9 117.1,-8.5 117.6,-8.4 117.9,-8.1|122.9,-8.1 122.8,-8.7 121.3,-8.9 119.9,-8.8 119.9,-8.4 120.7,-8.2 121.3,-8.5 122,-8.5 122.9,-8.1|159.9,-8.3 159.9,-8.5 159.1,-8.1 158.6,-7.8 158.2,-7.4 158.4,-7.3 158.8,-7.6 159.6,-8 159.9,-8.3|157.5,-7.3 157.3,-7.4 156.9,-7.2 156.5,-6.8 156.5,-6.6 157.1,-7 157.5,-7.3|108.6,-6.8 110.5,-6.9 110.8,-6.5 112.6,-6.9 113,-7.6 114.5,-7.8 115.7,-8.4 114.6,-8.8 113.5,-8.3 112.6,-8.4 111.5,-8.3 110.6,-8.1 109.4,-7.7 108.7,-7.6 108.3,-7.8 106.5,-7.4 106.3,-6.9 105.4,-6.9 106.1,-5.9 107.3,-6 108.1,-6.3 108.5,-6.4 108.6,-6.8|134.7,-6.2 134.2,-6.9 134.1,-6.1 134.3,-5.8 134.5,-5.4 134.7,-5.7 134.7,-6.2|155.9,-6.8 155.6,-6.9 155.2,-6.5 154.7,-5.9 154.5,-5.1 154.7,-5 154.8,-5.3 155.1,-5.6 155.5,-6.2 156,-6.5 155.9,-6.8|152,-5.5 151.5,-5.6 151.3,-5.8 150.8,-6.1 150.2,-6.3 149.7,-6.3 148.9,-6 148.3,-5.7 148.4,-5.4 149.3,-5.6 149.8,-5.5 150,-5 150.1,-5 150.2,-5.5 150.8,-5.5 151.1,-5.1 151.6,-4.8 151.5,-4.2 152.1,-4.1 152.3,-4.3 152.3,-4.9 152,-5.5|127.2,-3.5 126.9,-3.8 126.2,-3.6 126,-3.2 127,-3.1 127.2,-3.5|130.5,-3.1 130.8,-3.9 130,-3.4 129.2,-3.4 128.6,-3.4 127.9,-3.4 128.1,-2.8 129.4,-2.8 130.5,-3.1|153.1,-4.5 152.8,-4.8 152.6,-4.2 152.4,-3.8 152,-3.5 151.4,-3 150.7,-2.7 150.9,-2.5 151.5,-2.8 151.8,-3 152.2,-3.2 152.6,-3.7 153,-4 153.1,-4.5|134.1,-1.2 134.4,-2.8 135.5,-3.4 136.3,-2.3 137.4,-1.7 138.3,-1.7 139.2,-2.1 139.9,-2.4 141,-2.6 142.7,-3.3 144.6,-3.9 145.3,-4.4 145.8,-4.9 146,-5.5 147.6,-6.1 147.9,-6.6 147,-6.7 147.2,-7.4 148.1,-8 148.7,-9.1 149.3,-9.1 149.3,-9.5 150,-9.7 149.7,-9.9 150.8,-10.3 150.7,-10.6 150,-10.7 149.8,-10.4 148.9,-10.3 147.9,-10.1 147.1,-9.5 146.6,-8.9 146,-8.1 144.7,-7.6 143.9,-7.9 143.3,-8.2 143.4,-9 142.6,-9.3 142.1,-9.2 141,-9.1 140.1,-8.3 139.1,-8.1 138.9,-8.4 137.6,-8.4 138,-7.6 138.7,-7.3 138.4,-6.2 137.9,-5.4 136,-4.5 135.2,-4.5 133.7,-3.5 133.4,-4 133,-4.1 132.8,-3.7 132.8,-3.3 132,-2.8 133.1,-2.5 133.8,-2.5 133.7,-2.2 132.2,-2.2 131.8,-1.6 130.9,-1.4 130.5,-0.9 131.9,-0.7 132.4,-0.4 134,-0.8 134.1,-1.2|125.2,1.4 124.4,0.4 123.7,0.2 122.7,0.4 121.1,0.4 120.2,0.2 120,-0.5 120.9,-1.4 121.5,-1 123.3,-0.6 123.3,-1.1 122.8,-0.9 122.4,-1.5 121.5,-1.9 122.5,-3.2 122.3,-3.5 123.2,-4.7 123.2,-5.3 122.6,-5.6 122.2,-5.3 122.7,-4.5 121.7,-4.9 121.5,-4.6 121.6,-4.2 120.9,-3.6 121,-2.6 120.3,-2.9 120.4,-4.1 120.4,-5.5 119.8,-5.7 119.4,-5.4 119.7,-4.5 119.5,-3.5 119.1,-3.5 118.8,-2.8 119.2,-2.1 119.3,-1.4 119.8,0.2 120,0.6 120.9,1.3 121.7,1 122.9,0.9 124.1,0.9 125.1,1.6 125.2,1.4|128.7,1.1 128.6,0.3 128.1,0.4 128,-0.3 128.4,-0.8 128.1,-0.9 127.7,-0.3 127.4,1 127.6,1.8 127.9,2.2 128,1.6 128.6,1.5 128.7,1.1|105.8,-5.9 104.7,-5.9 103.9,-5 102.6,-4.2 102.2,-3.6 101.4,-2.8 100.9,-2.1 100.1,-0.7 99.3,0.2 99,1 98.6,1.8 97.7,2.5 97.2,3.3 96.4,3.9 95.4,5 95.3,5.5 95.9,5.4 97.5,5.2 98.4,4.3 99.1,3.6 99.7,3.2 100.6,2.1 101.7,2.1 102.5,1.4 103.1,0.6 103.8,0.1 103.4,-0.7 104,-1.1 104.4,-1.1 104.5,-1.8 104.9,-2.3 105.6,-2.4 106.1,-3.1 105.9,-4.3 105.8,-5.9|117.9,1.8 119,0.9 117.8,0.8 117.5,0.1 117.5,-0.8 116.6,-1.5 116.5,-2.5 116.1,-4 116,-3.7 114.9,-4.1 114.5,-3.5 113.8,-3.4 113.3,-3.1 112.1,-3.5 111.7,-3 111,-3 110.2,-2.9 110.1,-1.6 109.6,-1.3 109.1,-0.5 109,0.4 109.1,1.3 109.7,2 110.4,1.7 111.2,1.9 111.4,2.7 111.8,2.9 113,3.1 113.7,3.9 114.2,4.5 114.6,4.9 115.5,5.4 116.2,6.1 116.7,6.9 117.1,6.9 117.6,6.4 117.7,6 118.3,5.7 119.2,5.4 119.1,5 118.4,5 118.6,4.5 117.9,4.1 117.3,3.2 118,2.3 117.9,1.8|126.4,8.4 126.5,7.8 126.5,7.2 126.2,6.3 125.8,7.3 125.4,6.8 125.7,6 125.4,5.6 124.2,6.2 123.9,6.9 124.2,7.4 123.6,7.8 123.3,7.4 122.8,7.5 122.1,6.9 121.9,7.2 122.3,8 122.9,8.3 123.5,8.7 123.8,8.2 124.6,8.5 124.8,9 125.5,9 125.4,9.8 126.2,9.3 126.3,8.8 126.4,8.4|81.2,6.2 80.3,6 79.9,6.8 79.7,8.2 80.1,9.8 80.8,9.3 81.3,8.6 81.8,7.5 81.6,6.5 81.2,6.2|-60.9,10.1 -61.8,10 -62,10.1 -61.7,10.4 -61.7,10.8 -61.1,10.9 -60.9,10.9 -60.9,10.1|124,10.3 123.6,9.9 123.3,9.3 123,9 122.4,9.7 122.6,10 122.8,10.3 122.9,10.9 123.5,10.9 123.3,10.3 124.1,11.2 124,10.3|118.5,9.3 117.2,8.4 117.7,9.1 118.4,9.7 119,10.4 119.5,11.4 119.7,10.6 119,10 118.5,9.3|121.9,11.9 122.5,11.6 123.1,11.6 123.1,11.2 122.6,10.7 122,10.4 122,10.9 122,11.4 121.9,11.9|125.5,12.2 125.8,11 125,11.3 125,11 125.3,10.4 124.8,10.1 124.8,10.8 124.5,10.9 124.3,11.5 124.9,11.4 124.9,11.8 124.3,12.6 125.2,12.5 125.5,12.2|121.5,13.1 121.3,12.2 120.8,12.7 120.3,13.5 121.2,13.4 121.5,13.1|121.3,18.5 121.9,18.2 122.2,18.5 122.3,18.2 122.2,17.8 122.5,17.1 122.3,16.3 121.7,15.9 121.5,15.1 121.7,14.3 122.3,14.2 122.7,14.3 124,13.8 123.9,13.2 124.2,13 124.1,12.5 123.3,13 122.9,13.6 122.7,13.2 122,13.8 121.1,13.6 120.6,13.9 120.7,14.3 121,14.5 120.7,14.8 120.6,14.4 120.1,15 119.9,15.4 119.9,16.4 120.3,16 120.4,17.6 120.7,18.5 121.3,18.5|-65.6,18.2 -65.8,18 -66.6,18 -67.2,17.9 -67.2,18.4 -67.1,18.5 -66.3,18.5 -65.8,18.4 -65.6,18.2|-76.9,17.9 -77.2,17.7 -77.8,17.9 -78.3,18.2 -78.2,18.5 -77.8,18.5 -77.6,18.5 -76.9,18.4 -76.4,18.2 -76.2,17.9 -76.9,17.9|-72.6,19.9 -71.7,19.7 -71.6,19.9 -70.8,19.9 -70.2,19.6 -70,19.6 -69.8,19.3 -69.2,19.3 -69.3,19 -68.8,19 -68.3,18.6 -68.7,18.2 -69.2,18.4 -69.6,18.4 -70,18.4 -70.1,18.2 -70.5,18.2 -70.7,18.4 -71,18.3 -71.4,17.6 -71.7,17.8 -71.7,18 -72.4,18.2 -72.8,18.1 -73.5,18.2 -73.9,18 -74.5,18.3 -74.4,18.7 -73.4,18.5 -72.7,18.4 -72.3,18.7 -72.8,19.1 -72.8,19.5 -73.4,19.6 -73.2,19.9 -72.6,19.9|110.3,18.7 109.5,18.2 108.7,18.5 108.6,19.4 109.1,19.8 110.2,20.1 110.8,20.1 111,19.7 110.6,19.3 110.3,18.7|-155.5,19.1 -155.7,18.9 -155.9,19.1 -155.9,19.3 -156.1,19.7 -156,19.8 -155.9,20 -155.9,20.2 -155.9,20.3 -155.8,20.2 -155.4,20.1 -155.2,20 -155.1,19.9 -154.8,19.5 -155.2,19.2 -155.5,19.1|-156.1,20.6 -156.4,20.6 -156.6,20.8 -156.7,20.9 -156.6,21 -156.3,20.9 -156,20.8 -156.1,20.6|-156.8,21.2 -156.8,21.1 -157.3,21.1 -157.3,21.2 -156.8,21.2|-157.7,21.3 -157.8,21.3 -158.1,21.3 -158.3,21.5 -158.3,21.6 -158,21.7 -157.9,21.7 -157.7,21.3|-159.3,22 -159.5,21.9 -159.8,22.1 -159.7,22.1 -159.6,22.2 -159.4,22.2 -159.3,22|-79.7,22.8 -79.3,22.4 -78.3,22.5 -78,22.3 -77.1,21.7 -76.5,21.2 -76.2,21.2 -75.6,21 -75.7,20.7 -74.9,20.7 -74.2,20.3 -74.3,20.1 -75,19.9 -75.6,19.9 -76.3,20 -77.8,19.9 -77.1,20.4 -77.5,20.7 -78.1,20.7 -78.5,21 -78.7,21.6 -79.3,21.6 -80.2,21.8 -80.5,22 -81.8,22.2 -82.2,22.4 -81.8,22.6 -82.8,22.7 -83.5,22.2 -83.9,22.2 -84.1,21.9 -84.5,21.8 -85,21.9 -84.4,22.2 -84.2,22.6 -83.8,22.8 -83.3,23 -82.5,23.1 -82.3,23.2 -81.4,23.1 -80.6,23.1 -79.7,22.8|-77.5,23.8 -77.8,23.7 -78,24.3 -78.4,24.6 -78.2,25.2 -77.9,25.2 -77.5,24.3 -77.5,23.8|121.2,22.8 120.7,22 120.2,22.8 120.1,23.6 120.7,24.5 121.5,25.3 122,25 121.8,24.4 121.2,22.8|-77.8,26.6 -78.9,26.4 -79,26.8 -78.5,26.9 -77.8,26.8 -77.8,26.6|-77,26.6 -77.2,25.9 -77.4,26 -77.3,26.5 -77.8,26.9 -77.8,27 -77,26.6|134.6,34.1 134.8,33.8 134.2,33.2 133.8,33.5 133.3,33.3 133,32.7 132.4,33 132.4,33.5 132.9,34.1 133.5,33.9 133.9,34.4 134.6,34.1|34.6,35.7 33.9,35.2 34,35.1 34,35 33,34.6 32.5,34.7 32.3,35.1 32.7,35.1 32.8,35.1 32.9,35.4 33.7,35.4 34.6,35.7|23.7,35.7 24.2,35.4 25,35.4 25.8,35.4 25.7,35.2 26.3,35.3 26.2,35 24.7,34.9 24.7,35.1 23.5,35.3 23.7,35.7|15.5,38.2 15.2,37.4 15.3,37.1 15.1,36.6 14.3,37 13.8,37.1 12.4,37.6 12.6,38.1 13.7,38 14.8,38.1 15.5,38.2|9.2,41.2 9.8,40.5 9.7,39.2 9.2,39.2 8.8,38.9 8.4,39.2 8.4,40.4 8.2,41 8.7,40.9 9.2,41.2|141,37.1 140.6,36.3 140.8,35.8 140.3,35.1 139,34.7 137.2,34.6 135.8,33.5 135.1,33.8 135.1,34.6 133.3,34.4 132.2,33.9 131,33.9 132,33.1 131.3,31.5 130.7,31 130.2,31.4 130.4,32.3 129.8,32.6 129.4,33.3 130.4,33.6 130.9,34.2 131.9,34.8 132.6,35.4 134.6,35.7 135.7,35.5 136.7,37.3 137.4,36.8 138.9,37.8 139.4,38.2 140.1,39.4 139.9,40.6 140.3,41.2 141.4,41.4 141.9,40 141.9,39.2 141,38.2 141,37.1|9.6,42.2 9.2,41.4 8.8,41.6 8.5,42.3 8.7,42.6 9.4,43 9.6,42.2|143.9,44.2 144.6,44 145.3,44.4 145.5,43.3 144.1,43 143.2,42 141.6,42.7 141.1,41.6 140,41.6 139.8,42.6 140.3,43.3 141.4,43.4 141.7,44.8 142,45.6 143.1,44.5 143.9,44.2|-63.7,46.5 -62.9,46.4 -62,46.4 -62.5,46 -62.9,46 -64.1,46.4 -64.4,46.7 -64,47 -63.7,46.5|-61.8,49.1 -62.3,49.1 -63.6,49.4 -64.5,49.9 -64.2,50 -62.9,49.7 -61.8,49.3 -61.8,49.1|-123.5,48.5 -124,48.4 -125.7,48.8 -126,49.2 -126.8,49.5 -127,49.8 -128.1,50 -128.4,50.5 -128.4,50.8 -127.3,50.6 -126.7,50.4 -125.8,50.3 -125.4,49.9 -124.9,49.5 -123.9,49.1 -123.5,48.5|-56.1,50.7 -56.8,49.8 -56.1,50.1 -55.5,49.9 -55.8,49.6 -54.9,49.3 -54.5,49.6 -53.5,49.2 -53.8,48.5 -53.1,48.7 -53,48.2 -52.6,47.5 -53.1,46.7 -53.5,46.6 -54.2,46.8 -54,47.6 -54.2,47.8 -55.4,46.9 -56,46.9 -55.3,47.4 -56.3,47.6 -57.3,47.6 -59.3,47.6 -59.4,47.9 -58.8,48.3 -59.2,48.5 -58.4,49.1 -57.4,50.7 -56.7,51.3 -55.9,51.6 -55.4,51.6 -55.6,51.3 -56.1,50.7|-132.7,54 -131.7,54.1 -132.1,53 -131.2,52.2 -131.6,52.2 -132.2,52.6 -132.6,53.1 -133.1,53.4 -133.2,53.9 -133.2,54.2 -132.7,54|143.6,50.7 144.7,49 143.2,49.3 142.6,47.9 143.5,46.8 143.5,46.1 142.7,46.7 142.1,46 141.9,46.8 142,47.8 141.9,48.9 142.1,49.6 142.2,51 141.6,51.9 141.7,53.3 142.6,53.8 142.2,54.2 142.7,54.4 142.9,53.7 143.3,52.7 143.2,51.8 143.6,50.7|-6.8,52.3 -8.6,51.7 -10,51.8 -9.2,52.9 -9.7,53.9 -8.3,54.7 -7.6,55.1 -6.7,55.2 -5.7,54.6 -6.2,53.9 -6,53.2 -6.8,52.3|12.7,55.6 12.1,54.8 11,55.4 10.9,55.8 12.4,56.1 12.7,55.6|-153,57.1 -154,56.7 -154.5,57 -154.7,57.5 -153.8,57.8 -153.2,58 -152.6,57.9 -152.1,57.6 -153,57.1|-3,58.6 -4.1,57.6 -3.1,57.7 -2,57.7 -2.2,56.9 -3.1,56 -2.1,55.9 -1.1,54.6 -0.4,54.5 0.2,53.3 0.5,52.9 1.7,52.7 1.6,52.1 1,51.8 1.4,51.3 0.5,50.8 -0.8,50.8 -2.5,50.5 -3,50.7 -3.6,50.2 -4.5,50.3 -5.2,50 -5.8,50.2 -4.3,51.2 -3.4,51.4 -5,51.6 -5.3,52 -4.2,52.3 -4.8,52.8 -4.6,53.5 -3.1,53.4 -2.9,54 -3.6,54.6 -4.8,54.8 -5.1,55.1 -4.7,55.5 -5,55.8 -5.6,55.3 -5.6,56.3 -6.2,56.8 -5.8,57.8 -5,58.6 -4.2,58.6 -3,58.6|-165.6,59.9 -166.2,59.8 -166.8,59.9 -167.5,60.2 -166.5,60.4 -165.7,60.3 -165.6,59.9|-79.3,62.2 -79.7,61.6 -80.1,61.7 -80.4,62 -80.3,62.1 -79.9,62.4 -79.5,62.4 -79.3,62.2|-81.9,62.7 -83.1,62.2 -83.8,62.2 -84,62.5 -83.2,62.9 -81.9,62.9 -81.9,62.7|-171.7,63.8 -171.1,63.6 -170.5,63.7 -169.7,63.4 -168.7,63.3 -168.8,63.2 -169.5,63 -170.3,63.2 -170.7,63.4 -171.6,63.3 -171.8,63.4 -171.7,63.8|-85.2,65.7 -85,65.2 -84.5,65.4 -83.9,65.1 -82.8,64.8 -81.6,64.5 -81.6,64 -80.8,64.1 -80.1,63.7 -81,63.4 -82.5,63.7 -83.1,64.1 -84.1,63.6 -85.5,63.1 -85.9,63.6 -87.2,63.5 -86.4,64 -86.2,64.8 -85.9,65.7 -85.2,65.7|-14.5,66.5 -14.7,65.8 -13.6,65.1 -14.9,64.4 -17.8,63.7 -18.7,63.5 -20,63.6 -22.8,64 -21.8,64.4 -24,64.9 -22.2,65.1 -22.2,65.4 -24.3,65.6 -23.7,66.3 -22.1,66.4 -20.6,65.7 -19.1,66.3 -17.8,66 -16.2,66.5 -14.5,66.5|-75.9,67.1 -77,67.1 -77.2,67.6 -76.8,68.1 -75.9,68.3 -75.1,68 -75.1,67.6 -75.2,67.4 -75.9,67.1|-180,69 -177.5,68.2 -174.9,67.2 -175,66.6 -174.3,66.3 -174.6,67.1 -171.9,66.9 -169.9,66 -170.9,65.5 -172.5,65.4 -172.6,64.5 -173,64.3 -173.9,64.3 -174.7,64.6 -176,64.9 -176.2,65.4 -177.2,65.5 -178.4,65.4 -178.9,65.7 -178.7,66.1 -179.9,65.9 -179.4,65.4 -180,65 180,65 178.7,64.5 177.4,64.6 178.3,64.1 178.9,63.3 179.4,63 179.5,62.6 179.2,62.3 177.4,62.5 174.6,61.8 173.7,61.7 172.1,60.9 170.7,60.3 170.3,59.9 168.9,60.6 166.3,59.8 165.8,60.2 164.9,59.7 163.5,59.9 163.2,59.2 162,58.2 162.1,57.8 163.2,57.6 163.1,56.2 162.1,56.1 161.7,55.3 162.1,54.9 160.4,54.3 160,53.2 158.5,53 158.2,51.9 156.8,51 156.4,51.7 156,53.2 155.4,55.4 155.9,56.8 156.8,57.4 156.8,57.8 158.4,58.1 160.1,59.3 161.9,60.3 163.7,61.1 164.5,62.6 163.3,62.5 162.7,61.6 160.1,60.5 159.3,61.8 156.7,61.4 154.2,59.8 155,59.1 152.8,58.9 151.3,58.8 151.3,59.5 149.8,59.7 148.5,59.2 145.5,59.3 142.2,59 139,57.1 135.1,54.7 136.7,54.6 137.2,54 138.2,53.8 138.8,54.3 139.9,54.2 141.3,53.1 141.4,52.2 140.6,51.2 140.5,50 140.1,48.4 138.6,47 138.2,46.3 136.9,45.1 135.5,44 134.9,43.4 133.5,42.8 132.9,42.8 132.3,43.3 130.9,42.6 130.8,42.2 130.4,42.3 130,41.9 129.7,41.6 129.7,40.9 129.2,40.7 129,40.5 128.6,40.2 128,40 127.5,39.8 127.5,39.3 127.4,39.2 127.8,39.1 128.4,38.6 129.2,37.4 129.5,36.8 129.5,35.6 129.1,35.1 128.2,34.9 127.4,34.5 126.5,34.4 126.4,34.9 126.6,35.7 126.1,36.7 126.9,36.9 126.2,37.7 125.7,37.9 125.6,37.8 125.3,37.7 125.2,37.9 125,37.9 124.7,38.1 125,38.5 125.2,38.7 125.1,38.8 125.4,39.4 125.3,39.6 124.7,39.7 124.3,39.9 122.9,39.6 122.1,39.2 121.1,38.9 121.6,39.4 121.4,39.8 122.2,40.4 121.6,40.9 120.8,40.6 119.6,39.9 119,39.3 118,39.2 117.5,38.7 118.1,38.1 118.9,37.9 118.9,37.4 119.7,37.2 120.8,37.9 121.7,37.5 122.4,37.5 122.5,36.9 121.1,36.7 120.6,36.1 119.7,35.6 119.2,34.9 120.2,34.4 120.6,33.4 121.2,32.5 121.9,31.7 121.9,30.9 121.3,30.7 121.5,30.1 122.1,29.8 121.9,29 121.7,28.2 121.1,28.1 120.4,27.1 119.6,25.7 118.7,24.5 117.3,23.6 115.9,22.8 114.8,22.7 114.2,22.2 113.8,22.5 113.2,22.1 111.8,21.6 110.8,21.4 110.4,20.3 109.9,20.3 109.6,21 109.9,21.4 108.5,21.7 108,21.6 106.7,20.7 105.9,19.8 105.7,19.1 106.4,18 107.4,16.7 108.3,16.1 108.9,15.3 109.3,13.4 109.2,11.7 108.4,11 107.2,10.4 106.4,9.5 105.2,8.6 104.8,9.2 105.1,9.9 104.3,10.5 103.5,10.6 103.1,11.2 102.6,12.2 101.7,12.6 100.8,12.6 101,13.4 100.1,13.4 100,12.3 99.5,10.8 99.2,10 99.2,9.2 99.9,9.2 100.3,8.3 100.5,7.4 101,6.9 101.6,6.7 102.1,6.2 102.4,6.1 103,5.5 103.4,4.9 103.4,4.2 103.3,3.7 103.4,3.4 103.5,2.8 103.9,2.5 104.2,1.6 104.2,1.3 103.5,1.2 102.6,2 101.4,2.8 101.3,3.3 100.7,3.9 100.6,4.8 100.2,5.3 100.3,6 100.1,6.5 99.7,6.8 99.5,7.3 99,7.9 98.5,8.4 98.3,7.8 98.1,8.3 98.3,9 98.6,9.9 98.5,10.7 98.8,11.4 98.4,12 98.5,13.1 98.1,13.6 97.8,14.8 97.6,16.1 97.2,16.9 96.5,16.4 95.4,15.7 94.8,15.8 94.2,16 94.5,17.3 94.3,18.2 93.5,19.4 93.7,19.7 93.1,19.9 92.4,20.7 92.1,21.2 92,21.7 91.8,22.2 91.4,22.8 90.5,22.8 90.6,22.4 90.3,21.8 89.8,22 89.7,21.9 89.4,22 89,22.1 88.9,21.7 88.2,21.7 87,21.5 87,20.7 86.5,20.2 85.1,19.5 83.9,18.3 83.2,17.7 82.2,17 82.2,16.6 81.7,16.3 80.8,16 80.3,15.9 80,15.1 80.2,13.8 80.3,13 79.9,12.1 79.9,10.4 79.3,10.3 78.9,9.5 79.2,9.2 78.3,8.9 77.9,8.3 77.5,8 76.6,8.9 76.1,10.3 75.7,11.3 75.4,11.8 74.9,12.7 74.6,14 74.4,14.6 73.5,16 73.1,17.9 72.8,19.2 72.8,20.4 72.6,21.4 71.2,20.8 70.5,20.9 69.2,22.1 69.6,22.5 69.3,22.8 68.2,23.7 67.4,23.9 67.1,24.7 66.4,25.4 64.5,25.2 62.9,25.2 61.5,25.1 59.6,25.4 58.5,25.6 57.4,25.7 57,27 56.5,27.1 55.7,27 54.7,26.5 53.5,26.8 52.5,27.6 51.5,27.9 50.9,28.8 50.1,30.1 49.6,30 48.9,30.3 48.6,29.9 48,30 48.2,29.5 48.1,29.3 48.4,28.6 48.8,27.7 49.3,27.5 49.5,27.1 50.2,26.7 50.2,26.3 50.1,25.9 50.2,25.6 50.5,25.3 50.7,25 50.8,24.8 50.7,25.5 51,26 51.3,26.1 51.6,25.8 51.6,25.2 51.4,24.6 51.6,24.2 51.8,24.3 51.8,24 52.6,24.2 53.4,24.2 54,24.1 54.7,24.8 55.4,25.4 56.1,26.1 56.4,26.4 56.5,26.3 56.4,25.9 56.3,25.7 56.4,24.9 56.8,24.2 57.4,23.9 58.1,23.7 58.7,23.6 59.2,23 59.4,22.7 59.8,22.5 59.8,22.3 59.4,21.7 59.3,21.4 58.9,21.1 58.5,20.4 58,20.5 57.8,20.2 57.7,19.7 57.8,19.1 57.7,18.9 57.2,18.9 56.6,18.6 56.5,18.1 56.3,17.9 55.7,17.9 55.3,17.6 55.3,17.2 54.8,16.9 54.2,17 53.6,16.7 53.1,16.7 52.4,16.4 52.2,15.9 52.2,15.6 51.2,15.2 49.6,14.7 48.7,14 48.2,13.9 47.9,14 47.4,13.6 46.7,13.4 45.9,13.3 45.6,13.3 45.4,13 45.1,13 45,12.7 44.5,12.7 44.2,12.6 43.5,12.6 43.2,13.2 43.3,13.8 43.1,14.1 42.9,14.8 42.6,15.2 42.8,15.3 42.7,15.7 42.8,15.9 42.8,16.3 42.7,16.8 42.3,17.1 42.3,17.5 41.8,17.8 41.2,18.7 40.9,19.5 40.2,20.2 39.8,20.3 39.1,21.3 39,22 39.1,22.6 38.5,23.7 38,24.1 37.5,24.3 37.2,24.9 37.2,25.1 36.9,25.6 36.6,25.8 36.3,26.6 35.6,27.4 35.1,28.1 34.6,28.1 34.8,28.6 34.8,29 35,29.4 34.9,29.5 34.6,29.1 34.4,28.3 34.2,27.8 33.9,27.6 33.6,28 33.1,28.4 32.4,29.9 32.3,29.8 32.7,28.7 33.3,27.7 34.1,26.1 34.5,25.6 34.8,25 35.7,23.9 35.5,23.8 35.5,23.1 36.7,22.2 36.9,22 37.2,21 37,20.8 37.1,19.8 37.5,18.6 37.9,18.4 38.4,18 39,16.8 39.3,15.9 39.8,15.4 41.2,14.5 41.7,13.9 42.3,13.3 42.6,13 43.1,12.7 43.3,12.4 43.3,12 42.7,11.7 43.1,11.5 43.5,11.3 43.7,10.9 44.1,10.4 44.6,10.4 45.6,10.7 46.6,10.8 47.5,11.1 48,11.2 48.4,11.4 48.9,11.4 49.3,11.4 49.7,11.6 50.3,11.7 50.7,12 51.1,12 51.1,11.7 51,11.2 51,10.6 50.8,10.3 50.6,9.2 50.1,8.1 49.5,6.8 48.6,5.3 47.7,4.2 46.6,2.9 45.6,2 44.1,1.1 43.1,0.3 42,-0.9 41.8,-1.4 41.6,-1.7 40.9,-2.1 40.6,-2.5 40.3,-2.6 40.1,-3.3 39.8,-3.7 39.6,-4.3 39.2,-4.7 38.7,-5.9 38.8,-6.5 39.4,-6.8 39.5,-7.1 39.2,-7.7 39.3,-8 39.2,-8.5 39.5,-9.1 40,-10.1 40.3,-10.3 40.5,-10.8 40.4,-11.8 40.6,-12.6 40.6,-14.2 40.8,-14.7 40.5,-15.4 40.1,-16.1 39.5,-16.7 38.5,-17.1 37.4,-17.6 36.3,-18.7 35.9,-18.8 35.2,-19.6 34.8,-19.8 34.7,-20.5 35.2,-21.3 35.4,-21.8 35.4,-22.1 35.6,-22.1 35.5,-23.1 35.4,-23.5 35.6,-23.7 35.5,-24.1 35,-24.5 34.2,-24.8 33,-25.4 32.6,-25.7 32.7,-26.1 32.9,-26.2 32.8,-26.7 32.6,-27.5 32.5,-28.3 32.2,-28.8 31.5,-29.3 31.3,-29.4 30.9,-29.9 30.6,-30.4 30.1,-31.1 28.9,-32.2 28.2,-32.8 27.5,-33.2 26.4,-33.6 25.9,-33.7 25.8,-33.9 25.2,-33.8 24.7,-34 23.6,-33.8 23,-33.9 22.6,-33.9 21.5,-34.3 20.7,-34.4 20.1,-34.8 19.6,-34.8 19.2,-34.5 18.9,-34.4 18.4,-34 18.4,-34.1 18.2,-33.9 18.3,-33.3 17.9,-32.6 18.2,-32.4 18.2,-31.7 17.6,-30.7 17.1,-29.9 16.3,-28.6 15.6,-27.8 15.2,-27.1 15,-26.1 14.7,-25.4 14.4,-23.9 14.4,-22.7 14.3,-22.1 13.9,-21.7 13.4,-20.9 12.8,-19.7 12.6,-19 11.8,-18.1 11.7,-17.3 11.6,-16.7 11.8,-15.8 12.1,-14.9 12.2,-14.4 12.5,-13.5 12.7,-13.1 13.3,-12.5 13.6,-12 13.7,-11.3 13.7,-10.7 13.4,-10.4 13.1,-9.8 12.9,-9.2 12.9,-9 13.2,-8.6 12.9,-7.6 12.7,-6.9 12.2,-6.3 12.3,-6.1 12.2,-5.8 11.9,-5 11.1,-4 10.1,-3 9.4,-2.1 8.8,-1.1 8.8,-0.8 9,-0.5 9.3,0.3 9.5,1 9.3,1.2 9.6,2.3 9.8,3.1 9.4,3.7 8.9,3.9 8.7,4.4 8.5,4.5 8.5,4.8 7.5,4.4 7.1,4.5 6.7,4.2 5.9,4.3 5.4,4.9 5,5.6 4.3,6.3 3.6,6.3 2.7,6.3 1.9,6.1 1.1,5.9 -0.5,5.3 -1.1,5 -2,4.7 -2.9,5 -3.3,5 -4,5.2 -4.6,5.2 -5.8,5 -6.5,4.7 -7.5,4.3 -7.7,4.4 -8,4.4 -9,4.8 -9.9,5.6 -10.8,6.1 -11.4,6.8 -11.7,6.9 -12.4,7.3 -12.9,7.8 -13.1,8.2 -13.2,8.9 -13.7,9.5 -14.1,9.9 -14.3,10 -14.6,10.2 -14.7,10.7 -14.8,10.9 -15.1,11 -15.7,11.5 -16.1,11.5 -16.3,11.8 -16.3,12 -16.6,12.2 -16.7,12.4 -16.8,13.2 -16.7,13.6 -17.1,14.4 -17.6,14.7 -17.2,14.9 -16.7,15.6 -16.5,16.1 -16.6,16.7 -16.3,17.2 -16.1,18.1 -16.3,19.1 -16.4,19.6 -16.3,20.1 -16.5,20.6 -17.1,21 -17,21.4 -17,21.9 -16.6,22.2 -16.3,22.7 -16.3,23 -16,23.7 -15.4,24.4 -15.1,24.5 -14.8,25.1 -14.8,25.6 -14.4,26.3 -13.8,26.6 -13.1,27.6 -12.6,28 -11.7,28.1 -10.9,28.8 -10.4,29.1 -9.6,29.9 -9.8,31.2 -9.4,32 -9.3,32.6 -8.7,33.2 -7.7,33.7 -6.9,34.1 -6.2,35.1 -5.9,35.8 -5.2,35.8 -4.6,35.3 -3.6,35.4 -2.6,35.2 -2.2,35.2 -1.2,35.7 -0.1,35.9 0.5,36.3 1.5,36.6 3.2,36.8 4.8,36.9 5.3,36.7 6.3,37.1 7.3,37.1 7.7,36.9 8.4,36.9 9.5,37.4 10.2,37.2 10.2,36.7 11,37.1 11.1,36.9 10.6,36.4 10.6,35.9 10.9,35.7 10.8,34.8 10.2,34.3 10.3,33.8 10.9,33.8 11.1,33.3 11.5,33.1 12.7,32.8 13.1,32.9 13.9,32.7 15.2,32.3 15.7,31.4 16.6,31.2 18,30.8 19.1,30.3 19.6,30.5 20.1,31 19.8,31.8 20.1,32.2 20.9,32.7 21.5,32.8 22.9,32.6 23.2,32.2 23.6,32.2 23.9,32 24.9,31.9 25.2,31.6 26.5,31.6 27.5,31.3 28.4,31 28.9,30.9 29.7,31.2 30.1,31.5 31,31.6 31.7,31.4 32,30.9 32.2,31.3 33,31 33.8,31 34.3,31.2 34.6,31.5 34.5,31.6 34.8,32.1 35,32.8 35.1,33.1 35.5,33.9 36,34.6 35.9,35.4 36.1,35.8 35.8,36.3 36.2,36.7 35.6,36.6 34.7,36.8 34,36.2 32.5,36.1 31.7,36.6 30.6,36.7 30.4,36.3 29.7,36.1 28.7,36.7 27.6,36.7 27,37.7 26.3,38.2 26.8,39 26.2,39.5 27.3,40.4 28.8,40.5 29.2,41.2 31.1,41.1 32.3,41.7 33.5,42 35.2,42 36.9,41.3 38.3,40.9 39.5,41.1 40.4,41 41.6,41.5 41.7,42 41.5,42.6 40.9,43 40.3,43.1 40,43.4 38.7,44.3 37.5,44.7 36.7,45.2 37.4,45.4 38.2,46.2 37.7,46.6 39.1,47 39.1,47.3 38.2,47.1 37.4,47 36.8,46.7 35.8,46.6 35,46.3 35,45.7 35.5,45.4 36.5,45.5 36.3,45.1 35.2,44.9 33.9,44.4 33.3,44.6 33.5,45 32.5,45.3 32.6,45.5 33.6,45.9 33.3,46.1 31.7,46.3 31.7,46.7 30.7,46.6 30.4,46 29.6,45.3 29.6,45 29.1,44.8 28.8,44.9 28.6,43.7 28,43.3 27.7,42.6 28,42 28.1,41.6 29,41.3 28.8,41.1 27.6,41 27.2,40.7 26.4,40.2 26,40.6 26.1,40.8 25.4,40.9 24.9,40.9 23.7,40.7 24.4,40.1 23.9,40 23.3,40 22.8,40.5 22.6,40.3 22.9,39.7 23.4,39.2 23,39 23.5,38.5 24,38.2 24,37.7 23.1,37.9 23.4,37.4 22.8,37.3 23.2,36.4 22.5,36.4 21.7,36.8 21.3,37.6 21.1,38.3 20.7,38.8 20.2,39.3 20.2,39.6 20,39.7 20,39.9 19.4,40.3 19.3,40.7 19.4,41.4 19.5,41.7 19.4,41.9 19.2,42 18.9,42.3 18.4,42.5 17.5,42.8 16.9,43.2 16,43.5 15.2,44.2 15.4,44.3 14.9,44.7 14.9,45.1 14.3,45.2 14,44.8 13.7,45.1 13.7,45.5 13.9,45.6 13.1,45.7 12.3,45.4 12.4,44.9 12.3,44.6 12.6,44.1 13.5,43.6 14,42.8 15.1,42 15.9,42 16.2,41.7 15.9,41.5 16.8,41.2 17.5,40.9 18.4,40.4 18.5,40.2 18.3,39.8 17.7,40.3 16.9,40.4 16.5,39.8 17.2,39.4 17.1,38.9 16.6,38.8 16.1,38 15.7,37.9 15.7,38.2 15.9,38.8 16.1,39 15.7,39.5 15.4,40 15,40.2 14.7,40.6 14.1,40.8 13.6,41.2 12.9,41.3 12.1,41.7 11.2,42.4 10.5,42.9 10.2,43.9 9.7,44 8.9,44.4 8.4,44.2 7.8,43.8 7.4,43.7 6.5,43.1 4.6,43.4 3.1,43.1 3,42.5 3,41.9 2.1,41.2 0.8,41 0.7,40.7 0.1,40.1 -0.3,39.3 0.1,38.7 -0.5,38.3 -0.7,37.6 -1.4,37.4 -2.1,36.7 -3.4,36.7 -4.4,36.7 -5,36.3 -5.4,35.9 -5.9,36 -6.2,36.4 -6.5,36.9 -7.5,37.1 -7.9,36.8 -8.4,37 -8.9,36.9 -8.7,37.7 -8.8,38.3 -9.3,38.4 -9.5,38.7 -9.4,39.4 -9,39.8 -9,40.2 -8.8,40.8 -8.8,41.2 -9,41.5 -9,41.9 -9,42.6 -9.4,43 -8,43.7 -6.8,43.6 -5.4,43.6 -4.3,43.4 -3.5,43.5 -1.9,43.4 -1.4,44 -1.2,46 -2.2,47.1 -3,47.6 -4.5,48 -4.6,48.7 -3.3,48.9 -1.6,48.6 -1.9,49.8 -1,49.3 1.3,50.1 1.6,50.9 2.5,51.1 3.3,51.3 3.8,51.6 4.7,53.1 6.1,53.5 6.9,53.5 7.1,53.7 7.9,53.7 8.1,53.5 8.8,54 8.6,54.4 8.5,55 8.1,55.5 8.1,56.5 8.3,56.8 8.5,57.1 9.4,57.2 9.8,57.4 10.6,57.7 10.5,57.2 10.3,56.9 10.4,56.6 10.9,56.5 10.7,56.1 10.4,56.2 9.6,55.5 9.9,55 9.9,54.6 10.9,54.4 10.9,54 12,54.2 12.5,54.5 13.6,54.1 14.1,53.8 14.8,54.1 16.4,54.5 17.6,54.9 18.6,54.7 18.7,54.4 19.7,54.4 19.9,54.9 21.3,55.2 21.1,56 21.1,56.8 21.6,57.4 22.5,57.8 23.3,57 24.1,57 24.3,57.8 24.4,58.4 24.1,58.3 23.4,58.6 23.3,59.2 24.6,59.5 25.9,59.6 26.9,59.4 28,59.5 29.1,60 28.1,60.5 26.3,60.4 24.5,60.1 22.9,59.8 22.3,60.4 21.3,60.7 21.5,61.7 21.1,62.6 21.5,63.2 22.4,63.8 24.7,64.9 25.4,65.1 25.3,65.5 23.9,66 22.2,65.7 21.2,65 21.4,64.4 19.8,63.6 17.8,62.7 17.1,61.3 17.8,60.6 18.8,60.1 17.9,59 16.8,58.7 16.4,57 15.9,56.1 14.7,56.2 14.1,55.4 12.9,55.4 12.6,56.3 11.8,57.4 11,58.9 10.4,59.5 8.4,58.3 7.1,58.1 5.7,58.6 5.3,59.7 5,62 5.9,62.6 8.6,63.5 10.5,64.5 12.4,65.9 14.8,67.8 16.4,68.6 19.2,69.8 21.4,70.3 23,70.2 24.5,71 26.4,71 28.2,71.2 31.3,70.5 30,70.2 31.1,69.6 32.1,69.9 33.8,69.3 36.5,69.1 40.3,67.9 41.1,67.5 41.1,66.8 40,66.3 38.4,66 33.9,66.8 33.2,66.6 34.8,65.9 34.9,64.4 36.2,64.1 37,63.9 37.1,64.3 36.5,64.8 37.2,65.1 39.6,64.5 40.4,64.8 39.8,65.5 42.1,66.5 43,66.4 44,66.1 44.5,66.8 43.7,67.4 44.2,68 43.5,68.6 46.3,68.2 46.8,67.7 45.6,67.6 45.6,67 46.3,66.7 47.9,66.9 48.1,67.5 50.2,68 53.7,68.9 54.5,68.8 53.5,68.2 54.7,68.1 55.4,68.4 57.3,68.5 58.8,68.9 59.9,68.3 61.1,68.9 60,69.5 60.6,69.9 63.5,69.5 64.9,69.2 68.5,68.1 69.2,68.6 68.2,69.1 68.1,69.4 66.9,69.5 67.3,69.9 66.7,70.7 66.7,71 68.5,71.9 69.2,72.8 69.9,73 72.6,72.8 72.8,72.2 71.8,71.4 72.5,71.1 72.8,70.4 72.6,69 73.7,68.4 73.2,67.7 71.3,66.3 72.4,66.2 72.8,66.5 73.9,66.8 74.2,67.3 75.1,67.8 74.5,68.3 74.9,69 73.8,69.1 73.6,69.6 74.4,70.6 73.1,71.4 74.9,72.1 74.7,72.8 75.2,72.9 75.7,72.3 75.3,71.3 76.4,71.2 75.9,71.9 77.6,72.3 79.7,72.3 81.5,71.7 80.6,72.6 80.5,73.6 82.3,73.9 84.7,73.8 86.8,73.9 86,74.5 87.2,75.1 88.3,75.1 90.3,75.6 92.9,75.8 93.2,76 95.9,76.1 96.7,75.9 98.9,76.4 100.8,76.4 101,76.9 102,77.3 104.4,77.7 106.1,77.4 104.7,77.1 107,77 107.2,76.5 108.2,76.7 111.1,76.7 113.3,76.2 114.1,75.8 113.9,75.3 112.8,75 110.2,74.5 109.4,74.2 110.6,74 112.1,73.8 113,74 113.5,73.3 114,73.6 115.6,73.8 118.8,73.6 119,73.1 123.2,73 123.3,73.7 125.4,73.6 127,73.6 128.6,73 129.1,72.4 128.5,72 129.7,71.2 131.3,70.8 132.3,71.8 133.9,71.4 135.6,71.7 137.5,71.3 138.2,71.6 139.9,71.5 139.1,72.4 140.5,72.8 149.5,72.2 150.4,71.6 153,70.8 157,71 159,70.9 159.8,70.5 159.7,69.7 160.9,69.4 162.3,69.6 164.1,69.7 165.9,69.5 167.8,69.6 169.6,68.7 170.8,69 170,69.7 170.5,70.1 173.6,69.8 175.7,69.9 178.6,69.4 -180,69|-95.6,69.1 -96.3,68.8 -97.6,69.1 -98.4,69 -99.8,69.4 -98.9,69.7 -98.2,70.1 -97.2,69.9 -96.6,69.7 -96.3,69.5 -95.6,69.1|-180,71.5 180,70.8 178.9,70.8 178.7,71.1 -180,71.5|-180,71.5 -179.9,71.6 -179,71.6 -177.6,71.3 -177.7,71.1 -178.7,70.9 -180,70.8 -180,71.5|-90.5,69.5 -90.5,68.5 -89.2,69.3 -88,68.6 -88.3,67.9 -87.3,67.2 -86.3,67.9 -85.6,68.8 -85.5,69.9 -84.1,69.8 -82.6,69.7 -81.3,69.2 -81.2,68.7 -82,68.1 -81.3,67.6 -81.4,67.1 -83.3,66.4 -84.7,66.3 -85.8,66.6 -86.1,66.1 -87,65.2 -87.3,64.8 -88.5,64.1 -89.9,64 -90.7,63.6 -90.8,63 -91.9,62.8 -93.2,62 -94.2,60.9 -94.6,60.1 -94.7,58.9 -93.2,58.8 -92.8,57.8 -92.3,57.1 -90.9,57.3 -89,56.9 -88,56.5 -87.3,56 -86.1,55.7 -85,55.3 -83.4,55.2 -82.3,55.1 -82.4,54.3 -82.1,53.3 -81.4,52.2 -79.9,51.2 -79.1,51.5 -78.6,52.6 -79.1,54.1 -79.8,54.7 -78.2,55.1 -77.1,55.8 -76.5,56.5 -76.6,57.2 -77.3,58.1 -78.5,58.8 -77.3,59.9 -77.8,60.8 -78.1,62.3 -77.4,62.6 -75.7,62.3 -74.7,62.2 -73.8,62.4 -72.9,62.1 -71.7,61.5 -71.4,61.1 -69.6,61.1 -69.6,60.2 -69.3,59 -68.4,58.8 -67.7,58.2 -66.2,58.8 -65.2,59.9 -64.6,60.3 -63.8,59.4 -62.5,58.2 -61.4,57 -61.8,56.3 -60.5,55.8 -59.6,55.2 -58,54.9 -57.3,54.6 -56.9,53.8 -56.2,53.6 -55.8,53.3 -55.7,52.1 -56.4,51.8 -57.1,51.4 -58.8,51.1 -60,50.2 -61.7,50.1 -63.9,50.3 -65.4,50.3 -66.4,50.2 -67.2,49.5 -68.5,49.1 -70,47.7 -71.1,46.8 -70.3,47 -68.7,48.3 -66.6,49.1 -65.1,49.2 -64.2,48.7 -65.1,48.1 -64.8,47 -64.5,46.2 -63.2,45.7 -61.5,45.9 -60.5,47 -60.5,46.3 -59.8,45.9 -61,45.3 -63.3,44.7 -64.2,44.3 -65.4,43.5 -66.1,43.6 -66.2,44.5 -64.4,45.3 -66,45.3 -67.1,45.1 -67,44.8 -68,44.3 -69.1,44 -70.1,43.7 -70.7,43 -70.8,42.9 -70.8,42.3 -70.5,41.8 -70.1,41.8 -70.2,42.1 -69.9,41.9 -70,41.6 -70.6,41.5 -71.1,41.5 -71.9,41.3 -72.3,41.3 -72.9,41.2 -73.7,40.9 -72.2,41.1 -71.9,40.9 -73.3,40.6 -74,40.6 -74,40.8 -74.3,40.5 -74,40.4 -74.2,39.7 -74.9,38.9 -75,39.2 -75.2,39.2 -75.5,39.5 -75.3,39 -75.1,38.8 -75.1,38.4 -75.4,38 -75.9,37.2 -76,37.3 -75.7,37.9 -76.2,38.3 -76.4,39.1 -76.5,38.7 -76.3,38.1 -77,38.2 -76.3,37.9 -76.3,37 -76,36.9 -75.9,36.6 -75.7,35.6 -76.4,34.8 -77.4,34.5 -78.1,33.9 -78.6,33.9 -79.1,33.5 -79.2,33.2 -80.3,32.5 -80.9,32 -81.3,31.4 -81.5,30.7 -81.3,30 -81,29.2 -80.5,28.5 -80.5,28 -80.1,26.9 -80.1,26.2 -80.1,25.8 -80.4,25.2 -80.7,25.1 -81.2,25.2 -81.3,25.6 -81.7,25.9 -82.2,26.7 -82.7,27.5 -82.9,27.9 -82.7,28.6 -82.9,29.1 -83.7,29.9 -84.1,30.1 -85.1,29.6 -85.3,29.7 -85.8,30.2 -86.4,30.4 -87.5,30.3 -88.4,30.4 -89.2,30.3 -89.6,30.2 -89.4,29.9 -89.4,29.5 -89.2,29.3 -89.4,29.2 -89.8,29.3 -90.2,29.1 -90.9,29.1 -91.6,29.7 -92.5,29.6 -93.2,29.8 -93.8,29.7 -94.7,29.5 -95.6,28.7 -96.6,28.3 -97.1,27.8 -97.4,27.4 -97.4,26.7 -97.3,26.2 -97.1,25.9 -97.5,25 -97.7,24.3 -97.8,22.9 -97.9,22.4 -97.7,21.9 -97.4,21.4 -97.2,20.6 -96.5,19.9 -96.3,19.3 -95.9,18.8 -94.8,18.6 -94.4,18.1 -93.5,18.4 -92.8,18.5 -92,18.7 -91.4,18.9 -90.8,19.3 -90.5,19.9 -90.5,20.7 -90.3,21 -89.6,21.3 -88.5,21.5 -87.7,21.5 -87.1,21.5 -86.8,21.3 -86.8,20.8 -87.4,20.3 -87.6,19.6 -87.4,19.5 -87.6,19 -87.8,18.3 -88.1,18.5 -88.3,18.5 -88.3,18.4 -88.1,18.3 -88.1,18.1 -88.3,17.6 -88.2,17.5 -88.3,17.1 -88.2,17 -88.4,16.5 -88.6,16.3 -88.7,16.2 -88.9,15.9 -88.6,15.7 -88.5,15.9 -88.2,15.7 -88.1,15.7 -87.9,15.9 -87.6,15.9 -87.5,15.8 -87.4,15.8 -86.9,15.8 -86.4,15.8 -86.1,15.9 -86,16 -85.7,16 -85.4,15.9 -85.2,15.9 -85,16 -84.5,15.9 -84.4,15.8 -84.1,15.6 -83.8,15.4 -83.4,15.3 -83.1,15 -83.2,14.9 -83.3,14.7 -83.2,14.3 -83.4,14 -83.5,13.6 -83.6,13.1 -83.5,12.9 -83.5,12.4 -83.6,12.3 -83.7,11.9 -83.7,11.6 -83.9,11.4 -83.8,11.1 -83.7,10.9 -83.4,10.4 -83,10 -82.5,9.6 -82.2,9.2 -82.2,9 -81.8,9 -81.7,9 -81.4,8.8 -80.9,8.9 -80.5,9.1 -79.9,9.3 -79.6,9.6 -79,9.6 -79.1,9.5 -78.5,9.4 -78.1,9.2 -77.7,8.9 -77.4,8.7 -76.8,8.6 -76.1,9.3 -75.7,9.4 -75.7,9.8 -75.5,10.6 -74.9,11.1 -74.3,11.1 -74.2,11.3 -73.4,11.2 -72.6,11.7 -72.2,12 -71.8,12.4 -71.4,12.4 -71.1,12.1 -71.3,11.8 -71.4,11.5 -71.9,11.4 -71.6,11 -71.6,10.4 -72.1,9.9 -71.7,9.1 -71.3,9.1 -71,9.9 -71.4,10.2 -71.4,11 -70.2,11.4 -70.3,11.8 -69.9,12.2 -69.6,11.5 -68.9,11.4 -68.2,10.9 -68.2,10.6 -67.3,10.5 -66.2,10.6 -65.7,10.2 -64.9,10.1 -64.3,10.4 -64.3,10.6 -63.1,10.7 -61.9,10.7 -62.7,10.4 -62.4,9.9 -61.6,9.9 -60.8,9.4 -60.7,8.6 -60.2,8.6 -59.8,8.4 -59.1,8 -58.5,7.3 -58.5,6.8 -58.1,6.8 -57.5,6.3 -57.1,6 -55.9,5.8 -55.8,6 -55,6 -54,5.8 -53.6,5.6 -52.9,5.4 -51.8,4.6 -51.7,4.2 -51.3,4.2 -51.1,3.6 -50.5,1.9 -50,1.7 -49.9,1 -50.7,0.2 -50.4,-0.1 -48.6,-0.2 -48.6,-1.2 -47.8,-0.6 -46.6,-0.9 -44.9,-1.6 -44.4,-2.1 -44.6,-2.7 -43.4,-2.4 -41.5,-2.9 -40,-2.9 -38.5,-3.7 -37.2,-4.8 -36.5,-5.1 -35.6,-5.1 -35.2,-5.5 -34.9,-6.7 -34.7,-7.3 -35.1,-9 -35.6,-9.6 -37,-11 -37.7,-12.2 -38.4,-13 -38.7,-13.1 -39,-13.8 -38.9,-15.7 -39.2,-17.2 -39.3,-17.9 -39.6,-18.3 -39.8,-19.6 -40.8,-20.9 -40.9,-21.9 -41.8,-22.4 -42,-23 -43.1,-23 -44.6,-23.4 -45.4,-23.8 -46.5,-24.1 -47.6,-24.9 -48.5,-25.9 -48.6,-26.6 -48.5,-27.2 -48.7,-28.2 -48.9,-28.7 -49.6,-29.2 -50.7,-31 -51.6,-31.8 -52.3,-32.2 -52.7,-33.2 -53.4,-33.8 -53.8,-34.4 -54.9,-35 -55.7,-34.8 -56.2,-34.9 -57.1,-34.4 -57.8,-34.5 -58.4,-33.9 -58.5,-34.4 -57.2,-35.3 -57.4,-36 -56.7,-36.4 -56.8,-36.9 -57.7,-38.2 -59.2,-38.7 -61.2,-38.9 -62.3,-38.8 -62.1,-39.4 -62.3,-40.2 -62.1,-40.7 -62.7,-41 -63.8,-41.2 -64.7,-40.8 -65.1,-41.1 -65,-42.1 -64.3,-42.4 -63.8,-42 -63.5,-42.6 -64.4,-42.9 -65.2,-43.5 -65.3,-44.5 -65.6,-45 -66.5,-45 -67.3,-45.6 -67.6,-46.3 -66.6,-47 -65.6,-47.2 -66,-48.1 -67.2,-48.7 -67.8,-49.9 -68.7,-50.3 -69.1,-50.7 -68.8,-51.8 -68.2,-52.4 -68.6,-52.3 -69.5,-52.3 -69.9,-52.5 -70.8,-52.9 -71,-53.8 -71.4,-53.9 -72.6,-53.5 -73.7,-52.8 -74.9,-52.3 -75.3,-51.6 -75,-51 -75.5,-50.4 -75.6,-48.7 -75.2,-47.7 -74.1,-46.9 -75.6,-46.6 -74.7,-45.8 -74.4,-44.1 -73.2,-44.5 -72.7,-42.4 -73.4,-42.1 -73.7,-43.4 -74.3,-43.2 -74,-41.8 -73.7,-39.9 -73.2,-39.3 -73.5,-38.3 -73.6,-37.2 -73.2,-37.1 -72.6,-35.5 -71.9,-33.9 -71.4,-32.4 -71.7,-30.9 -71.4,-30.1 -71.5,-28.9 -70.9,-27.6 -70.7,-25.7 -70.4,-23.6 -70.1,-21.4 -70.2,-19.8 -70.4,-18.3 -71.4,-17.8 -71.5,-17.4 -73.4,-16.4 -75.2,-15.3 -76,-14.6 -76.4,-13.8 -76.3,-13.5 -77.1,-12.2 -78.1,-10.4 -79,-8.4 -79.4,-7.9 -79.8,-7.2 -80.5,-6.5 -81.3,-6.1 -80.9,-5.7 -81.4,-4.7 -81.1,-4 -80.3,-3.4 -79.8,-2.7 -80,-2.2 -80.4,-2.7 -81,-2.2 -80.8,-2 -80.9,-1.1 -80.6,-0.9 -80.4,-0.3 -80,0.4 -80.1,0.8 -79.5,1 -78.9,1.4 -79,1.7 -78.6,1.8 -78.7,2.3 -78.4,2.6 -77.9,2.7 -77.5,3.3 -77.1,3.8 -77.5,4.1 -77.3,4.7 -77.5,5.6 -77.3,5.8 -77.5,6.7 -77.9,7.2 -78.2,7.5 -78.4,8.1 -78.2,8.3 -78.4,8.4 -78.6,8.7 -79.1,9 -79.6,8.9 -79.8,8.6 -80.2,8.3 -80.4,8.3 -80.5,8.1 -80,7.5 -80.3,7.4 -80.4,7.3 -80.9,7.2 -81.1,7.8 -81.2,7.6 -81.5,7.7 -81.7,8.1 -82.1,8.2 -82.4,8.3 -82.8,8.3 -82.8,8.1 -83,8.2 -83.5,8.4 -83.7,8.7 -83.6,8.8 -83.6,9.1 -83.9,9.3 -84.3,9.5 -84.6,9.6 -84.7,9.9 -85,10.1 -84.9,9.8 -85.1,9.6 -85.3,9.8 -85.7,9.9 -85.8,10.1 -85.8,10.4 -85.7,10.8 -85.9,10.9 -85.7,11.1 -86.1,11.4 -86.5,11.8 -86.7,12.1 -87.2,12.5 -87.7,12.9 -87.6,13.1 -87.4,12.9 -87.3,13 -87.5,13.3 -87.8,13.4 -87.9,13.1 -88.5,13.2 -88.8,13.3 -89.3,13.5 -89.8,13.5 -90.1,13.7 -90.6,13.9 -91.2,13.9 -91.7,14.1 -92.2,14.5 -93.4,15.6 -93.9,15.9 -94.7,16.2 -95.3,16.1 -96.1,15.8 -96.6,15.7 -97.3,15.9 -98,16.1 -98.9,16.6 -99.7,16.7 -100.8,17.2 -101.7,17.6 -101.9,17.9 -102.5,18 -103.5,18.3 -103.9,18.7 -105,19.3 -105.5,19.9 -105.7,20.4 -105.4,20.5 -105.5,20.8 -105.3,21.1 -105.3,21.4 -105.6,21.9 -105.7,22.3 -106,22.8 -106.9,23.8 -107.9,24.5 -108.4,25.2 -109.3,25.6 -109.4,25.8 -109.3,26.4 -109.8,26.7 -110.4,27.2 -110.6,27.9 -111.2,27.9 -111.8,28.5 -112.2,29 -112.3,29.3 -112.8,30 -113.2,30.8 -113.1,31.2 -113.9,31.6 -114.2,31.5 -114.8,31.8 -114.9,31.4 -114.8,30.9 -114.7,30.2 -114.3,29.8 -113.6,29.1 -113.4,28.8 -113.3,28.8 -113.1,28.4 -113,28.4 -112.8,27.8 -112.5,27.5 -112.2,27.2 -111.6,26.7 -111.3,25.7 -111,25.3 -110.7,24.8 -110.7,24.3 -110.2,24.3 -109.8,23.8 -109.4,23.4 -109.4,23.2 -109.9,22.8 -110,22.8 -110.3,23.4 -111,24 -111.7,24.5 -112.2,24.7 -112.2,25.5 -112.3,26 -112.8,26.3 -113.5,26.8 -113.6,26.6 -113.8,26.9 -114.5,27.1 -115.1,27.7 -115,27.8 -114.6,27.7 -114.2,28.1 -114.2,28.6 -114.9,29.3 -115.5,29.6 -115.9,30.2 -116.3,30.8 -116.7,31.6 -117.1,32.5 -117.3,33 -117.9,33.6 -118.4,33.7 -118.5,34 -119.1,34.1 -119.4,34.3 -120.4,34.4 -120.6,34.6 -120.7,35.2 -121.7,36.2 -122.5,37.6 -122.5,37.8 -123,38.1 -123.7,39 -123.9,39.8 -124.4,40.3 -124.2,41.1 -124.2,42 -124.5,42.8 -124.1,43.7 -123.9,45.5 -124.1,46.9 -124.4,47.7 -124.7,48.2 -124.6,48.4 -123.1,48 -122.6,47.1 -122.3,47.4 -122.5,48.2 -122.8,49 -123,49 -124.9,50 -125.6,50.4 -127.4,50.8 -128,51.7 -127.8,52.3 -129.1,52.8 -129.3,53.6 -130.5,54.3 -130.5,54.8 -131.1,55.2 -132,55.5 -132.2,56.4 -133.5,57.2 -134.1,58.1 -135,58.2 -136.6,58.2 -137.8,58.5 -139.9,59.5 -140.8,59.7 -142.6,60.1 -144,60 -145.9,60.5 -147.1,60.9 -148.2,60.7 -148,60 -148.6,59.9 -149.7,59.7 -150.6,59.4 -151.7,59.2 -151.9,59.7 -151.4,60.7 -150.3,61 -150.6,61.3 -151.9,60.7 -152.6,60.1 -154,59.4 -153.3,58.9 -154.2,58.1 -155.3,57.7 -156.3,57.4 -156.6,57 -158.1,56.5 -158.4,56 -159.6,55.6 -160.3,55.6 -161.2,55.4 -162.2,55 -163.1,54.7 -164.8,54.4 -164.9,54.6 -163.8,55 -162.9,55.3 -161.8,55.9 -160.6,56 -160.1,56.4 -158.7,57 -158.5,57.2 -157.7,57.6 -157.6,58.3 -157,58.9 -158.2,58.6 -158.5,58.8 -159.1,58.4 -159.7,58.9 -160,58.6 -160.4,59.1 -161.4,58.7 -162,58.7 -162.1,59.3 -161.9,59.6 -162.5,60 -163.8,59.8 -164.7,60.3 -165.3,60.5 -165.4,61.1 -166.1,61.5 -165.7,62.1 -164.9,62.6 -164.6,63.1 -163.8,63.2 -163.1,63.1 -162.3,63.5 -161.5,63.5 -160.8,63.8 -161,64.2 -161.5,64.4 -160.8,64.8 -161.4,64.8 -162.5,64.6 -162.8,64.3 -163.5,64.6 -165,64.4 -166.4,64.7 -166.8,65.1 -168.1,65.7 -166.7,66.1 -164.5,66.6 -163.7,66.6 -163.8,66.1 -161.7,66.1 -162.5,66.7 -163.7,67.1 -164.4,67.6 -165.4,68 -166.8,68.4 -166.2,68.9 -164.4,68.9 -163.2,69.4 -162.9,69.9 -161.9,70.3 -160.9,70.4 -159,70.9 -158.1,70.8 -156.6,71.4 -155.1,71.1 -154.3,70.7 -153.9,70.9 -152.2,70.8 -152.3,70.6 -150.7,70.4 -149.7,70.5 -147.6,70.2 -145.7,70.1 -144.9,70 -143.6,70.2 -142.1,69.9 -141,69.7 -139.1,69.5 -137.5,69 -136.5,68.9 -135.6,69.3 -134.4,69.6 -132.9,69.5 -131.4,69.9 -129.8,70.2 -129.1,69.8 -128.4,70 -128.1,70.5 -127.4,70.4 -125.8,69.5 -124.4,70.2 -124.3,69.4 -123.1,69.6 -122.7,69.9 -121.5,69.8 -119.9,69.4 -117.6,69 -116.2,68.8 -115.2,68.9 -113.9,68.4 -115.3,67.9 -113.5,67.7 -110.8,67.8 -109.9,68 -108.9,67.4 -107.8,67.9 -108.8,68.3 -108.2,68.7 -107,68.7 -106.1,68.8 -105.3,68.6 -104.3,68 -103.2,68.1 -101.5,67.6 -99.9,67.8 -98.4,67.8 -98.6,68.4 -97.7,68.6 -96.1,68.2 -96.1,67.3 -95.5,68.1 -94.7,68.1 -94.2,69.1 -95.3,69.7 -96.5,70.1 -96.4,71.2 -95.2,71.9 -93.9,71.8 -92.9,71.3 -91.5,70.2 -92.4,69.7 -90.5,69.5|-114.2,73.1 -114.7,72.7 -112.4,73 -111.1,72.5 -109.9,73 -109,72.6 -108.2,71.7 -107.7,72.1 -108.4,73.1 -107.5,73.2 -106.5,73.1 -105.4,72.7 -104.8,71.7 -104.5,71 -102.8,70.5 -101,70 -101.1,69.6 -102.7,69.5 -102.1,69.1 -102.4,68.8 -104.2,68.9 -106,69.2 -107.1,69.1 -109,68.8 -112,68.6 -113.3,68.5 -113.9,69 -115.2,69.3 -116.1,69.2 -117.3,70 -116.7,70.1 -115.1,70.2 -113.7,70.2 -112.4,70.4 -114.3,70.6 -116.5,70.5 -117.9,70.5 -118.4,70.9 -116.1,71.3 -117.7,71.3 -119.4,71.6 -118.6,72.3 -117.9,72.7 -115.2,73.3 -114.2,73.1|-104.5,73.4 -105.4,72.8 -106.9,73.5 -106.6,73.6 -105.3,73.6 -104.5,73.4|-76.3,73.1 -76.3,72.8 -77.3,72.9 -78.4,72.9 -79.5,72.7 -79.8,72.8 -80.9,73.3 -80.8,73.7 -80.4,73.8 -78.1,73.7 -76.3,73.1|-86.6,73.2 -85.8,72.5 -84.9,73.3 -82.3,73.8 -80.6,72.7 -80.8,72.1 -78.8,72.4 -77.8,72.8 -75.6,72.2 -74.2,71.8 -74.1,71.3 -72.2,71.6 -71.2,70.9 -68.8,70.5 -67.9,70.1 -67,69.2 -68.8,68.7 -66.5,68.1 -64.9,67.8 -63.4,66.9 -61.9,66.9 -62.2,66.2 -63.9,65 -65.1,65.4 -66.7,66.4 -68,66.3 -68.1,65.7 -67.1,65.1 -65.7,64.6 -65.3,64.4 -64.7,63.4 -65,62.7 -66.3,62.9 -68.8,63.7 -67.4,62.9 -66.3,62.3 -66.2,61.9 -68.9,62.3 -71,62.9 -72.2,63.4 -71.9,63.7 -73.4,64.2 -74.8,64.7 -74.8,64.4 -77.7,64.2 -78.6,64.6 -77.9,65.3 -76,65.3 -74,65.5 -74.3,65.8 -73.9,66.3 -72.7,67.3 -72.9,67.7 -73.3,68.1 -74.8,68.6 -76.9,68.9 -76.2,69.1 -77.3,69.8 -78.2,69.8 -79,70.2 -79.5,69.9 -81.3,69.7 -84.9,70 -87.1,70.3 -88.7,70.4 -89.5,70.8 -88.5,71.2 -89.9,71.2 -90.2,72.2 -89.4,73.1 -88.4,73.5 -85.8,73.8 -86.6,73.2|-100.4,73.8 -99.2,73.6 -97.4,73.8 -97.1,73.5 -98.1,73 -96.5,72.6 -96.7,71.7 -98.4,71.3 -99.3,71.4 -100,71.7 -102.5,72.5 -102.5,72.8 -100.4,72.7 -101.5,73.4 -100.4,73.8|143.6,73.2 142.1,73.2 140,73.3 139.9,73.4 140.8,73.8 142.1,73.9 143.5,73.5 143.6,73.2|-93.2,72.8 -94.3,72 -95.4,72.1 -96,72.9 -96,73.4 -95.5,73.9 -94.5,74.1 -92.4,74.1 -90.5,73.9 -92,73 -93.2,72.8|-120.5,71.4 -123.1,70.9 -123.6,71.3 -125.9,71.9 -125.6,72.2 -124.8,73 -123.9,73.7 -124.9,74.3 -121.5,74.4 -120.1,74.2 -117.6,74.2 -116.6,73.9 -115.5,73.5 -116.8,73.2 -119.2,72.5 -120.5,71.8 -120.5,71.4|150.7,75.1 149.6,74.7 148,74.8 146.1,75.2 146.4,75.5 148.2,75.3 150.7,75.1|-93.6,75 -94.2,74.6 -95.6,74.7 -96.8,74.9 -96.3,75.4 -94.9,75.6 -94,75.3 -93.6,75|145.1,75.6 144.3,74.8 140.6,74.8 139,74.6 137,75.3 137.5,75.9 138.8,76.1 141.5,76.1 145.1,75.6|-98.5,76.7 -97.7,76.3 -97.7,75.7 -98.2,75 -99.8,74.9 -100.9,75.1 -100.9,75.6 -102.5,75.6 -102.6,76.3 -101.5,76.3 -100,76.6 -98.6,76.6 -98.5,76.7|-108.2,76.2 -107.8,75.8 -106.9,76 -105.9,76 -105.7,75.5 -106.3,75 -109.7,74.9 -112.2,74.4 -113.7,74.4 -113.9,74.7 -111.8,75.2 -116.3,75 -117.7,75.2 -116.3,76.2 -115.4,76.5 -112.6,76.1 -110.8,75.5 -109.1,75.5 -110.5,76.4 -109.6,76.8 -108.6,76.7 -108.2,76.2|57.5,70.7 56.9,70.6 53.7,70.8 53.4,71.2 51.6,71.5 51.5,72 52.5,72.2 52.4,72.8 54.4,73.6 53.5,73.8 55.9,74.6 55.6,75.1 57.9,75.6 61.2,76.3 64.5,76.4 66.2,76.8 68.2,76.9 68.9,76.5 68.2,76.2 64.6,75.7 61.6,75.3 58.5,74.3 57,73.3 55.4,72.4 55.6,71.5 57.5,70.7|-94.7,77.1 -93.6,76.8 -91.6,76.8 -90.7,76.5 -91,76.1 -89.8,75.8 -89.2,75.6 -87.8,75.6 -86.4,75.5 -84.8,75.7 -82.8,75.8 -81.1,75.7 -80.1,75.3 -79.8,74.9 -80.5,74.7 -81.9,74.4 -83.2,74.6 -86.1,74.4 -88.1,74.4 -89.8,74.5 -92.4,74.8 -92.8,75.4 -92.9,75.9 -93.9,76.3 -96,76.4 -97.1,76.8 -96.7,77.2 -94.7,77.1|-116.2,77.6 -116.3,76.9 -117.1,76.5 -118,76.5 -119.9,76.1 -121.5,75.9 -122.9,76.1 -121.2,76.9 -119.1,77.5 -117.6,77.5 -116.2,77.6|-93.8,77.5 -94.3,77.5 -96.2,77.6 -96.4,77.8 -94.4,77.8 -93.7,77.6 -93.8,77.5|-110.2,77.7 -112.1,77.4 -113.5,77.7 -112.7,78.1 -111.3,78.2 -109.9,78 -110.2,77.7|24.7,77.9 22.5,77.4 20.7,77.7 21.4,77.9 20.8,78.3 22.9,78.5 23.3,78.1 24.7,77.9|-109.7,78.6 -110.9,78.4 -112.5,78.4 -112.5,78.6 -111.5,78.9 -111,78.8 -109.7,78.6|-95.8,78.1 -97.3,77.8 -98.1,78.1 -98.6,78.5 -98.6,78.9 -97.3,78.8 -96.8,78.8 -95.6,78.4 -95.8,78.1|-100.1,78.3 -99.7,77.9 -101.3,78 -102.9,78.3 -105.2,78.4 -104.2,78.7 -105.4,78.9 -105.5,79.3 -103.5,79.2 -100.8,78.8 -100.1,78.3|105.1,78.3 99.4,77.9 101.3,79.2 102.1,79.3 102.8,79.3 105.4,78.7 105.1,78.3|18.3,79.7 21.5,79 19,78.6 18.5,77.8 17.6,77.6 17.1,76.8 15.9,76.8 13.8,77.4 14.7,77.7 13.2,78 11.2,78.9 10.4,79.7 13.2,80 13.7,79.7 15.1,79.7 15.5,80 17,80.1 18.3,79.7|25.4,80.4 27.4,80.1 25.9,79.5 23,79.4 20.1,79.6 19.9,79.8 18.5,79.9 17.4,80.3 20.5,80.6 21.9,80.4 22.9,80.7 25.4,80.4|51.1,80.5 49.8,80.4 48.9,80.3 48.8,80.2 47.6,80 46.5,80.2 47.1,80.6 44.8,80.6 46.8,80.8 48.3,80.8 48.5,80.5 49.1,80.8 50,80.9 51.5,80.7 51.1,80.5|99.9,78.9 97.8,78.8 95,79 93.3,79.4 92.5,80.1 91.2,80.3 93.8,81 95.9,81.3 97.9,80.7 100.2,79.8 99.9,78.9|-87,79.7 -85.8,79.3 -87.2,79 -89,78.3 -90.8,78.2 -92.9,78.3 -94,78.8 -93.9,79.1 -93.1,79.4 -95,79.4 -96.1,79.7 -96.7,80.2 -96,80.6 -95.3,80.9 -94.3,81 -94.7,81.2 -92.4,81.3 -91.1,80.7 -89.4,80.5 -87.8,80.3 -87,79.7|-68.5,83.1 -65.8,83 -63.7,82.9 -61.9,82.6 -61.9,82.4 -64.3,81.9 -66.8,81.7 -67.7,81.5 -65.5,81.5 -67.8,80.9 -69.5,80.6 -71.2,79.8 -73.2,79.6 -73.9,79.4 -76.9,79.3 -75.5,79.2 -76.2,79 -75.4,78.5 -76.3,78.2 -77.9,77.9 -78.4,77.5 -79.8,77.2 -79.6,77 -77.9,77 -77.9,76.8 -80.6,76.2 -83.2,76.5 -86.1,76.3 -87.6,76.4 -89.5,76.5 -89.6,77 -87.8,77.2 -88.3,77.9 -87.6,78 -85,77.5 -86.3,78.2 -88,78.4 -87.2,78.8 -85.4,79 -85.1,79.3 -86.5,79.7 -86.9,80.3 -84.2,80.2 -83.4,80.1 -81.8,80.5 -84.1,80.6 -87.6,80.5 -89.4,80.9 -90.2,81.3 -91.4,81.6 -91.6,81.9 -90.1,82.1 -88.9,82.1 -87,82.3 -85.5,82.7 -84.3,82.6 -83.2,82.3 -82.4,82.9 -81.1,83 -79.3,83.1 -76.3,83.2 -75.7,83.1 -72.8,83.2 -70.7,83.2 -68.5,83.1|-27.1,83.5 -20.8,82.7 -22.7,82.3 -26.5,82.3 -31.9,82.2 -31.4,82 -27.9,82.1 -24.8,81.8 -22.9,82.1 -22.1,81.7 -23.2,81.2 -20.6,81.5 -15.8,81.9 -12.8,81.7 -12.2,81.3 -16.3,80.6 -16.8,80.3 -20,80.2 -17.7,80.1 -18.9,79.4 -19.7,78.8 -19.7,77.6 -18.5,77 -20,76.9 -21.7,76.6 -19.8,76.1 -19.6,75.2 -20.7,75.2 -19.4,74.3 -21.6,74.2 -20.4,73.8 -20.8,73.5 -22.2,73.3 -23.6,73.3 -22.3,72.6 -22.3,72.2 -24.3,72.6 -24.8,72.3 -23.4,72.1 -22.1,71.5 -21.8,70.7 -23.5,70.5 -24.3,70.9 -25.5,71.4 -25.2,70.8 -26.4,70.2 -23.7,70.2 -22.3,70.1 -25,69.3 -27.7,68.5 -30.7,68.1 -31.8,68.1 -32.8,67.7 -34.2,66.7 -36.4,66 -37,65.9 -38.4,65.7 -39.8,65.5 -40.7,64.8 -40.7,64.1 -41.2,63.5 -42.8,62.7 -42.4,61.9 -42.9,61.1 -43.4,60.1 -44.8,60 -46.3,60.9 -48.3,60.9 -49.2,61.4 -49.9,62.4 -51.6,63.6 -52.1,64.3 -52.3,65.2 -53.7,66.1 -53.3,66.8 -54,67.2 -53,68.4 -51.5,68.7 -51.1,69.1 -50.9,69.9 -52,69.6 -52.6,69.4 -53.5,69.3 -54.7,69.6 -54.8,70.3 -54.4,70.8 -53.4,70.8 -51.4,70.6 -53.1,71.2 -54,71.5 -55,71.4 -55.8,71.7 -54.7,72.6 -55.3,73 -56.1,73.7 -57.3,74.7 -58.6,75.1 -58.6,75.5 -61.3,76.1 -63.4,76.2 -66.1,76.1 -68.5,76.1 -69.7,76.4 -71.4,77 -68.8,77.3 -66.8,77.4 -71,77.6 -73.3,78 -73.2,78.4 -69.4,78.9 -65.7,79.4 -65.3,79.8 -68,80.1 -67.1,80.5 -63.7,81.2 -62.2,81.3 -62.6,81.8 -60.3,82 -57.2,82.2 -54.1,82.2 -53,81.9 -50.4,82.4 -48,82.1 -46.6,82 -44.5,81.7 -46.9,82.2 -46.8,82.6 -43.4,83.2 -39.9,83.2 -38.6,83.5 -35.1,83.6 -27.1,83.5';
let LANDR = null;
const LV = {d: null, at: 0, timer: null};
const rad = Math.PI / 180;
function lvColors() {
  const cs = getComputedStyle(document.documentElement);
  const v = k => cs.getPropertyValue(k).trim();
  return {bg: v('--bg'), card: v('--card'), ink: v('--ink'), mute: v('--mute'), line: v('--line'), acc: v('--acc'), ok: v('--ok'), warn: v('--warn')};
}
function lvInterp(rows, t, cols) {           // linear between the two rows around time t
  if (!rows || !rows.length) return null;
  if (t <= rows[0][0]) return rows[0];
  for (let i = 1; i < rows.length; i++) {
    if (t <= rows[i][0]) {
      const a = rows[i - 1], b = rows[i], f = (t - a[0]) / (b[0] - a[0]);
      return a.map((v, k) => {
        if (k === 0) return t;
        let d = b[k] - v;
        if (cols && cols[k] === 360 && Math.abs(d) > 180) d -= Math.sign(d) * 360;   // azimuth / longitude wrap
        if (cols && cols[k] === 180 && Math.abs(d) > 180) d -= Math.sign(d) * 360;
        let x = v + d * f;
        if (cols && cols[k] === 360) x = (x + 360) % 360;
        if (cols && cols[k] === 180) x = ((x + 540) % 360) - 180;
        return x;
      });
    }
  }
  return rows[rows.length - 1];
}
function lvProj(lat, lon, lat0, lon0, R, cx, cy) {
  const p = lat * rad, l = (lon - lon0) * rad, p0 = lat0 * rad;
  const cosc = Math.sin(p0) * Math.sin(p) + Math.cos(p0) * Math.cos(p) * Math.cos(l);
  let x = Math.cos(p) * Math.sin(l), y = Math.cos(p0) * Math.sin(p) - Math.sin(p0) * Math.cos(p) * Math.cos(l);
  if (cosc < 0) { const n = Math.hypot(x, y) || 1; x /= n; y /= n; }   // behind: pin to the edge
  return [cx + R * x, cy - R * y, cosc >= 0];
}
// Outline of an area on the globe (land, a footprint) as a canvas path, cut at the Earth's edge: a stretch
// that goes behind the Earth is replaced by the shorter arc of the edge between where it leaves and comes
// back. Returns false (and draws nothing) when all of it is behind.
function lvArea(g, ring, P, cx, cy, Rz) {
  const q = ring.map(([la, lo]) => P(la, lo)), n = q.length;
  const s = q.findIndex(p => p[2]);
  if (s < 0) return false;
  const ang = p => Math.atan2(p[1] - cy, p[0] - cx);
  g.moveTo(q[s][0], q[s][1]);
  let out = null, last = null;
  for (let k = 1; k <= n; k++) {
    const p = q[(s + k) % n];
    if (!p[2]) { if (!out) out = p; last = p; continue; }
    if (out) {
      const a1 = ang(out), a2 = ang(last), dd = Math.atan2(Math.sin(a2 - a1), Math.cos(a2 - a1));
      g.lineTo(out[0], out[1]); g.arc(cx, cy, Rz, a1, a1 + dd, dd < 0); out = null;
    }
    g.lineTo(p[0], p[1]);
  }
  g.closePath();
  return true;
}
function lvFootprint(lat, lon, altkm, minEl) {
  // ground radius (as an angle at the Earth's centre) of where the satellite is at least minEl above the horizon
  const e = (minEl || 0) * rad, ang = Math.acos(6378.137 * Math.cos(e) / (6378.137 + altkm)) - e, p1 = lat * rad, l1 = lon * rad, pts = [];
  for (let b = 0; b <= 360; b += 5) {
    const br = b * rad;
    const p2 = Math.asin(Math.sin(p1) * Math.cos(ang) + Math.cos(p1) * Math.sin(ang) * Math.cos(br));
    const l2 = l1 + Math.atan2(Math.sin(br) * Math.sin(ang) * Math.cos(p1), Math.cos(ang) - Math.sin(p1) * Math.sin(p2));
    pts.push([p2 / rad, l2 / rad]);
  }
  return pts;
}
const LV_STILL = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : {matches: false};
// the downlink, from the satellite (x1,y1) to the station (x2,y2), drawn as what the transmitter sends:
// 0s and 1s for data, Morse (the satellite's name) for CW, bits of picture for SSTV, sound waves for voice
const LV_MORSE = {A: '.-', B: '-...', C: '-.-.', D: '-..', E: '.', F: '..-.', G: '--.', H: '....', I: '..', J: '.---', K: '-.-', L: '.-..', M: '--',
  N: '-.', O: '---', P: '.--.', Q: '--.-', R: '.-.', S: '...', T: '-', U: '..-', V: '...-', W: '.--', X: '-..-', Y: '-.--', Z: '--..',
  0: '-----', 1: '.----', 2: '..---', 3: '...--', 4: '....-', 5: '.....', 6: '-....', 7: '--...', 8: '---..', 9: '----.'};
function lvKind(d) {
  const m = String(d.mode || ''), tx = String(d.tx || '');
  if (/sstv/i.test(m + ' ' + tx)) return 'sstv';
  if (/^cw/i.test(m) || /\bcw\b|beacon.*cw/i.test(m)) return 'cw';
  if (/aprs|digi|afsk|packet|ax\.?25|bps|fsk|psk|msk|lora|tlm|telemetry/i.test(m + ' ' + tx)) return 'data';
  if (/^(fm|nfm|am|ssb|usb|lsb)\b/i.test(m)) return 'voice';
  return 'data';
}
function lvMorseSeq(name) {
  if (LV.morseFor === name) return LV.morse;
  const seq = [];
  for (const ch of String(name || 'CQ').toUpperCase()) {
    const c = LV_MORSE[ch];
    if (c) { for (const e of c) seq.push(e); seq.push(' '); }
  }
  seq.push(' ', ' ');
  LV.morseFor = name; LV.morse = seq;
  return seq;
}
function lvHash(n) { n = Math.imul(n ^ 0x5bd1e995, 0x27d4eb2d); n ^= n >>> 15; return (n >>> 0) / 4294967296; }
function lvLink(g, x1, y1, x2, y2, C, d) {
  const still = LV_STILL.matches, t = still ? 0 : performance.now() / 1000;
  const L = Math.hypot(x2 - x1, y2 - y1), ang = Math.atan2(y2 - y1, x2 - x1);
  g.save();
  g.strokeStyle = C.acc; g.lineWidth = 2; g.globalAlpha = .25;
  g.beginPath(); g.moveTo(x1, y1); g.lineTo(x2, y2); g.stroke();
  const kind = d ? lvKind(d) : 'data', gap = kind === 'cw' ? 7 : kind === 'sstv' ? 8 : 10, speed = 22;
  const n = Math.floor(L / gap);
  if (n < 3) {                                                     // too short for symbols: the old packets
    for (let k = 0; k < 2; k++) {
      const f = ((t * 0.6) + k / 2) % 1;
      g.globalAlpha = still ? .9 : Math.sin(Math.PI * f); g.fillStyle = C.warn;
      g.beginPath(); g.arc(x1 + (x2 - x1) * f, y1 + (y2 - y1) * f, 2.6, 0, 2 * Math.PI); g.fill();
    }
    g.restore(); return;
  }
  const shift = t * speed, base = Math.floor(shift / gap), off = shift - base * gap;
  const flip = Math.abs(ang) > Math.PI / 2, rot = flip ? ang + Math.PI : ang;   // keep digits the right way up
  const seq = kind === 'cw' ? lvMorseSeq(d && d.sat) : null;
  g.textAlign = 'center'; g.textBaseline = 'middle'; g.lineJoin = 'round';
  for (let k = 0; k <= n; k++) {
    const s = k * gap + off;                                       // distance from the satellite
    if (s < 4 || s > L - 6) continue;
    const slot = k - base, x = x1 + Math.cos(ang) * s, y = y1 + Math.sin(ang) * s;
    g.globalAlpha = Math.min(1, 1.6 * Math.sin(Math.PI * s / L));
    g.save(); g.translate(x, y); g.rotate(rot);
    if (kind === 'data') {
      g.font = '700 9px ui-monospace, Menlo, Consolas, monospace';
      const ch = lvHash(slot) < .5 ? '0' : '1';
      g.strokeStyle = C.card; g.lineWidth = 2.5; g.strokeText(ch, 0, 0); g.fillStyle = C.warn; g.fillText(ch, 0, 0);
    } else if (kind === 'cw') {
      const e = seq[(((-slot) % seq.length) + seq.length) % seq.length];   // sent in order, first letter first
      g.fillStyle = C.warn; g.strokeStyle = C.card; g.lineWidth = 1.5;
      if (e === '.') { g.beginPath(); g.arc(0, 0, 1.8, 0, 2 * Math.PI); g.stroke(); g.fill(); }
      else if (e === '-') { g.beginPath(); g.rect(-3, -1.3, 6, 2.6); g.stroke(); g.fill(); }
    } else if (kind === 'sstv') {
      const h = lvHash(slot), hues = [205, 190, 140, 45, 25, 280];
      g.fillStyle = `hsl(${hues[Math.floor(h * hues.length)]} 75% ${50 + lvHash(slot + 7) * 15}%)`;
      g.strokeStyle = C.card; g.lineWidth = 1; g.beginPath(); g.rect(-2.6, -2.6, 5.2, 5.2); g.stroke(); g.fill();
    } else {                                                       // voice: a little sound wave across the line
      g.strokeStyle = C.warn; g.lineWidth = 1.4; g.beginPath();
      const a = 1.5 + 2 * lvHash(slot);
      for (let u = -3.5; u <= 3.5; u += .5) { const v = Math.sin(u * 1.8) * a; u === -3.5 ? g.moveTo(v, u) : g.lineTo(v, u); }
      g.stroke();
    }
    g.restore();
  }
  g.restore();
}
// draw at whatever size the screen gives the canvas: W is the drawing's own size, k scales it to fit
function lvSize(c, W) {
  const S = Math.round(c.getBoundingClientRect().width) || W, px = Math.round(S * (window.devicePixelRatio || 1));
  if (c.width !== px) c.width = c.height = px;
  return S / W;
}
// the station is a little house, the satellite is the kit's own cubesat logo
function lvHouse(g, x, y, C) {
  g.save(); g.translate(x, y); g.scale(.6, .6);
  g.beginPath(); g.moveTo(0, -8); g.lineTo(7.5, -1); g.lineTo(5.5, -1); g.lineTo(5.5, 6); g.lineTo(-5.5, 6); g.lineTo(-5.5, -1); g.lineTo(-7.5, -1); g.closePath();
  g.fillStyle = C.ok; g.strokeStyle = C.card; g.lineWidth = 2; g.lineJoin = 'round'; g.stroke(); g.fill();
  g.fillStyle = C.card; g.fillRect(-1.6, 1.5, 3.2, 4.5);              // the door
  g.restore();
}
let LV_LOGO = null;
function lvLogo() {
  if (LV_LOGO) return LV_LOGO.complete && LV_LOGO.naturalWidth ? LV_LOGO : null;
  const svg = document.querySelector('svg.kitlogo');
  LV_LOGO = new Image();
  if (svg) {                       // give the copy a real size: without one some browsers make it 300 × 150 and squash it
    const cp = svg.cloneNode(true); cp.setAttribute('width', '200'); cp.setAttribute('height', '200'); cp.removeAttribute('class');
    LV_LOGO.onload = () => lvTick(); LV_LOGO.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(new XMLSerializer().serializeToString(cp));
  }
  return null;
}
function lvSat(g, x, y, C, size, dim) {
  const img = lvLogo();
  g.save(); g.globalAlpha = dim ? .5 : 1;
  g.shadowColor = C.card; g.shadowBlur = 4;                            // a soft edge so it stands out from the orange path
  if (img) g.drawImage(img, x - size / 2, y - size / 2, size, size);
  else { g.beginPath(); g.arc(x, y, 6, 0, 2 * Math.PI); g.fillStyle = dim ? C.mute : C.acc; g.fill(); }
  g.restore();
}
// zoom: during a pass the globe closes in on the station and the satellite; a click swaps views.
// f runs 0 (whole globe on the station) .. 1 (zoomed in), easing over about a second.
function lvWantZoom(d, t) {
  if (LV.manual && LV.manual.start === d.start) return LV.manual.z;
  return t >= d.start && t <= d.end;
}
function lvZoomF(d, t) {
  const want = lvWantZoom(d, t) ? 1 : 0, now = performance.now();
  if (LV.fTo === undefined) { LV.fTo = LV.fFrom = want; LV.fAt = 0; }
  if (want !== LV.fTo) { LV.fFrom = lvZoomNow(now); LV.fTo = want; LV.fAt = now; lvZoomKick(); }
  return lvZoomNow(now);
}
function lvZoomNow(now) {
  if (LV_STILL.matches) return LV.fTo;
  const e = Math.min(1, (now - LV.fAt) / 900), ease = e < .5 ? 2 * e * e : 1 - 2 * (1 - e) * (1 - e);
  return LV.fFrom + (LV.fTo - LV.fFrom) * ease;
}
function lvZoomKick() {                                                // redraw smoothly while the zoom changes
  if (LV.zanim || LV_STILL.matches) return;
  LV.zanim = true;
  const step = () => { lvTick(); if (performance.now() - LV.fAt < 950) requestAnimationFrame(step); else LV.zanim = false; };
  requestAnimationFrame(step);
}
function lvGlobe(d, pos, live) {
  const c = $('lv_globe'), g = c.getContext('2d'), C = lvColors();
  const dpr = window.devicePixelRatio || 1, W = 300, k = lvSize(c, W);
  g.setTransform(dpr * k, 0, 0, dpr * k, 0, 0); g.clearRect(0, 0, W, W);
  const R = 138, cx = W / 2, cy = W / 2, lat0 = d.station.lat, lon0 = d.station.lon;
  // view centre and zoom: halfway between house and satellite, close enough to tell them apart
  let latc = lat0, lonc = lon0, Z = 1;
  const f = pos ? lvZoomF(d, Date.now() / 1000) : 0;
  if (f > 0.001) {
    const dl = ((pos[2] - lon0 + 540) % 360) - 180;
    const sep = Math.acos(Math.max(-1, Math.min(1, Math.sin(lat0 * rad) * Math.sin(pos[1] * rad) + Math.cos(lat0 * rad) * Math.cos(pos[1] * rad) * Math.cos(dl * rad)))) / rad;
    const ang = Math.acos(6378.137 / (6378.137 + pos[3])) / rad;          // footprint radius, degrees
    // close by (a pass): frame the house and the satellite together. Far round the Earth (before a pass):
    // follow the satellite itself, with its footprint around it
    const near = sep < 60, m = near ? .5 : 1;
    const view = near ? Math.max(8, Math.min(40, sep * .62 + ang * .35)) : Math.max(15, Math.min(40, ang * 1.35));
    latc = lat0 + (pos[1] - lat0) * m * f; lonc = lon0 + dl * m * f;
    Z = 1 + f * (1 / Math.sin(view * rad) - 1);
  }
  const P = (la, lo) => lvProj(la, lo, latc, lonc, R * Z, cx, cy);
  c.style.cursor = 'pointer';
  if (!c.dataset.zoomclick) {
    c.dataset.zoomclick = '1';
    c.title = 'Click to zoom in or out';
    c.addEventListener('click', () => { const d2 = LV.d; if (!d2) return; LV.manual = {start: d2.start, z: !lvWantZoom(d2, Date.now() / 1000)}; lvTick(); });
  }
  g.beginPath(); g.arc(cx, cy, R, 0, 2 * Math.PI); g.fillStyle = C.bg; g.fill();
  g.strokeStyle = C.line; g.lineWidth = 1; g.stroke();
  g.save(); g.beginPath(); g.arc(cx, cy, R, 0, 2 * Math.PI); g.clip();
  const gs = Z > 2 ? 10 : 30;
  g.strokeStyle = C.line; g.globalAlpha = .7;                         // graticule every 30° (10° when zoomed in)
  for (let lo = -180; lo < 180; lo += gs) { g.beginPath(); let on = false; for (let la = -90; la <= 90; la += 1) { const [x, y, v] = P(la, lo); if (v) { on ? g.lineTo(x, y) : g.moveTo(x, y); on = true; } else on = false; } g.stroke(); }
  for (let la = -90 + gs; la < 90; la += gs) { g.beginPath(); let on = false; for (let lo = -180; lo <= 180; lo += 1) { const [x, y, v] = P(la, lo); if (v) { on ? g.lineTo(x, y) : g.moveTo(x, y); on = true; } else on = false; } g.stroke(); }
  g.globalAlpha = 1;
  if (!LANDR) LANDR = LAND.split('|').map(r => r.split(' ').map(p => p.split(',').map(Number)));
  g.fillStyle = C.mute; g.globalAlpha = .28;                            // land
  for (const r of LANDR) {
    g.beginPath();
    if (lvArea(g, r.map(([lo, la]) => [la, lo]), P, cx, cy, R * Z)) g.fill();
  }
  g.globalAlpha = 1;
  if (pos) {                                                            // footprint
    const fp = lvFootprint(pos[1], pos[2], pos[3]);
    // all of it behind the Earth: draw nothing (pinned to the edge it would wrap the whole globe in orange)
    g.beginPath();
    const fpVis = lvArea(g, fp, P, cx, cy, R * Z);
    if (fpVis) {
    g.fillStyle = C.acc; g.globalAlpha = .13; g.fill(); g.globalAlpha = .8; g.setLineDash([4, 4]); g.strokeStyle = C.acc; g.lineWidth = 1.2; g.stroke(); g.setLineDash([]); g.globalAlpha = 1;
    }
    const me = +d.station.min_el;
    if (me > 0 && fpVis) {                                                       // where it's at least the station's minimum elevation
      const fi = lvFootprint(pos[1], pos[2], pos[3], me);
      g.beginPath(); lvArea(g, fi, P, cx, cy, R * Z);
      g.strokeStyle = C.acc; g.globalAlpha = .45; g.lineWidth = 1; g.setLineDash([1.5, 3]); g.stroke(); g.setLineDash([]); g.globalAlpha = 1;
    }
  }
  // the orbit, on the side of the Earth we're looking at
  const tr = d.track;
  for (const near of [true]) {
    g.beginPath(); let on = false;
    for (const [, la, lo] of tr) {
      const [x, y, v] = P(la, lo);
      // the globe's maths handles the jump from 180°W to 180°E by itself, so only break where the path goes behind the Earth
      if (v === near) { on ? g.lineTo(x, y) : g.moveTo(x, y); on = true; } else on = false;
    }
    g.strokeStyle = C.acc; g.lineWidth = near ? 2.2 : 1.2; g.globalAlpha = near ? 1 : .45; g.setLineDash(near ? [] : [3, 4]); g.stroke();
    g.setLineDash([]); g.globalAlpha = 1;
  }
  const [sx, sy] = P(lat0, lon0);                                       // the station
  if (pos && live) { const [x, y] = P(pos[1], pos[2]); lvLink(g, x, y, sx, sy, C, d); }
  lvHouse(g, sx, sy, C);
  if (pos) { const [x, y, v] = P(pos[1], pos[2]); lvSat(g, x, y, C, 30, !v); }
  g.restore();
}
function lvSky(d, cur, t) {
  const c = $('lv_sky'), g = c.getContext('2d'), C = lvColors();
  const dpr = window.devicePixelRatio || 1, W = 240, k = lvSize(c, W);
  g.setTransform(dpr * k, 0, 0, dpr * k, 0, 0); g.clearRect(0, 0, W, W);
  const R = 100, cx = W / 2, cy = W / 2;
  const P = (az, el) => { const r = R * (90 - Math.max(el, 0)) / 90; return [cx + r * Math.sin(az * rad), cy - r * Math.cos(az * rad)]; };
  g.strokeStyle = C.line; g.lineWidth = 1;
  for (const el of [0, 30, 60]) { g.beginPath(); g.arc(cx, cy, R * (90 - el) / 90, 0, 2 * Math.PI); g.stroke(); }
  g.beginPath(); g.moveTo(cx - R, cy); g.lineTo(cx + R, cy); g.moveTo(cx, cy - R); g.lineTo(cx, cy + R); g.stroke();
  g.fillStyle = C.mute; g.font = '11px system-ui, sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle';
  [['N', 0], ['E', 90], ['S', 180], ['W', 270]].forEach(([s, a]) => { const r = R + 11; g.fillText(s, cx + r * Math.sin(a * rad), cy - r * Math.cos(a * rad)); });
  const sky = d.sky;
  if (!sky.length) return;
  for (const past of [true, false]) {                                   // flown part bright, the rest faint
    g.beginPath(); let on = false;
    for (const [tt, az, el] of sky) {
      if ((tt <= t) !== past) continue;
      const [x, y] = P(az, el); on ? g.lineTo(x, y) : g.moveTo(x, y); on = true;
    }
    if (past && cur) { const [x, y] = P(cur[1], cur[2]); g.lineTo(x, y); }
    g.strokeStyle = C.acc; g.lineWidth = past ? 2.6 : 1.6; g.globalAlpha = past ? 1 : .5; g.stroke(); g.globalAlpha = 1;
  }
  const a = sky[0], b = sky[sky.length - 1];
  g.fillStyle = C.mute; g.font = '10px system-ui, sans-serif';
  const sat = cur && t >= a[0] && t <= b[0] ? P(cur[1], cur[2]) : null;
  [[a, 'AOS'], [b, 'LOS']].forEach(([p, s]) => {
    const [x, y] = P(p[1], p[2]), lx = x + (x < cx ? 14 : -14);
    if (sat && Math.hypot(sat[0] - lx, sat[1] - y) < 22) return;      // the satellite is sitting on it: leave it out for now
    g.fillText(s, lx, y); });
  const live = cur && t >= a[0] && t <= b[0];
  if (live) { const [x, y] = P(cur[1], cur[2]); lvLink(g, x, y, cx, cy, C, d); }
  lvHouse(g, cx, cy, C);                                                 // you, looking up
  if (live) { const [x, y] = P(cur[1], cur[2]); lvSat(g, x, y, C, 26, false); }
}
// elevation over time: the pass as a hump from AOS to LOS, a marker riding along it now, the station's
// minimum elevation as a dashed line, and the rise, peak and set times underneath
function lvElev(d, t) {
  const c = $('lv_elev'); if (!c) return;
  const sky = d.sky || [];
  c.hidden = sky.length < 2;
  if (c.hidden) return;
  const C = lvColors(), dpr = window.devicePixelRatio || 1, r = c.getBoundingClientRect();
  const W = Math.round(r.width) || 400, H = Math.round(r.height) || 86;
  if (c.width !== Math.round(W * dpr) || c.height !== Math.round(H * dpr)) { c.width = Math.round(W * dpr); c.height = Math.round(H * dpr); }
  const g = c.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
  const fs = Math.max(10, Math.min(14, H / 8)), L = fs * 2.2, B = fs + 6, T = fs + 4, R = 6;
  const t0 = sky[0][0], t1 = sky[sky.length - 1][0];
  let pk = sky[0]; for (const row of sky) if (row[2] > pk[2]) pk = row;
  const top = pk[2] <= 28 ? 30 : pk[2] <= 58 ? 60 : 90;                // a low pass still gets a readable hump
  const X = tt => L + (W - L - R) * (tt - t0) / Math.max(1, t1 - t0), Y = el => H - B - (H - B - T) * Math.min(top, Math.max(0, el)) / top;
  g.font = fs + 'px system-ui, sans-serif'; g.textBaseline = 'middle';
  g.strokeStyle = C.line; g.lineWidth = 1; g.fillStyle = C.mute; g.textAlign = 'right';
  for (const el of (top === 30 ? [0, 10, 20, 30] : top === 60 ? [0, 30, 60] : [0, 30, 60, 90])) {   // faint levels
    g.globalAlpha = el ? .6 : 1; g.beginPath(); g.moveTo(L, Y(el)); g.lineTo(W - R, Y(el)); g.stroke();
    g.globalAlpha = 1; if (el) g.fillText(el + '°', L - 4, Y(el));
  }
  const me = +d.station.min_el;
  if (me > 0 && me < top) {
    g.setLineDash([3, 4]); g.strokeStyle = C.acc; g.globalAlpha = .5;
    g.beginPath(); g.moveTo(L, Y(me)); g.lineTo(W - R, Y(me)); g.stroke(); g.setLineDash([]); g.globalAlpha = 1;
  }
  const upto = Math.min(Math.max(t, t0), t1);
  const path = (from, to) => { g.beginPath(); let on = false;
    for (const row of sky) { if (row[0] < from || row[0] > to) continue; const x = X(row[0]), y = Y(row[2]); on ? g.lineTo(x, y) : g.moveTo(x, y); on = true; }
    return on; };
  if (upto > t0 && path(t0, upto)) {                                    // flown part: filled and bright
    const cur = lvInterp(sky, upto, [0, 0, 0, 0, 0]);
    g.lineTo(X(upto), Y(cur[2])); g.strokeStyle = C.acc; g.lineWidth = 2.4; g.stroke();
    g.lineTo(X(upto), Y(0)); g.lineTo(X(t0), Y(0)); g.closePath(); g.fillStyle = C.acc; g.globalAlpha = .14; g.fill(); g.globalAlpha = 1;
  }
  if (path(upto, t1)) { g.strokeStyle = C.acc; g.lineWidth = 1.6; g.globalAlpha = .5; g.stroke(); g.globalAlpha = 1; }
  g.fillStyle = C.ink; g.textAlign = 'center'; g.textBaseline = 'bottom';
  g.fillText(Math.round(pk[2]) + '°', Math.min(Math.max(X(pk[0]), L + fs), W - R - fs), Y(pk[2]) - 2);
  g.fillStyle = C.mute; g.textBaseline = 'top';
  const tm = tt => new Date(tt * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
  g.textAlign = 'left'; g.fillText(tm(t0), L, H - B + 3);
  g.textAlign = 'right'; g.fillText(tm(t1), W - R, H - B + 3);
  const px = X(pk[0]);
  if (px - L > fs * 4 && W - R - px > fs * 4) { g.textAlign = 'center'; g.fillText(tm(pk[0]), px, H - B + 3); }
  if (t >= t0 && t <= t1) {                                            // now
    const cur = lvInterp(sky, t, [0, 0, 0, 0, 0]), x = X(t), y = Y(cur[2]);
    g.strokeStyle = C.ink; g.globalAlpha = .35; g.lineWidth = 1; g.beginPath(); g.moveTo(x, T); g.lineTo(x, H - B); g.stroke(); g.globalAlpha = 1;
    g.beginPath(); g.arc(x, y, 4.5, 0, 2 * Math.PI); g.fillStyle = C.acc; g.fill(); g.strokeStyle = C.card; g.lineWidth = 2; g.stroke();
  }
}
function lvClock(s) { s = Math.max(0, Math.round(s)); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60; return (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + String(x).padStart(2, '0'); }
function lvTick() {
  const d = LV.d; if (!d || d.state === 'none') return;
  const t = Date.now() / 1000;
  if (t > d.end + 5) { lvLoad(); return; }                             // pass over: fetch the next one
  const pos = lvInterp(d.track, t, [0, 0, 180, 0]);
  const inPass = t >= d.start && t <= d.end;
  const cur = lvInterp(d.sky, Math.min(Math.max(t, d.start), d.end), [0, 360, 0, 0, 0]);
  lvGlobe(d, pos, inPass); lvSky(d, inPass ? cur : null, t); lvElev(d, t);
  if (inPass && !LV_STILL.matches && !LV.anim) {                       // smooth motion only during a pass
    LV.anim = true;
    let last = 0;
    const step = ts => {
      const d2 = LV.d, now = Date.now() / 1000;
      if (!d2 || now < d2.start || now > d2.end || $('dash').hidden || !$('f_live').open || document.hidden) { LV.anim = false; return; }
      if (ts - last > 40) { last = ts; lvTick(); }                  // about 25 frames a second
      requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }
  $('lv_title').textContent = inPass ? 'Live pass' : 'Next pass';
  $('lv_sub').textContent = `${d.sat || 'satellite'}${d.mode ? ' · ' + d.mode : ''}${d.freq ? ' · ' + (d.freq / 1e6).toFixed(3) + ' MHz' : ''}`;
  $('lv_big').textContent = inPass ? `${d.sat}: LOS in ${lvClock(d.end - t)}` : `${d.sat}: AOS in ${lvClock(d.start - t)}`;
  const rows = [];
  if (inPass && cur) {
    rows.push(['Azimuth', cur[1].toFixed(1) + '°'], ['Elevation', cur[2].toFixed(1) + '°'], ['Range', Math.round(cur[3]) + ' km']);
    if (d.freq) rows.push(['Doppler', (-d.freq * cur[4] / 299792.458 / 1000).toFixed(2) + ' kHz']);
  } else {
    rows.push(['Starts', hm(d.start * 1000)], ['Max elevation', (d.max_el != null ? Math.round(d.max_el) : '?') + '°'],
              ['Rises in the', compass(d.sky.length ? d.sky[0][1] : 0)]);
  }
  if (pos) rows.push(['Over', `${Math.abs(pos[1]).toFixed(1)}°${pos[1] >= 0 ? 'N' : 'S'} ${Math.abs(pos[2]).toFixed(1)}°${pos[2] >= 0 ? 'E' : 'W'}, ${Math.round(pos[3])} km up`]);
  $('lv_now').innerHTML = rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('');
  const el = d.elements, age = (t - el.epoch) / 3600;
  $('lv_orbit').innerHTML = [['Height', `${el.perigee_km} × ${el.apogee_km} km`], ['Inclination', el.incl_deg + '°'], ['Period', el.period_min + ' min'],
    ['Orbit data', age < 48 ? `${age.toFixed(1)} h old` : `${(age / 24).toFixed(1)} days old`]].map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('');
  $('lv_note').textContent = age > 168 ? 'The orbit data is over a week old, so positions may be off.' : '';
}
function compass(az) { return ['north', 'northeast', 'east', 'southeast', 'south', 'southwest', 'west', 'northwest'][Math.round(az / 45) % 8]; }
async function lvLoad() {
  let d = null;
  try { const r = await fetch('/api/live', {cache: 'no-store'}); if (r.ok) d = await r.json(); } catch (e) {}
  LV.d = d; LV.at = Date.now();
  $('f_live').hidden = !d || d.state === 'none' || !d.track || !d.track.length;
  if (!$('f_live').hidden) lvTick();
}
lvLoad();
// the card opens itself once when a pass starts (AOS); close it during the pass and it stays closed
function lvAutoOpen() {
  const d = LV.d, f = $('f_live'), t = Date.now() / 1000;
  if (!d || f.hidden || t < d.start || t > d.end || LV.opened === d.start) return;
  LV.opened = d.start;
  if (!f.open) f.open = true;
}
setInterval(() => { lvAutoOpen(); if (!$('dash').hidden && !document.hidden && $('f_live').open) lvTick(); }, 1000);
setInterval(lvLoad, 30000);
// remember the "Hide transmitters that rarely have a signal" choice in this browser
try { if (localStorage.getItem('f_rare') === '0') $('f_rare').checked = false; } catch (e) {}
try { if (localStorage.getItem('f_gr') === '1') $('f_gr').checked = true; } catch (e) {}
$('f_gr').addEventListener('change', () => { try { localStorage.setItem('f_gr', $('f_gr').checked ? '1' : '0'); } catch (e) {} });
$('f_rare').addEventListener('change', () => { try { localStorage.setItem('f_rare', $('f_rare').checked ? '1' : '0'); } catch (e) {} });

// ---------- full-screen classroom view (/view): the live pass, large, with that satellite's own telemetry ----------
function clTlm() {
  const box = $('cl_tlm'), d = LV.d;
  if (!document.body.classList.contains('classroom')) { box.hidden = true; return; }
  box.hidden = false;
  if (!d || !d.norad) { box.innerHTML = ''; return; }
  const s = TL && TL.sats.find(x => x.norad === d.norad && !x.hidden);
  if (!s) { box.innerHTML = `<p class="sub">${esc(d.sat || 'This satellite')}: no telemetry decoded here yet${TL && TL.on ? '' : ' (telemetry is off in Settings)'}.</p>`; return; }
  const when = s.t ? new Date(s.t * 1000).toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'}) : '';
  box.innerHTML = `<h3>${esc(s.name)} <span class="sub">reports · last heard ${esc(when)}</span></h3><div class="tiles">` +
    s.hl.slice(0, 8).map(([label, key, val, unit]) => { const t = typeof val === 'string' ? val.replace(/_/g, ' ') : String(val);
      return `<div class="tile" title="${esc(label + ': ' + t + (unit ? ' ' + unit : ''))}"><div class="sub">${esc(label)}</div><div class="tv${typeof val === 'string' ? ' txt' : ''}">${esc(t)}${unit ? ' <span class="sub">' + esc(unit) + '</span>' : ''}</div></div>`; }).join('') + '</div>';
}
if (location.pathname === '/view') {
  document.body.classList.add('classroom');
  showTab('dash');
  const f = $('f_live'); f.open = true;
  const bar = document.createElement('div'); bar.className = 'clbar';
  bar.innerHTML = '<button type="button" id="cl_fs">Full screen</button> <a href="/">Back to the dashboard</a>';
  document.body.appendChild(bar);
  $('cl_fs').addEventListener('click', () => { const el = document.documentElement; (el.requestFullscreen ? el.requestFullscreen() : el.webkitRequestFullscreen && el.webkitRequestFullscreen()); });
  const idle = document.createElement('div'); idle.id = 'cl_idle'; idle.className = 'clidle'; document.querySelector('main') ? document.querySelector('main').prepend(idle) : document.body.prepend(idle);
  setInterval(() => { const none = $('f_live').hidden; idle.hidden = !none; idle.textContent = none ? 'No pass scheduled on this station right now. The view comes back on its own with the next one.' : '';
    if (!$('f_live').open) $('f_live').open = true; }, 2000);
  setInterval(() => { if (!$('dash').hidden && !document.hidden) lvTick(); }, 1000);   // keep it running whatever the card state
  setInterval(lvLoad, 30000);
}
setInterval(clTlm, 5000); setTimeout(clTlm, 1500);
</script></body></html>
"""
PAGE_GZ[0] = gzip.compress(PAGE.encode(), 9)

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


# ---------- watchdogs (2026.42.0) ----------
# Remote stations: reboot if the Pi freezes (the Pi's hardware watchdog, through systemd), and recover if
# the network is lost (kit-netwatch, a small script a systemd timer runs every minute, apart from this dashboard).
NETWATCH_SH = r"""#!/bin/sh
# SatNOGS Station Kit network watchdog (kit-netwatch), run every minute by kit-netwatch.timer.
# A remote station that loses its network (the Pi 4's Wi-Fi driver can get stuck) is otherwise
# unreachable until someone power-cycles it. On only while /var/lib/satnogs-dash/netwatch.on exists.
#   5 min without the router or the internet: restart the network (and the Wi-Fi driver).
#   10 min: reboot, but not while the SatNOGS client is recording (up to 30 min), at most once an
#   hour and three times a day (a router that's off mustn't reboot the Pi all day); otherwise it
#   restarts the network again every 30 min.
STATE=${KIT_STATE:-/var/lib/satnogs-dash}
RUN=${KIT_RUN:-/run/kit-netwatch}
[ -f "$STATE/netwatch.on" ] || exit 0
mkdir -p "$RUN"
LOG="$STATE/netwatch.log"
now=${KIT_NOW:-$(date +%s)}

log() {
    echo "$(date -d "@$now" '+%Y-%m-%d %H:%M' 2>/dev/null || date '+%Y-%m-%d %H:%M') $*" >> "$LOG"
    logger -t kit-netwatch "$*" 2>/dev/null
    tail -n 200 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
}

online() {
    gw=$(ip route show default 2>/dev/null | awk '/default/ {print $3; exit}')
    [ -n "$gw" ] && ping -c1 -W3 "$gw" >/dev/null 2>&1 && return 0
    for h in 1.1.1.1 9.9.9.9 8.8.8.8; do
        ping -c1 -W3 "$h" >/dev/null 2>&1 && return 0
    done
    return 1
}

kick() {
    echo "$now" > "$RUN/kicked"
    log "$1: restarting the network"
    if [ -d /sys/class/net/wlan0 ] && lsmod 2>/dev/null | grep -q '^brcmfmac'; then
        modprobe -r brcmfmac; sleep 2; modprobe brcmfmac
    fi
    systemctl restart NetworkManager 2>/dev/null || systemctl restart dhcpcd 2>/dev/null || systemctl restart networking 2>/dev/null
}

if online; then
    if [ -f "$RUN/down" ]; then
        log "network back after $(( (now - $(cat "$RUN/down")) / 60 )) min"
        rm -f "$RUN/down" "$RUN/kicked"
    fi
    exit 0
fi
if [ ! -f "$RUN/down" ]; then
    echo "$now" > "$RUN/down"
    log "network lost (no reply from the router or the internet)"
    exit 0
fi
down=$(( now - $(cat "$RUN/down") ))
kicked=$(cat "$RUN/kicked" 2>/dev/null || echo 0)
if [ "$kicked" = 0 ]; then
    [ "$down" -ge 300 ] && kick "no network for $((down / 60)) min"
    exit 0
fi
[ "$down" -ge 600 ] || exit 0
if [ "$down" -lt 1800 ] && pgrep -f 'satnogs_[a-z0-9_]*\.py' >/dev/null 2>&1; then
    exit 0                                   # recording a pass: let it finish
fi
R="$STATE/netwatch-reboots"
touch "$R"
recent=$(awk -v n="$now" '$1 > n - 86400' "$R" | wc -l)
last=$(tail -n 1 "$R" | awk '{print $1}')
if [ $(( now - ${last:-0} )) -lt 3600 ] || [ "$recent" -ge 3 ]; then
    [ $(( now - kicked )) -ge 1800 ] && kick "no network for $((down / 60)) min (reboot limit reached)"
    exit 0
fi
echo "$now" >> "$R"
log "no network for $((down / 60)) min: rebooting"
sync
systemctl reboot
"""
NETWATCH_BIN = "/usr/local/sbin/kit-netwatch"
NETWATCH_UNITS = {
    "kit-netwatch.service": "[Unit]\nDescription=SatNOGS Station Kit network watchdog\n\n[Service]\nType=oneshot\n"
                            "ExecStart=/bin/sh " + NETWATCH_BIN + "\n",
    "kit-netwatch.timer": "[Unit]\nDescription=SatNOGS Station Kit network watchdog, every minute\n\n[Timer]\n"
                          "OnBootSec=5min\nOnUnitActiveSec=1min\nAccuracySec=10s\n\n[Install]\nWantedBy=timers.target\n",
}
NET_ON = STATE + "/netwatch.on"
NET_LOG = STATE + "/netwatch.log"
FREEZE_CONF = "/etc/systemd/system.conf.d/kit-watchdog.conf"
FREEZE_TEXT = "[Manager]\nRuntimeWatchdogSec=15\nRebootWatchdogSec=2min\n"


def netwatch_install():
    """Write the script and its timer (idempotent; the installer and the Settings switch both call it)."""
    changed = False
    try:
        old = open(NETWATCH_BIN).read()
    except OSError:
        old = None
    if old != NETWATCH_SH:
        with open(NETWATCH_BIN, "w") as f:
            f.write(NETWATCH_SH)
        os.chmod(NETWATCH_BIN, 0o755)
    for name, text in NETWATCH_UNITS.items():
        path = "/etc/systemd/system/" + name
        try:
            same = open(path).read() == text
        except OSError:
            same = False
        if not same:
            with open(path, "w") as f:
                f.write(text)
            changed = True
    if changed:
        subprocess.run(["systemctl", "daemon-reload"], capture_output=True)
    subprocess.run(["systemctl", "enable", "--now", "kit-netwatch.timer"], capture_output=True)


def watchdog_status():
    wd = run(["systemctl", "show", "-p", "RuntimeWatchdogUSec", "--value"]).strip()
    on = bool(wd) and wd not in ("0", "infinity", "0s")
    by = "kit" if os.path.exists(FREEZE_CONF) else ("by hand" if on else None)
    try:
        with open(NET_LOG, errors="replace") as f:
            log = [l.rstrip("\n") for l in f.readlines()[-12:]]
    except OSError:
        log = []
    timer = run(["systemctl", "is-active", "kit-netwatch.timer"]).strip()
    return {"freeze": on, "freeze_by": by, "freeze_sec": wd, "net": os.path.exists(NET_ON),
            "net_timer": timer, "net_log": log[::-1]}


def set_freeze(on):
    if on:
        os.makedirs(os.path.dirname(FREEZE_CONF), exist_ok=True)
        with open(FREEZE_CONF, "w") as f:
            f.write(FREEZE_TEXT)
    else:
        for p in (FREEZE_CONF, "/etc/systemd/system.conf.d/watchdog.conf"):
            try:                                   # also the one set up by hand, if it's the same setting
                if p == FREEZE_CONF or open(p).read().replace(" ", "") == FREEZE_TEXT:
                    os.remove(p)
            except OSError:
                pass
    subprocess.run(["systemctl", "daemon-reexec"], capture_output=True)
    slog("Freeze watchdog " + ("on" if on else "off"))


def set_netwatch(on):
    os.makedirs(STATE, exist_ok=True)
    if on:
        netwatch_install()
        open(NET_ON, "w").close()
    else:
        try:
            os.remove(NET_ON)
        except OSError:
            pass
    slog("Network watchdog " + ("on" if on else "off"))


def install():
    if os.geteuid() != 0:
        sys.exit("Run with sudo: sudo python3 satnogs-dash.py --install")
    if os.path.abspath(__file__) != "/usr/local/sbin/satnogs-dash":
        shutil.copy(os.path.abspath(__file__), "/usr/local/sbin/satnogs-dash")
    os.chmod("/usr/local/sbin/satnogs-dash", 0o755)
    open("/etc/systemd/system/satnogs-dash.service", "w").write(UNIT)
    try:
        netwatch_install()                         # off until ticked in Settings; the timer exits at once
    except OSError as e:
        print("note: network watchdog not installed: %s" % e)
    for c in (["daemon-reload"], ["enable", "satnogs-dash"], ["restart", "satnogs-dash"]):
        subprocess.run(["systemctl"] + c, check=True)
    ip = run(["hostname", "-I"]).split()
    print("Dashboard %s running: http://%s:%d" % (KIT_VERSION, ip[0] if ip else "<pi-address>", PORT))


def uninstall():
    subprocess.run(["systemctl", "disable", "--now", "satnogs-dash"])
    subprocess.run(["systemctl", "disable", "--now", "kit-netwatch.timer"])
    for f in ("/etc/systemd/system/satnogs-dash.service", "/usr/local/sbin/satnogs-dash", NETWATCH_BIN,
              "/etc/systemd/system/kit-netwatch.service", "/etc/systemd/system/kit-netwatch.timer"):
        try:
            os.remove(f)
        except OSError:
            pass
    shutil.rmtree(STATE, ignore_errors=True)
    subprocess.run(["systemctl", "daemon-reload"])
    print("Dashboard removed.")


if __name__ == "__main__":
    if "--version" in sys.argv:
        print(KIT_VERSION)
    elif "--install" in sys.argv:
        install()
    elif "--uninstall" in sys.argv:
        uninstall()
    else:
        load_obs_cache()
        load_sat_names()
        load_moves()
        threading.Thread(target=auto_loop, daemon=True).start()
        threading.Thread(target=usage_loop, daemon=True).start()
        threading.Thread(target=catalog_loop, daemon=True).start()
        threading.Thread(target=to_grade_loop, daemon=True).start()
        threading.Thread(target=digi_loop, daemon=True).start()
        threading.Thread(target=latest_loop, daemon=True).start()
        threading.Thread(target=share_loop, daemon=True).start()
        threading.Thread(target=park_loop, daemon=True).start()
        threading.Thread(target=wifi_loop, daemon=True).start()
        threading.Thread(target=tlm_loop, daemon=True).start()
        ThreadingHTTPServer((BIND, PORT), Handler).serve_forever()
