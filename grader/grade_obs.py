#!/usr/bin/env python3
"""
SatNOGS station-side observation grader

Runs INSIDE the satnogs-client Docker container (it lives in the shared folder
/opt/satnogs-non-free, which is /var/lib/docker-bindmounts/satnogs_satnogs-client/
opt/satnogs-non-free on the Pi). grade_watcher.py on the host calls it once per
observation, as soon as the waterfall PNG is complete:

    python3 /opt/satnogs-non-free/grade_obs.py --grade <OBS_ID> <WATERFALL_PNG>
    python3 /opt/satnogs-non-free/grade_obs.py --file <PNG>     (test, prints only)

It never votes on SatNOGS. It writes a JSON verdict to
/opt/satnogs-non-free/grades/<OBS_ID>.json using three checks on the waterfall:
  a) wide centre-band per-row excess (robust z-score)
  b) narrow centre-band per-row excess, must beat the off-centre bands 2x
  c) 12-row packet-window score, centre minus off-centre
Rows where (b) and (c) agree are the strongest evidence of packets. Full-width
bursts (interference, e.g. 433 MHz sensors) are recorded separately.
"""
import glob
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

GRADES_DIR = "/opt/satnogs-non-free/grades"
APP_PATH = os.getenv("SATNOGS_APP_PATH", "/tmp/.satnogs")
OUTPUT_PATH = os.getenv("SATNOGS_OUTPUT_PATH", os.path.join(APP_PATH, "data"))
STATION_ID = os.getenv("SATNOGS_STATION_ID", "")   # set inside the satnogs-client container
WAIT_SECONDS = 180
POLL_SECONDS = 3
KIT_VERSION = "2026.12.27"   # SatNOGS Station Kit version (shown on the station dashboard)
EDGE_ROWS = 25


# ----------------------------------------------------------------- helpers
def log(msg):
    try:
        os.makedirs(GRADES_DIR, exist_ok=True)
        with open(os.path.join(GRADES_DIR, "grader.log"), "a") as f:
            f.write("%s %s\n" % (datetime.now(timezone.utc).isoformat(timespec="seconds"), msg))
    except Exception:
        pass


def load_png(path):
    import numpy as np
    try:
        from PIL import Image
        img = np.asarray(Image.open(path).convert("RGB"), dtype=np.float32)
    except ImportError:
        import matplotlib.image as mpimg
        img = mpimg.imread(path)[:, :, :3].astype(np.float32)
        if img.max() <= 1.0:
            img *= 255.0
    return img


def robust_z(v):
    import numpy as np
    med = np.median(v)
    mad = np.median(np.abs(v - med))
    if mad <= 0:
        mad = 0.01
    return (v - med) / mad


def plot_bounds(rgb):
    """Find the waterfall plot area (the big non-white block)."""
    import numpy as np
    h, w, _ = rgb.shape
    white = (rgb > 235).all(axis=2)
    mid = h // 2
    x0 = x1 = -1
    x = 0
    while x < w:
        if not white[mid, x]:
            r = x
            while r < w and not white[mid, r]:
                r += 1
            if r - x > 0.4 * w:
                x0, x1 = x, r - 1
                break
            x = r
        x += 1
    if x0 < 0:  # fall back to the standard 832x1603 layout
        return 75, 677, 10, 1590
    cx = (x0 + x1) // 2
    ys = np.where(~white[:, cx])[0]
    return x0 + 1, x1 - 1, int(ys.min()) + 3, int(ys.max()) - 3


