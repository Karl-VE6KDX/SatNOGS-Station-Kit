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


PAGE = r"""@@PAGE@@"""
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
