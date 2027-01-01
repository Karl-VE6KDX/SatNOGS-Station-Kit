#!/usr/bin/env python3
"""
Runs on the SatNOGS station Pi (the host, NOT inside Docker) as a service.
Replaces grade_publisher.py. Needs no satnogs-setup changes.

Every few seconds it:
  1. lists new waterfall PNGs inside the satnogs-client container
     (/tmp/.satnogs/data/waterfall_<ID>_<time>.png, which exist from the end of
     a pass until the client uploads them a few minutes later),
  2. waits until the file has stopped growing, then runs
     grade_obs.py --grade <ID> <PNG> inside the container,
  2b. with SSTV pictures switched on, hands each finished pass recording to
     kit_sstv.py in the container and copies the pictures it finds,
  2c. with Meteor pictures switched on, runs SatDump on Meteor-M recordings (see below),
  3. if MQTT_HOST is set, publishes every result JSON in the shared grades
     folder to MQTT with mosquitto_pub and moves it into grades/sent/.
     Without MQTT the results simply stay in the grades folder, where the
     station dashboard (satnogs-dash) reads them.

It never votes on SatNOGS. Settings come from /etc/default/satnogs-grade-publisher.
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time

GRADES_DIR = os.getenv("GRADES_DIR",
                       "/var/lib/docker-bindmounts/satnogs_satnogs-client/opt/satnogs-non-free/grades")
CONTAINER = os.getenv("SATNOGS_CONTAINER", "satnogs_satnogs-client")
DOCKER = os.getenv("DOCKER_CMD", "docker")
WF_GLOB = os.getenv("WATERFALL_GLOB", "/tmp/.satnogs/data/waterfall_*.png")
GRADER = os.getenv("GRADER_PATH", "/opt/satnogs-non-free/grade_obs.py")
MQTT_HOST = os.getenv("MQTT_HOST", "")          # empty: no MQTT, results stay in the grades folder
MQTT_PORT = os.getenv("MQTT_PORT", "1883")
MQTT_TOPIC = os.getenv("MQTT_TOPIC", "satnogs/grade")
MQTT_USER = os.getenv("MQTT_USER", "")
MQTT_PASS = os.getenv("MQTT_PASS", "")
KIT_VERSION = "2027.13.0"   # SatNOGS Station Kit version
POLL = int(os.getenv("POLL_SECONDS", "5"))
STATUS = os.getenv("STATUS_FILE", "/var/lib/satnogs-grader/status.json")   # read by the station dashboard
KEEP_DIR = os.getenv("WATERFALL_KEEP_DIR", "/var/lib/satnogs-grader/waterfalls")   # shown on the dashboard
KEEP_N = int(os.getenv("WATERFALL_KEEP", "10"))       # how many recent waterfall pictures to keep
# decoded pictures (SSTV, weather images, ...) the client writes as data_<obs>_*.png/.jpg before uploading
PIC_GLOB = os.getenv("PICTURE_GLOB", "/tmp/.satnogs/data/data_*.png /tmp/.satnogs/data/data_*.jpg")
PIC_DIR = os.getenv("PICTURE_KEEP_DIR", "/var/lib/satnogs-grader/pictures")
PIC_N = int(os.getenv("PICTURE_KEEP", "40"))
PIC_RE = re.compile(r"^data_(\d+)_[A-Za-z0-9._-]*\.(png|jpg)$")

# SSTV pictures: switched on from the dashboard (Settings > SSTV pictures), which writes SSTV_CONF.
SSTV_CONF = os.getenv("SSTV_CONF", "/var/lib/satnogs-grader/sstv.json")
SSTV_SCRIPT = os.getenv("SSTV_SCRIPT", "/opt/satnogs-non-free/kit_sstv.py")             # in the container
NF_HOST = os.getenv("NF_HOST", "/var/lib/docker-bindmounts/satnogs_satnogs-client/opt/satnogs-non-free")
AUDIO_GLOB = os.getenv("AUDIO_GLOB", "/tmp/.satnogs/data/satnogs_*.ogg")
AUDIO_RE = re.compile(r"^satnogs_(\d+)_[A-Za-z0-9._-]*\.ogg$")
# Digipeater traffic: switched on from the dashboard, which writes DIGI_CONF and decodes the frames.
DIGI_CONF = os.getenv("DIGI_CONF", "/var/lib/satnogs-grader/digi.json")
FRAME_GLOB = os.getenv("FRAME_GLOB", "/tmp/.satnogs/data/data_*")
FRAME_DIR = os.getenv("FRAME_KEEP_DIR", "/var/lib/satnogs-grader/frames")
FRAME_N = int(os.getenv("FRAME_KEEP", "6000"))
FRAME_RE = re.compile(r"^data_(\d+)_[A-Za-z0-9._-]+$")
FRAME_PY = ("import base64,json,sys\n"
            "out={}\n"
            "for p in sys.argv[1:]:\n"
            " try:\n"
            "  out[p]=base64.b64encode(open(p,'rb').read(65536)).decode()\n"
            " except OSError:\n"
            "  pass\n"
            "print(json.dumps(out))")
SENT = os.path.join(GRADES_DIR, "sent")
ID_RE = re.compile(r"waterfall_(\d+)_")


def say(msg):
    print(msg, flush=True)


def dexec(args, timeout=120):
    return subprocess.run([DOCKER, "exec", CONTAINER] + args,
                          capture_output=True, text=True, timeout=timeout)


def list_waterfalls(glob=None):
    """Return {path: size} for files matching the glob (default: waterfall PNGs) in the container."""
    r = dexec(["sh", "-c", "for f in %s; do [ -f \"$f\" ] && stat -c '%%s %%n' \"$f\"; done" % (glob or WF_GLOB)],
              timeout=30)
    out = {}
    if r.returncode != 0:
        return out
    for line in r.stdout.splitlines():
        parts = line.strip().split(" ", 1)
        if len(parts) == 2 and parts[0].isdigit():
            out[parts[1]] = int(parts[0])
    return out


def already_done(obs_id):
    return (os.path.exists(os.path.join(GRADES_DIR, obs_id + ".json")) or
            os.path.exists(os.path.join(SENT, obs_id + ".json")))


def note(**kw):
    """Remember the last publish result for the station dashboard."""
    try:
        try:
            st = json.load(open(STATUS))
        except (OSError, ValueError):
            st = {}
        st.update(kw)
        os.makedirs(os.path.dirname(STATUS), exist_ok=True)
        with open(STATUS + ".tmp", "w") as f:
            json.dump(st, f)
        os.replace(STATUS + ".tmp", STATUS)
    except OSError:
        pass


def publish(path):
    cmd = ["mosquitto_pub", "-h", MQTT_HOST, "-p", MQTT_PORT, "-t", MQTT_TOPIC, "-q", "1", "-f", path]
    if MQTT_USER:
        cmd += ["-u", MQTT_USER]
        if MQTT_PASS:
            cmd += ["-P", MQTT_PASS]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        say("publish timed out for %s" % path)
        note(last_err="no answer from %s:%s" % (MQTT_HOST, MQTT_PORT), err_at=time.time())
        return False
    if r.returncode != 0:
        say("publish failed for %s: %s" % (path, r.stderr.strip()))
        note(last_err=(r.stderr or r.stdout).strip()[-200:] or "mosquitto_pub failed", err_at=time.time())
        return False
    note(last_ok=time.time(), last_obs=os.path.basename(path)[:-5], last_err=None, err_at=None)
    return True


def publish_pending():
    if not MQTT_HOST:
        return
    for path in sorted(glob.glob(os.path.join(GRADES_DIR, "*.json"))):
        try:
            if publish(path):
                shutil.move(path, os.path.join(SENT, os.path.basename(path)))
                say("published %s" % os.path.basename(path))
        except Exception as e:
            say("error publishing %s: %r" % (path, e))


def keep_waterfall(obs_id, path):
    """Copy the waterfall picture out of the container before the client uploads and deletes
    it, so the station dashboard can show the last pass. Keeps only the newest KEEP_N."""
    if KEEP_N <= 0:
        return
    try:
        os.makedirs(KEEP_DIR, exist_ok=True)
        dst = os.path.join(KEEP_DIR, obs_id + ".png")
        tmp = os.path.join(KEEP_DIR, ".%s.png.tmp" % obs_id)
        # read it with "cat" through docker exec: /tmp in the client container is a tmpfs mount,
        # which "docker cp" can't see
        r = subprocess.run([DOCKER, "exec", CONTAINER, "cat", path], capture_output=True, timeout=60)
        if r.returncode == 0 and r.stdout[:8] == b"\x89PNG\r\n\x1a\n":
            with open(tmp, "wb") as f:
                f.write(r.stdout)
            os.replace(tmp, dst)
        else:
            say("couldn't keep waterfall for %s: %s" % (obs_id, (r.stderr or b"not a PNG").decode("utf-8", "replace").strip()[-200:]))
            if os.path.exists(tmp):
                os.remove(tmp)
        pics = sorted((f for f in os.listdir(KEEP_DIR) if f.endswith(".png") and not f.startswith(".")),
                      key=lambda f: os.path.getmtime(os.path.join(KEEP_DIR, f)), reverse=True)
        for f in pics[KEEP_N:]:
            os.remove(os.path.join(KEEP_DIR, f))
    except Exception as e:               # a picture is nice to have; never stop grading over it
        say("couldn't keep waterfall for %s: %r" % (obs_id, e))


def keep_picture(path):
    """Copy a decoded picture out of the container for the dashboard's Pictures box (newest PIC_N)."""
    name = os.path.basename(path)
    if PIC_N <= 0 or not PIC_RE.match(name):
        return
    try:
        os.makedirs(PIC_DIR, exist_ok=True)
        dst = os.path.join(PIC_DIR, name)
        if os.path.exists(dst):
            return
        r = subprocess.run([DOCKER, "exec", CONTAINER, "cat", path], capture_output=True, timeout=60)
        head = r.stdout[:8]
        if r.returncode == 0 and (head == b"\x89PNG\r\n\x1a\n" or head[:3] == b"\xff\xd8\xff"):
            tmp = os.path.join(PIC_DIR, "." + name + ".tmp")
            with open(tmp, "wb") as f:
                f.write(r.stdout)
            os.replace(tmp, dst)
            say("kept picture %s" % name)
        pics = sorted((f for f in os.listdir(PIC_DIR) if PIC_RE.match(f)),
                      key=lambda f: os.path.getmtime(os.path.join(PIC_DIR, f)), reverse=True)
        for f in pics[PIC_N:]:
            os.remove(os.path.join(PIC_DIR, f))
    except Exception as e:               # nice to have; never stop grading over it
        say("couldn't keep picture %s: %r" % (name, e))


