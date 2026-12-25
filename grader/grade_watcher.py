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
KIT_VERSION = "2027.01.02"   # SatNOGS Station Kit version
POLL = int(os.getenv("POLL_SECONDS", "5"))
STATUS = os.getenv("STATUS_FILE", "/var/lib/satnogs-grader/status.json")   # read by the station dashboard
KEEP_DIR = os.getenv("WATERFALL_KEEP_DIR", "/var/lib/satnogs-grader/waterfalls")   # shown on the dashboard
KEEP_N = int(os.getenv("WATERFALL_KEEP", "10"))       # how many recent waterfall pictures to keep
# decoded pictures (SSTV, weather images, ...) the client writes as data_<obs>_*.png/.jpg before uploading
PIC_GLOB = os.getenv("PICTURE_GLOB", "/tmp/.satnogs/data/data_*.png /tmp/.satnogs/data/data_*.jpg")
PIC_DIR = os.getenv("PICTURE_KEEP_DIR", "/var/lib/satnogs-grader/pictures")
PIC_N = int(os.getenv("PICTURE_KEEP", "40"))
PIC_RE = re.compile(r"^data_(\d+)_[A-Za-z0-9._-]*\.(png|jpg)$")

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


def main():
    os.makedirs(SENT, exist_ok=True)
    note(last_err=None, err_at=None, watcher_version=KIT_VERSION)   # settings may have changed: start clean
    say("SatNOGS Station Kit grader %s" % KIT_VERSION)
    say("watching container %s for %s; results -> %s"
        % (CONTAINER, WF_GLOB, ("mqtt://%s:%s/%s" % (MQTT_HOST, MQTT_PORT, MQTT_TOPIC)) if MQTT_HOST else GRADES_DIR))
    last_size = {}      # path -> size seen on previous poll
    graded = set()      # paths already handled this run
    pic_size, pic_done = {}, set()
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
        except subprocess.TimeoutExpired:
            say("docker exec timed out")
        except Exception as e:
            say("watch error: %r" % e)
        publish_pending()
        time.sleep(POLL)


if __name__ == "__main__":
    main()