def analyse(png_path):
    import numpy as np
    rgb = load_png(png_path)
    lum = 0.3 * rgb[:, :, 0] + 0.59 * rgb[:, :, 1] + 0.11 * rgb[:, :, 2]
    x0, x1, y0, y1 = plot_bounds(rgb)
    pw = x1 - x0 + 1
    cx = (x0 + x1) / 2.0
    s = pw / 602.0  # bands below were calibrated on a 602-px-wide plot

    def band(a, b):
        return int(round(cx + a * s)), int(round(cx + b * s))

    ya, yb = y0 + EDGE_ROWS, y1 - EDGE_ROWS
    rows = lum[ya:yb + 1, :]
    plot = rows[:, x0:x1 + 1]
    inner = plot[:, int(pw * 0.15):int(pw * 0.85)]
    rowmed = np.median(plot[:, ::2], axis=1)

    def bmean(a, b):
        lo, hi = band(a, b)
        return rows[:, lo:hi + 1].mean(axis=1) - rowmed

    # (a) wide centre band = middle 50% of plot width
    A = rows[:, x0 + int(pw * 0.25):x0 + int(pw * 0.75)].mean(axis=1) - rowmed
    az = robust_z(A)
    a_hits = (np.where(az > 6)[0] + ya).tolist()

    # (b) narrow centre band vs off-centre bands
    B = bmean(-43, 43)
    # compare with the QUIETER side band, so interference on one side
    # (busy bands such as 400-401 MHz) doesn't hide real packets
    Boff = np.minimum(bmean(-215, -129), bmean(129, 215))
    bz = robust_z(B)
    b_hits = (np.where((bz > 4.5) & (B > 2 * np.maximum(Boff, 0.01)))[0] + ya).tolist()

    # (c) 12-row packet window, centre minus off-centre
    Cc = bmean(-36, 36)
    Co = np.minimum(bmean(-196, -124), bmean(124, 196))
    k = np.ones(12) / 12.0
    win = np.convolve(Cc - Co, k, mode="valid")
    wz = robust_z(win)
    peaks = []
    for i in np.where(wz > 4)[0]:
        y = int(i) + ya + 6
        z = float(wz[i])
        if peaks and y - peaks[-1][0] < 20:
            if z > peaks[-1][1]:
                peaks[-1] = (y, z)
        else:
            peaks.append((y, z))

    both = [p for p in peaks if any(abs(y - p[0]) <= 10 for y in b_hits)]

    # (d) CW check: a keyed CW beacon is a line only ~2 px wide, often lasting just a
    # few seconds, which checks a-c average away. Per row, z-score every 3-px column
    # mean near the centre against the row's median and MAD. A real CW signal is
    # >= 5 hits in the same column (within 1 px) inside 60 rows; noise gives none.
    lo, hi = band(-30, 30)
    mad = np.median(np.abs(plot[:, ::2] - rowmed[:, None]), axis=1) * 1.4826
    mad[mad < 1e-6] = 1e-6
    sm = (rows[:, lo - 1:hi] + rows[:, lo:hi + 1] + rows[:, lo + 1:hi + 2]) / 3.0
    hit = (sm - rowmed[:, None]) / mad[:, None] > 2.2
    cw_rows = []                           # (centre row, column) of each line found
    for j in range(hit.shape[1]):
        ys = np.where(hit[:, max(0, j - 1):j + 2].any(axis=1))[0]
        for i in range(len(ys) - 4):
            if ys[i + 4] - ys[i] <= 60:
                cw_rows.append((int(ys[i] + ys[i + 4]) // 2 + ya, j))
                break
    cw_lines = []                          # merge neighbouring columns: [row, columns, last column]
    for y, j in cw_rows:
        if cw_lines and abs(y - cw_lines[-1][0]) <= 60 and j - cw_lines[-1][2] <= 2:
            cw_lines[-1][1] += 1
            cw_lines[-1][2] = j
        else:
            cw_lines.append([y, 1, j])
    # a real CW line is straight (3-4 columns wide); a slanted or curved carrier
    # drifting through the centre covers 10+ columns per piece: ignore those
    cw_lines = [c for c in cw_lines if c[1] <= 6]

    # full-width bursts: the whole row lights up (SDR overload from a strong
    # nearby transmitter, impulse noise, or a wide signal such as LoRa)
    mz = robust_z(rowmed)
    wide = []
    for i in np.where(mz > 6)[0]:
        y = int(i) + ya
        z = float(mz[i])
        if wide and y - wide[-1][0] < 6:
            if z > wide[-1][1]:
                wide[-1] = (y, z)
        else:
            wide.append((y, z))

    # time position: 0 = start of pass (bottom of image), 1 = end (top)
    def frac(y):
        return round((y1 - y) / float(y1 - y0), 3)

    spacing = None
    if len(both) >= 3:
        ys = sorted(p[0] for p in both)
        d = np.diff(ys)
        spacing = round(float(np.median(d)) / (y1 - y0), 4)

    cw = [[c[0], c[1], frac(c[0])] for c in cw_lines]
    strongest = max([p[1] for p in both], default=0.0)
    if len(both) >= 2 or strongest >= 8 or len(a_hits) >= 3:
        verdict, conf = "signal", "high" if (len(both) >= 3 or strongest >= 10) else "medium"
    elif cw:
        verdict, conf = "signal", "high" if len(cw) >= 2 else "medium"
    elif len(both) == 1 or len(peaks) >= 4:
        verdict, conf = "possible", "low"
    else:
        verdict, conf = "no_signal", "medium" if peaks else "high"

    return {
        "verdict": verdict,
        "confidence": conf,
        "checks": {
            "a_max_z": round(float(az.max()), 1),
            "a_hits": len(a_hits),
            "b_hits": len(b_hits),
            "c_peaks": [[p[0], round(p[1], 1)] for p in peaks],
            "both": [[p[0], round(p[1], 1), frac(p[0])] for p in both],
            "both_spacing_frac": spacing,
            "wide_bursts": [[w[0], round(w[1], 1), frac(w[0])] for w in wide],
            "cw": cw,
        },
        "plot_bounds": [x0, x1, y0, y1],
        "image_size": [int(rgb.shape[1]), int(rgb.shape[0])],
    }


def inventory(obs_id):
    out = []
    for root in sorted({APP_PATH, OUTPUT_PATH}):
        for p in glob.glob(os.path.join(root, "*")):
            if os.path.isfile(p):
                try:
                    out.append([p, os.path.getsize(p)])
                except OSError:
                    pass
    return out


def find_png(obs_id):
    pats = [os.path.join(OUTPUT_PATH, "waterfall_%s_*.png" % obs_id),
            os.path.join(APP_PATH, "**", "waterfall_%s_*.png" % obs_id)]
    for pat in pats:
        hits = glob.glob(pat, recursive=True)
        if hits:
            return sorted(hits)[-1]
    return None


# ------------------------------------------------------------------ worker
def worker(obs_id, freq, baud):
    result = {
        "obs_id": int(obs_id) if obs_id.isdigit() else obs_id,
        "station": STATION_ID,
        "freq": freq,
        "baud": baud,
        "grader_version": 4,
        "kit_version": KIT_VERSION,
        "source": "png",
        "url": "https://network.satnogs.org/observations/%s/" % obs_id,
    }
    t0 = time.time()
    seen_inventory = []
    png = None
    while time.time() - t0 < WAIT_SECONDS:
        inv = inventory(obs_id)
        if inv:
            seen_inventory = inv
        png = find_png(obs_id)
        if png:
            time.sleep(2)  # let the client finish writing it
            break
        time.sleep(POLL_SECONDS)

    result["files_seen"] = seen_inventory
    result["graded_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if not png:
        result.update(verdict="error", confidence="none",
                      error="waterfall PNG not found within %ds" % WAIT_SECONDS)
    else:
        result["png"] = png
        try:
            result.update(analyse(png))
        except Exception as e:  # never let the grader break anything
            result.update(verdict="error", confidence="none", error=repr(e))

    os.makedirs(GRADES_DIR, exist_ok=True)
    tmp = os.path.join(GRADES_DIR, ".%s.json.tmp" % obs_id)
    with open(tmp, "w") as f:
        json.dump(result, f, indent=1)
    os.replace(tmp, os.path.join(GRADES_DIR, "%s.json" % obs_id))
    log("obs %s -> %s (%s)" % (obs_id, result.get("verdict"), result.get("confidence")))


def grade_png_now(obs_id, png):
    """Grade one waterfall PNG straight away and write the JSON result."""
    result = {
        "obs_id": int(obs_id) if obs_id.isdigit() else obs_id,
        "station": STATION_ID,
        "freq": "",
        "baud": "",
        "grader_version": 4,
        "kit_version": KIT_VERSION,
        "source": "png",
        "url": "https://network.satnogs.org/observations/%s/" % obs_id,
        "png": png,
        "files_seen": inventory(obs_id),
        "graded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    try:
        result.update(analyse(png))
    except Exception as e:
        result.update(verdict="error", confidence="none", error=repr(e))
    os.makedirs(GRADES_DIR, exist_ok=True)
    tmp = os.path.join(GRADES_DIR, ".%s.json.tmp" % obs_id)
    with open(tmp, "w") as f:
        json.dump(result, f, indent=1)
    os.replace(tmp, os.path.join(GRADES_DIR, "%s.json" % obs_id))
    log("obs %s -> %s (%s)" % (obs_id, result.get("verdict"), result.get("confidence")))


# -------------------------------------------------------------------- main
def main(argv):
    if len(argv) >= 2 and argv[1] == "--worker":
        worker(*(argv[2:5] + [""] * (5 - len(argv))))
        return 0
    if len(argv) >= 4 and argv[1] == "--grade":
        # called by grade_watcher.py on the host: grade_obs.py --grade ID PNG
        grade_png_now(argv[2], argv[3])
        return 0
    if len(argv) >= 2 and argv[1] == "--file":
        # manual test: grade_obs.py --file /path/waterfall.png
        print(json.dumps(analyse(argv[2]), indent=1))
        return 0
    if len(argv) < 2:
        log("called without observation id: %r" % argv)
        return 0
    obs_id = argv[1]
    freq = argv[2] if len(argv) > 2 else ""
    baud = argv[3] if len(argv) > 3 else ""
    # detach so the SatNOGS client is not blocked
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "--worker", obs_id, freq, baud],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    log("obs %s queued" % obs_id)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except Exception as e:
        log("fatal: %r" % e)
        sys.exit(0)  # never fail the observation job