def sstv_conf():
    try:
        c = json.load(open(SSTV_CONF))
        return c if c.get("on") else None
    except (OSError, ValueError):
        return None


def sstv_start(path, conf):
    """Start the SSTV decoder for a finished pass, in the background inside the container."""
    m = AUDIO_RE.match(os.path.basename(path))
    if not m:
        return
    home = os.path.join(NF_HOST, "sstv")
    try:                     # the decoder runs as the container's user, so that user must own its folder
        os.makedirs(os.path.join(home, "out"), exist_ok=True)
        uid = int((dexec(["id", "-u"], timeout=20).stdout or "500").strip() or 500)
        gid = int((dexec(["id", "-g"], timeout=20).stdout or "500").strip() or 500)
        for d, _, files in os.walk(home):
            os.chown(d, uid, gid)
            for f in files:
                os.chown(os.path.join(d, f), uid, gid)
    except (OSError, ValueError) as e:
        say("sstv folder: %r" % e)
    sats = ",".join(str(int(n)) for n in conf.get("sats", []) if str(n).isdigit())
    cmd = [DOCKER, "exec", "-d", CONTAINER, "nice", "-n", "19", "python3", SSTV_SCRIPT,
           "--obs", m.group(1), "--audio", path, "--sats", sats]
    if conf.get("upload", True):
        cmd.append("--upload")
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if r.returncode:
        say("couldn't start the SSTV decoder for %s: %s" % (m.group(1), (r.stderr or "").strip()[-300:]))


