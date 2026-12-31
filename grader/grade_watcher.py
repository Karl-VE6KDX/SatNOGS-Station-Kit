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
KIT_VERSION = "2026.46.0"   # SatNOGS Station Kit version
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


def main():
    os.makedirs(SENT, exist_ok=True)
    note(last_err=None, err_at=None, watcher_version=KIT_VERSION)   # settings may have changed: start clean
    say("SatNOGS Station Kit grader %s" % KIT_VERSION)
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
            client_check(client_state)
        except subprocess.TimeoutExpired:
            say("docker exec timed out")
        except Exception as e:
            say("watch error: %r" % e)
        publish_pending()
        time.sleep(POLL)


if __name__ == "__main__":
    main()