def sstv_collect(seen):
    """Copy new SSTV pictures (sstv/out on the shared folder) into the dashboard's Pictures box."""
    out = os.path.join(NF_HOST, "sstv", "out")
    try:
        names = [f for f in os.listdir(out) if PIC_RE.match(f)]
    except OSError:
        return
    for f in names:
        if f in seen:
            continue
        seen.add(f)
        dst = os.path.join(PIC_DIR, f)
        if os.path.exists(dst) or time.time() - os.path.getmtime(os.path.join(out, f)) > 7 * 86400:
            continue
        try:
            os.makedirs(PIC_DIR, exist_ok=True)
            shutil.copyfile(os.path.join(out, f), dst + ".tmp")
            os.replace(dst + ".tmp", dst)
            say("kept SSTV picture %s" % f)
        except OSError as e:
            say("couldn't keep SSTV picture %s: %r" % (f, e))


def digi_on():
    try:
        c = json.load(open(DIGI_CONF))
        return bool(c.get("on") or c.get("tlm"))      # digipeater traffic or telemetry both need the frames
    except (OSError, ValueError, AttributeError):
        return False


def keep_frames(paths):
    """Copy decoded frames (small data_<obs>_<time> files, not pictures) out of the container in
    one go, for the dashboard's Digipeater traffic card. Keeps the newest FRAME_N."""
    import base64
    want = [p for p in paths if FRAME_RE.match(os.path.basename(p)) and not PIC_RE.match(os.path.basename(p))
            and not os.path.exists(os.path.join(FRAME_DIR, os.path.basename(p)))]
    if not want:
        return
    os.makedirs(FRAME_DIR, exist_ok=True)
    for i in range(0, len(want), 100):
        r = dexec(["python3", "-c", FRAME_PY] + want[i:i + 100], timeout=60)
        try:
            got = json.loads(r.stdout or "{}")
        except ValueError:
            say("couldn't read frames: %s" % (r.stderr or "").strip()[-200:])
            return
        for p, b64 in got.items():
            name = os.path.basename(p)
            if FRAME_RE.match(name):
                with open(os.path.join(FRAME_DIR, name), "wb") as f:
                    f.write(base64.b64decode(b64))
    names = sorted(os.listdir(FRAME_DIR), key=lambda f: os.path.getmtime(os.path.join(FRAME_DIR, f)), reverse=True)
    for f in names[FRAME_N:]:
        os.remove(os.path.join(FRAME_DIR, f))


def client_check(state):
    """Start the SatNOGS client again if Docker failed to start it, e.g. after a reboot when a USB
    rotator wasn't ready yet. Docker doesn't retry those. Only "created" (never started) or a start
    error counts: a client someone stopped on purpose is left alone."""
    now = time.time()
    if now - state.get("at", 0) < 30:
        return
    state["at"] = now
    r = subprocess.run([DOCKER, "inspect", "-f", "{{.State.Status}}|{{.State.Error}}|"
                        "{{range .HostConfig.Devices}}{{.PathOnHost}} {{end}}", CONTAINER],
                       capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        return
    st, err, devs = (r.stdout.strip().split("|") + ["", "", ""])[:3]
    failed = st == "created" or (st == "exited" and err.strip())
    if not failed:
        state.pop("since", None)
        return
    state.setdefault("since", now)
    if now - state["since"] < 90 or now - state.get("tried", 0) < 120:
        return                       # give an Apply or a slow boot time to finish first
    missing = [d for d in devs.split() if not os.path.exists(d)]
    if missing:
        if state.get("waiting") != missing:
            say("SatNOGS client can't start yet: %s missing" % ", ".join(missing))
            state["waiting"] = missing
        return
    state["tried"] = now
    s = subprocess.run([DOCKER, "start", CONTAINER], capture_output=True, text=True, timeout=60)
    why = ("it hadn't started" + (" (%s)" % err.strip()[:160] if err.strip() else "")
           + ("; %s is there now" % ", ".join(devs.split()) if devs.split() else ""))
    if s.returncode == 0:
        say("started the SatNOGS client again: " + why)
        note(client_restart={"at": int(now), "why": why})
        state.pop("since", None)
        state.pop("waiting", None)
    else:
        say("couldn't start the SatNOGS client: %s" % (s.stderr or s.stdout).strip()[-300:])


# ---------- Meteor-M weather pictures ----------
# Switched on from the dashboard (Settings > Decoders > Meteor weather pictures), which writes
# meteor/conf.json in the shared folder and sets the SatNOGS client's before- and after-pass scripts to
#     python3 /opt/satnogs-non-free/kit_meteor.py pre|post {{ID}} {{BAUD}} {{SCRIPT_NAME}} {{TLE}}
# kit_meteor.py is a copy of this file (the grader keeps it up to date). Inside the client container:
#   pre:    for a Meteor pass scheduled wide enough (SatNOGS's "LRPT IQ recording usage" transmitter,
#           160k samples a second), starts a recorder in the background and returns at once;
#   record: takes the radio signal the client already sends to gr-satellites (UDP_DUMP_HOST/PORT)
#           and writes it to the SD card as 16-bit IQ, only during that pass;
#   post:   tells the recorder to finish.
# Back on the host the grader runs SatDump on the recording at the lowest priority (pausing it while
# another pass is being received), keeps the best pictures and deletes the recording.
M_DIR_HOST = os.path.join(NF_HOST, "meteor")
M_DIR = os.getenv("KIT_METEOR_HOME", "/opt/satnogs-non-free/meteor")       # the same folder, in the container
M_SELF = os.path.join(NF_HOST, "kit_meteor.py")
M_MIN_RATE = 120000          # narrower than this can't hold LRPT (about 120 kHz wide)
M_MAX_SEC = 30 * 60          # a recording never runs longer
M_MIN_FREE = 1500 * 1024 * 1024
M_PIPELINES = ("meteor_m2-x_lrpt", "meteor_m2-x_lrpt_80k")
M_PICK = [("221_False_Color", 100), ("Natural_Color", 90), ("Thermal_IR", 80), ("124_False_Color", 70),
          ("3a21_False_Color", 60), ("Microphysics", 40)]
M_KEEP = 3                   # pictures kept per pass
FLOWGRAPH_RE = r"satnogs_[a-z0-9_]+\.py"


def m_conf(home):
    try:
        c = json.load(open(os.path.join(home, "conf.json")))
        return c if isinstance(c, dict) else {}
    except (OSError, ValueError):
        return {}


def m_log(home, **e):
    """Newest-first log the dashboard shows (20 entries)."""
    p = os.path.join(home, "log.json")
    try:
        log = json.load(open(p))
    except (OSError, ValueError):
        log = []
    e.setdefault("at", int(time.time()))
    log = [x for x in log if x.get("obs") != e.get("obs")] if e.get("obs") else log
    log.insert(0, e)
    try:
        with open(p + ".tmp", "w") as f:
            json.dump(log[:20], f)
        os.replace(p + ".tmp", p)
    except OSError:
        pass


def iq_rate(baud, script):
    """Sample rate of the signal the client sends to gr-satellites (and its IQ dump): the same rule
    as the SatNOGS client's find_sample_rate (satnogsclient/radio/grsat.py)."""
    try:
        baud = int(float(baud))
    except ValueError:
        baud = 9600
    baud = baud if baud >= 1 else 9600

    def dec(b, d=4, rate=48000, mult=2):
        while d * b < rate:
            d += 1
        return d + (mult - d % mult if d % mult else 0)
    if "_bpsk" in script or "_ssb" in script:
        return dec(baud, 2, 48000, 4) * baud
    if "_fsk" in script or "_qubik" in script:
        return max(4, dec(baud, 2)) * baud
    if "_sstv" in script or "_apt" in script:
        return 4 * 4160 * 4
    return 48000


def tle_norad(tle):
    try:
        t = json.loads(tle)
        return int(str(t.get("tle2", ""))[2:7])
    except (ValueError, TypeError, AttributeError):
        m = re.search(r"\b2 (\d{5})", tle or "")
        return int(m.group(1)) if m else 0


def m_pre(obs, baud, script, tle):
    c = m_conf(M_DIR)
    norad = tle_norad(tle)
    if not c.get("on") or norad not in [int(n) for n in c.get("sats", [])]:
        return
    rate = iq_rate(baud, script)
    if rate < M_MIN_RATE:
        m_log(M_DIR, obs=int(obs), norad=norad, note="not recorded: scheduled on a transmitter whose signal is only %d kHz "
              "wide (pick \"LRPT IQ recording usage\" for pictures)" % (rate // 1000))
        return
    os.makedirs(os.path.join(M_DIR, "rec"), exist_ok=True)
    log = open(os.path.join(M_DIR, "rec", "recorder.log"), "a")
    import subprocess as sp
    sp.Popen([sys.executable, os.path.abspath(__file__), "record", str(int(obs)), str(rate), str(norad)],
             stdin=sp.DEVNULL, stdout=log, stderr=log, start_new_session=True, close_fds=True)


def m_record(obs, rate, norad):
    """Write the UDP signal feed to rec/<obs>.part until told to stop, then rename it <obs>.raw and
    write rec/<obs>.json, which the grader on the host waits for."""
    import signal
    import socket
    import threading
    import queue
    rec = os.path.join(M_DIR, "rec")
    base = os.path.join(rec, str(obs))
    port = int(os.getenv("UDP_DUMP_PORT", "57356"))
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *a: stop.set())
    with open(base + ".pid", "w") as f:
        f.write(str(os.getpid()))
    try:
        import numpy as np
        fmt = "s16"
    except ImportError:
        np, fmt = None, "f32"
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
        s.bind(("", port))
    except OSError as e:
        m_log(M_DIR, obs=obs, norad=norad, note="not recorded: couldn't listen to the signal feed (port %d: %s)" % (port, e))
        os.remove(base + ".pid")
        return
    s.settimeout(1.0)
    q = queue.Queue(maxsize=4000)
    stats = {"bytes": 0, "peak": 0.0, "lost": 0}

    def writer():
        with open(base + ".part", "wb") as out:
            while True:
                b = q.get()
                if b is None:
                    return
                if np is not None:
                    a = np.frombuffer(b, dtype=np.float32)
                    if a.size:
                        stats["peak"] = max(stats["peak"], float(np.abs(a).max()))
                    np.clip(a * 16384.0, -32767, 32767).astype(np.int16).tofile(out)
                else:
                    out.write(b)
    w = threading.Thread(target=writer, daemon=True)
    w.start()
    t0 = time.time()
    first = last = None
    note = ""
    while not stop.is_set():
        try:
            b = s.recv(65536)
        except socket.timeout:
            b = None
        now = time.time()
        if b:
            first = first or now
            last = now
            stats["bytes"] += len(b)
            try:
                q.put_nowait(b)
            except queue.Full:
                stats["lost"] += 1
        if first is None and now - t0 > 180:
            note = "no signal feed arrived (is UDP_DUMP_HOST set?)"
            break
        if last and now - last > 60:
            break                              # the pass ended without a stop from the after-pass script
        if now - t0 > M_MAX_SEC:
            break
        if now - stats.get("disk", 0) > 30:
            stats["disk"] = now
            st = os.statvfs(rec)
            if st.f_bavail * st.f_frsize < M_MIN_FREE:
                note = "stopped early: the SD card is nearly full"
                break
    s.close()
    q.put(None)
    w.join()
    n = stats["bytes"] // 8
    meta = {"obs": obs, "norad": norad, "rate": rate, "format": fmt, "samples": n, "seconds": round(n / float(rate), 1),
            "peak": round(stats["peak"], 4), "lost": stats["lost"], "start": int(first or t0), "end": int(last or time.time()),
            "note": note, "done": True}
    try:
        if n:
            os.replace(base + ".part", base + ".raw")
        else:
            os.remove(base + ".part")
    except OSError:
        pass
    with open(base + ".json.tmp", "w") as f:
        json.dump(meta, f)
    os.replace(base + ".json.tmp", base + ".json")
    try:
        os.remove(base + ".pid")
    except OSError:
        pass


def m_post(obs):
    """Tell this pass's recorder to finish (and wait a few seconds: the next pass may be close)."""
    import signal
    p = os.path.join(M_DIR, "rec", "%d.pid" % int(obs))
    try:
        pid = int(open(p).read().strip())
        os.kill(pid, signal.SIGTERM)
    except (OSError, ValueError):
        return
    for _ in range(20):
        if not os.path.exists(p):
            return
        time.sleep(0.25)


# ----- host side -----
m_state = {"busy": None, "seen": set(), "owner": 0}


def m_sync_self():
    """Keep kit_meteor.py (this file, for the container) the same as the running grader."""
    try:
        me = open(os.path.abspath(__file__), "rb").read()
        try:
            same = open(M_SELF, "rb").read() == me
        except OSError:
            same = False
        if not same:
            with open(M_SELF + ".tmp", "wb") as f:
                f.write(me)
            os.chmod(M_SELF + ".tmp", 0o755)
            os.replace(M_SELF + ".tmp", M_SELF)
    except OSError as e:
        say("couldn't copy kit_meteor.py: %r" % e)


def m_own_folder():
    """The recorder runs as the container's user, so that user must own the meteor folder."""
    if time.time() - m_state["owner"] < 600:
        return
    m_state["owner"] = time.time()
    try:
        os.makedirs(os.path.join(M_DIR_HOST, "rec"), exist_ok=True)
        os.makedirs(os.path.join(M_DIR_HOST, "out"), exist_ok=True)
        uid = int((dexec(["id", "-u"], timeout=20).stdout or "500").strip() or 500)
        gid = int((dexec(["id", "-g"], timeout=20).stdout or "500").strip() or 500)
        for d, _, files in os.walk(M_DIR_HOST):
            os.chown(d, uid, gid)
            for f in files:
                os.chown(os.path.join(d, f), uid, gid)
    except (OSError, ValueError) as e:
        say("meteor folder: %r" % e)


def png_size(path):
    try:
        with open(path, "rb") as f:
            h = f.read(24)
        if h[:8] == b"\x89PNG\r\n\x1a\n":
            return int.from_bytes(h[16:20], "big"), int.from_bytes(h[20:24], "big")
    except OSError:
        pass
    return 0, 0


def m_pick(outdir, keep=M_KEEP):
    """The best few pictures SatDump made: false-colour and natural-colour composites first (the
    geometry-corrected version), then thermal infrared at night, else plain channels."""
    pngs = []
    for d, _, files in os.walk(outdir):
        for f in files:
            if f.lower().endswith(".png"):
                p = os.path.join(d, f)
                w, h = png_size(p)
                if h >= 100 and w >= 100:
                    pngs.append(p)
    best = {}
    for p in pngs:
        n = os.path.basename(p)
        if re.search(r"project|_map\b|_map\.|equirec|mercator|stereo", n, re.I):
            continue
        for key, score in M_PICK:
            if key.lower() in n.lower():
                s = score + (5 if "_corrected" in n else 0)
                if s > best.get(key, ("", -1))[1]:
                    best[key] = (p, s)
                break
    out = [p for p, _ in sorted(best.values(), key=lambda x: -x[1])][:keep]
    if not out:
        chans = sorted(p for p in pngs if re.search(r"MSU-MR-\d", os.path.basename(p)))
        out = chans[:keep]
    return out


def m_what(fname):
    """'msu_mr_rgb_AVHRR_221_False_Color_corrected.png' -> 'AVHRR 221 False Color'."""
    n = re.sub(r"_corrected|\.png$", "", fname)
    n = re.sub(r"^(msu[_-]mr_)?(rgb_)?(msu[_-]mr_)?", "", n, flags=re.I)
    return n.replace("_", " ").strip() or fname


def flowgraph_running():
    r = subprocess.run(["pgrep", "-f", FLOWGRAPH_RE], capture_output=True, text=True)
    return r.returncode == 0


def m_satdump(raw, meta, outdir):
    """Run SatDump's 72k pipeline, then the 80k one if the first found nothing. Paused while the
    SatNOGS client receives another pass. Returns (pictures, pipeline, note)."""
    import signal
    exe = shutil.which("satdump")
    if not exe:
        return [], None, "SatDump isn't installed (switch Meteor pictures off and on in Settings to install it)"
    for pipe in M_PIPELINES:
        shutil.rmtree(outdir, ignore_errors=True)
        os.makedirs(outdir, exist_ok=True)
        cmd = ["nice", "-n", "19", exe, pipe, "baseband", raw, outdir, "--samplerate", str(meta["rate"]),
               "--baseband_format", "cs16" if meta.get("format") == "s16" else "cf32"]
        if shutil.which("ionice"):
            cmd = ["ionice", "-c", "3"] + cmd
        logf = open(os.path.join(os.path.dirname(raw), "satdump.log"), "w")
        p = subprocess.Popen(cmd, stdout=logf, stderr=subprocess.STDOUT, start_new_session=True)
        t0, paused = time.time(), False
        while p.poll() is None:
            time.sleep(3)
            busy = flowgraph_running()
            try:
                if busy and not paused:
                    os.killpg(p.pid, signal.SIGSTOP)
                    paused = True
                elif not busy and paused:
                    os.killpg(p.pid, signal.SIGCONT)
                    paused = False
            except OSError:
                pass
            if not paused and time.time() - t0 > 90 * 60:
                os.killpg(p.pid, signal.SIGKILL)
                break
            if paused:
                t0 += 3                        # paused time doesn't count
        logf.close()
        pics = m_pick(outdir)
        if pics:
            return pics, pipe, ""
    return [], None, "no picture: SatDump found no Meteor data in the recording (weak or missed pass)"


def m_decode(meta_path, conf):
    meta = json.load(open(meta_path))
    obs = int(meta["obs"])
    rec = os.path.dirname(meta_path)
    raw = os.path.join(rec, "%d.raw" % obs)
    t0 = time.time()
    try:
        if not os.path.exists(raw) or not meta.get("samples"):
            m_log(M_DIR_HOST, obs=obs, norad=meta.get("norad"), note="not decoded: " + (meta.get("note") or "nothing was recorded"))
            return
        while flowgraph_running():             # don't compete with a pass being received
            time.sleep(15)
        outdir = os.path.join(rec, "satdump_%d" % obs)
        say("Meteor: decoding obs %d (%.0f s of signal) with SatDump" % (obs, meta.get("seconds", 0)))
        pics, pipe, why = m_satdump(raw, meta, outdir)
        kept = []
        for i, p in enumerate(pics, 1):
            name = "data_%d_meteor_%d.png" % (obs, i)
            dst = os.path.join(M_DIR_HOST, "out", name)
            shutil.copyfile(p, dst + ".tmp")
            os.replace(dst + ".tmp", dst)
            os.makedirs(PIC_DIR, exist_ok=True)
            shutil.copyfile(dst, os.path.join(PIC_DIR, name))
            kept.append({"file": name, "what": m_what(os.path.basename(p))})
            if conf.get("upload", True):    # the client uploads data_<obs>_* files to the observation
                r = dexec(["cp", "%s/out/%s" % (M_DIR, name), "/tmp/.satnogs/data/%s" % name], timeout=60)
                if r.returncode:
                    say("Meteor: couldn't hand %s to the client: %s" % (name, (r.stderr or "").strip()[-200:]))
        note = ("%d picture%s (%s)" % (len(kept), "" if len(kept) == 1 else "s", "80k" if pipe and pipe.endswith("80k") else "72k")
                if kept else why)
        if meta.get("peak", 1) and meta.get("peak") < 0.002:
            note += "; the signal feed was very quiet (gain too low?)"
        m_log(M_DIR_HOST, obs=obs, norad=meta.get("norad"), note=note, pictures=kept, secs=int(time.time() - t0),
              seconds=meta.get("seconds"))
        say("Meteor: obs %d: %s" % (obs, note))
        shutil.rmtree(outdir, ignore_errors=True)
    except Exception as e:
        m_log(M_DIR_HOST, obs=obs, norad=meta.get("norad"), note="decoding failed: %s" % str(e)[:160])
        say("Meteor: obs %d failed: %r" % (obs, e))
    finally:
        for f in (raw, meta_path):
            try:
                os.remove(f)
            except OSError:
                pass
        for f in os.listdir(os.path.join(M_DIR_HOST, "out")):   # pictures stay a week in the hand-over folder
            p = os.path.join(M_DIR_HOST, "out", f)
            if time.time() - os.path.getmtime(p) > 7 * 86400:
                os.remove(p)
        m_state["busy"] = None


def meteor_tick():
    """Called every few seconds by the main loop: start decoding the next finished recording."""
    conf = m_conf(M_DIR_HOST)
    if not conf.get("on"):
        return
    m_own_folder()
    if m_state["busy"]:
        return
    rec = os.path.join(M_DIR_HOST, "rec")
    try:
        names = sorted(f for f in os.listdir(rec) if re.fullmatch(r"\d+\.json", f))
    except OSError:
        return
    for f in names:
        p = os.path.join(rec, f)
        try:
            if not json.load(open(p)).get("done"):
                continue
        except (OSError, ValueError):
            continue
        import threading
        m_state["busy"] = f
        threading.Thread(target=m_decode, args=(p, conf), daemon=True).start()
        return
    for f in os.listdir(rec):                  # leftovers of a recorder that died (power cut)
        p = os.path.join(rec, f)
        if f.endswith((".part", ".pid")) and time.time() - os.path.getmtime(p) > 2 * 3600:
            try:
                os.remove(p)
            except OSError:
                pass


def main():
    os.makedirs(SENT, exist_ok=True)
    note(last_err=None, err_at=None, watcher_version=KIT_VERSION)   # settings may have changed: start clean
    say("SatNOGS Station Kit grader %s" % KIT_VERSION)
    m_sync_self()
    say("watching container %s for %s; results -> %s"
        % (CONTAINER, WF_GLOB, ("mqtt://%s:%s/%s" % (MQTT_HOST, MQTT_PORT, MQTT_TOPIC)) if MQTT_HOST else GRADES_DIR))
    last_size = {}      # path -> size seen on previous poll
    graded = set()      # paths already handled this run
    pic_size, pic_done = {}, set()
    ogg_size, ogg_done, sstv_seen = {}, set(), set()
    frame_seen = {}
    client_state = {}
    while True:
        try:
            current = list_waterfalls()
            for path, size in current.items():
                if path in graded:
                    continue
                m = ID_RE.search(os.path.basename(path))
                if not m:
                    graded.add(path)
                    continue
                obs_id = m.group(1)
                if already_done(obs_id):
                    graded.add(path)
                    continue
                if last_size.get(path) != size or size == 0:
                    continue  # still being written; check again next poll
                say("grading obs %s (%s)" % (obs_id, path))
                keep_waterfall(obs_id, path)
                r = dexec(["python3", GRADER, "--grade", obs_id, path], timeout=180)
                if r.returncode != 0:
                    say("grader failed for %s: %s" % (obs_id, (r.stderr or r.stdout).strip()[-500:]))
                elif not already_done(obs_id):
                    say("grader ran for %s but saved no result. Is %s writable by the container "
                        "user (uid 500)? Fix: sudo chown -R 500:500 %s"
                        % (obs_id, GRADES_DIR, GRADES_DIR))
                graded.add(path)
            last_size = current
            # forget paths the client has already uploaded and removed
            graded &= set(current)
            if PIC_N > 0:
                pics = list_waterfalls(PIC_GLOB)
                for path, size in pics.items():
                    if path not in pic_done and size > 0 and pic_size.get(path) == size:
                        keep_picture(path)       # same size on two polls: finished writing
                        pic_done.add(path)
                pic_size = pics
                pic_done &= set(pics)
            conf = sstv_conf()
            if conf:
                oggs = list_waterfalls(AUDIO_GLOB)
                for path, size in oggs.items():
                    if path not in ogg_done and size > 0 and ogg_size.get(path) == size:
                        sstv_start(path, conf)
                        ogg_done.add(path)
                ogg_size = oggs
                ogg_done &= set(oggs)
                sstv_collect(sstv_seen)
            if digi_on():
                fr = list_waterfalls(FRAME_GLOB)
                ready = [p for p, n in fr.items() if n > 0 and frame_seen.get(p) == n]   # same size on two polls
                frame_seen = fr
                if ready:
                    keep_frames(ready)
            meteor_tick()
            client_check(client_state)
        except subprocess.TimeoutExpired:
            say("docker exec timed out")
        except Exception as e:
            say("watch error: %r" % e)
        publish_pending()
        time.sleep(POLL)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] in ("pre", "post", "record"):   # kit_meteor.py, in the container
        try:
            if sys.argv[1] == "pre" and len(sys.argv) >= 6:
                m_pre(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5])
            elif sys.argv[1] == "post":
                m_post(sys.argv[2])
            elif sys.argv[1] == "record":
                m_record(int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]))
        except Exception as e:           # never hold up or break an observation
            print("kit_meteor: %r" % e, file=sys.stderr)
        sys.exit(0)
    main()
