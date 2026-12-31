#!/usr/bin/env python3
"""
SSTV pictures for the SatNOGS Station Kit.

Runs inside the satnogs-client container. grade_watcher.py (on the host) starts it
for each finished pass while "Decode SSTV" is on in the station dashboard:

    kit_sstv.py --obs <ID> --audio /tmp/.satnogs/data/satnogs_<ID>_<time>.ogg \
                --sats 25544,57172 [--upload]

It looks up which satellite the pass was for, and only for satellites on the list:
  1. copies the pass recording somewhere safe (the client uploads and deletes it),
  2. waits its turn (one decode at a time, at the lowest priority),
  3. finds every SSTV picture in the recording (Robot 36/72, Martin 1/2,
     Scottie 1/2/DX, PD 90/120/180), straightens it, and throws away "pictures" that
     are only noise,
  4. saves each one as sstv/out/data_<ID>_sstv_<n>.png for the dashboard, and with
     --upload also hands it to the SatNOGS client, which uploads it to the
     observation like any decoded data.

Test on a recording:  kit_sstv.py --file pass.ogg [--out folder]

Part of the SatNOGS Station Kit, GPL-3.0. The SSTV mode timings and the overall
method follow the sstv decoder by colaclanth (https://github.com/colaclanth/sstv,
GPL-3.0); the decoding itself was rewritten here to run fast on a Raspberry Pi.
"""
import argparse
import fcntl
import json
import os
import re
import shutil
import sys
import time
import urllib.request

KIT_VERSION = "2026.47.0"   # SatNOGS Station Kit version
HOME = os.getenv("KIT_SSTV_HOME", "/opt/satnogs-non-free/sstv")
DATA = os.getenv("SATNOGS_OUTPUT_PATH", "/tmp/.satnogs/data")
API = os.getenv("SATNOGS_NETWORK_API_URL", "https://network.satnogs.org/api/").rstrip("/") + "/"
RATE = 12000            # work at 12 kHz: SSTV tones are 1100-2300 Hz
MIN_CORR = 0.15         # neighbouring rows of a real picture look alike; noise doesn't
LOG_N = 60

# ---------- SSTV modes ----------
# Each: name, width, rows, line time, sync offset, sync length, extra start gap, rows per line,
# channels [(offset, scan time)], colour layout. Times in seconds from the start of a line.
def _martin(name, scan):
    sync, sep = 0.004862, 0.000572
    off = [sync + sep + k * (scan + sep) for k in range(3)]
    return dict(name=name, w=320, h=256, line=sync + sep + 3 * (scan + sep), sync=0.0, slen=sync,
                gap=0.0, rows=1, ch=[(o, scan) for o in off], col="GBR")


def _scottie(name, scan):
    sep, sync, porch = 0.0015, 0.009, 0.0015
    g, b = sep, sep + scan + sep
    s = b + scan
    r = s + sync + porch
    return dict(name=name, w=320, h=256, line=r + scan, sync=s, slen=sync, gap=sync,
                rows=1, ch=[(g, scan), (b, scan), (r, scan)], col="GBR")


def _pd(name, scan, w, h):
    sync, porch = 0.020, 0.00208
    off = [sync + porch + k * scan for k in range(4)]
    return dict(name=name, w=w, h=h, line=sync + porch + 4 * scan, sync=0.0, slen=sync,
                gap=0.0, rows=2, ch=[(o, scan) for o in off], col="PD")


MODES = {
    8: dict(name="Robot 36", w=320, h=240, line=0.150, sync=0.0, slen=0.009, gap=0.0, rows=1,
            ch=[(0.012, 0.088), (0.106, 0.044)], sep=(0.100, 0.0045), col="R36"),
    12: dict(name="Robot 72", w=320, h=240, line=0.300, sync=0.0, slen=0.009, gap=0.0, rows=1,
             ch=[(0.012, 0.138), (0.156, 0.069), (0.231, 0.069)], col="R72"),
    44: _martin("Martin 1", 0.146432), 40: _martin("Martin 2", 0.073216),
    60: _scottie("Scottie 1", 0.138240), 56: _scottie("Scottie 2", 0.088064),
    76: _scottie("Scottie DX", 0.345600),
    99: _pd("PD 90", 0.170240, 320, 256), 95: _pd("PD 120", 0.121600, 640, 496),
    96: _pd("PD 180", 0.183040, 640, 496),
}


def say(msg):
    print("[sstv] " + msg, flush=True)


# ---------- signal ----------
SMOOTH = 6               # samples (0.5 ms) the phase steps are averaged over before taking the frequency


def load_audio(path):
    """Audio file -> mono samples at RATE."""
    import soundfile
    from scipy import signal
    x, sr = soundfile.read(path, dtype="float32", always_2d=True)
    x = x.mean(axis=1)
    if sr != RATE:
        from math import gcd
        g = gcd(int(sr), RATE)
        x = signal.resample_poly(x, RATE // g, int(sr) // g).astype("float32")
    return x


def track(x):
    """Samples -> instantaneous frequency (Hz). The phase steps are averaged as complex numbers over SMOOTH
    samples first: on noisy FM audio (a weak pass) that keeps the noise from dragging every reading towards the
    middle of the band, where plain per-sample readings left the picture unreadable."""
    import numpy as np
    from scipy import signal
    sos = signal.butter(4, [900, 2500], btype="bandpass", fs=RATE, output="sos")
    x = signal.sosfiltfilt(sos, x).astype("float32")
    f = np.empty(len(x), dtype="float32")
    ker = np.ones(SMOOTH, dtype="float32") / SMOOTH
    n, pad = 1 << 19, 2048                       # analytic signal in pieces: little memory on a Pi
    for a in range(0, len(x), n):
        lo, hi = max(0, a - pad), min(len(x), a + n + pad)
        z = signal.hilbert(x[lo:hi])
        p = z[1:] * np.conj(z[:-1])
        p = np.convolve(np.concatenate([p, p[-1:]]), ker, "same")
        d = np.angle(p) * (RATE / (2 * np.pi))
        f[a:min(len(x), a + n)] = d[a - lo:a - lo + min(n, len(x) - a)]
    return np.clip(f, 700, 2700)


def load(path):
    """Audio file -> instantaneous frequency (Hz) at RATE samples per second."""
    return track(load_audio(path))


class Tones:
    """Narrow-band energy of the header tones. A weak pass can bury the header in noise across the whole audio
    band (the frequency track then wanders), yet in an 80 Hz band around 1900 Hz the leader still stands well
    clear (VA6RPI's QMR-KWT 2 pass 15765996: +15 dB)."""
    def __init__(self, x):
        import numpy as np
        self.x, self.n = x, len(x)
        self.cache = {}
        self.np = np

    def env(self, fr, bw=80, avg=0.0):
        key = (fr, bw, avg)
        if key not in self.cache:
            from scipy import signal
            np = self.np
            sos = signal.butter(3, [fr - bw / 2, fr + bw / 2], btype="bandpass", fs=RATE, output="sos")
            y = signal.sosfiltfilt(sos, self.x).astype("float32") ** 2
            k = int(avg * RATE)
            if k > 1:
                y = np.convolve(y, np.ones(k, dtype="float32") / k, "same")
            self.cache[key] = np.concatenate([[0.0], np.cumsum(y, dtype="float64")])
        return self.cache[key]

    def mean(self, fr, a, b, bw=80):
        cs = self.env(fr, bw)
        a, b = max(0, min(a, self.n)), max(0, min(b, self.n))
        return (cs[b] - cs[a]) / max(b - a, 1)


def find_headers_tones(tn):
    """Header ends found from the 1900 Hz leader's energy: two 300 ms leaders (with a 10 ms break) well above
    the noise beside them. Returns sample positions just after the start bit, like find_headers."""
    import numpy as np
    ms = RATE // 1000
    e = tn.env(1900)
    ref = [tn.env(f) for f in (1650, 2150, 2600)]
    L = 600 * ms
    pos = np.arange(0, tn.n - L - 300 * ms, 5 * ms)
    if not len(pos):
        return []
    lead = (e[pos + L] - e[pos]) / L
    noise = sum((r[pos + L] - r[pos]) for r in ref) / (3 * L)
    ratio = lead / np.maximum(noise, 1e-12)
    out, i = [], 0
    idx = np.flatnonzero(ratio > 6)               # the leader is 8 dB above the noise beside it
    while i < len(idx):
        j = i
        while j + 1 < len(idx) and idx[j + 1] - idx[j] <= 20:
            j += 1
        run = idx[i:j + 1]
        best = run[np.argmax(ratio[run])]
        out.append(int(pos[best] + L + 30 * ms))     # leader, break, leader (600 ms), then the 30 ms start bit
        i = j + 1
    return out


def read_vis_tones(tn, start):
    """VIS bits from the energy at 1100 Hz (1) and 1300 Hz (0). The start is known to within ~20 ms, so try
    nearby starts and keep the reading whose bits are clearest."""
    import numpy as np
    bit = int(0.030 * RATE)
    best, why = (None, None, 0.0), None
    for sh in range(-24, 25, 3):
        st = start + sh * RATE // 1000
        bits, conf = [], 0.0
        for k in range(8):
            a = st + k * bit + bit // 6
            b = st + k * bit + bit * 5 // 6
            e1, e0 = tn.mean(1100, a, b, 100), tn.mean(1300, a, b, 100)
            bits.append(1 if e1 > e0 else 0)
            conf += abs(np.log((e1 + 1e-12) / (e0 + 1e-12)))
        if sum(bits) % 2:
            why = why or "parity error"
            continue
        v = sum(b << k for k, b in enumerate(bits[:7]))
        if v not in MODES:
            why = "unsupported mode (VIS %d)" % v
            continue
        if conf > best[2]:
            best = (v, st, conf)
    return (best[0], best[1], None) if best[0] is not None else (None, None, why)


class Track:
    """Fast means over any stretch of the frequency track (running sums)."""
    def __init__(self, f):
        import numpy as np
        self.n = len(f)
        self.f = np.concatenate([[0.0], np.cumsum(f, dtype="float64")])
        self.d12 = np.concatenate([[0.0], np.cumsum(np.abs(f - 1200), dtype="float64")])
        self.d19 = np.concatenate([[0.0], np.cumsum(np.abs(f - 1900), dtype="float64")])

    def mean(self, cs, a, b):
        import numpy as np
        a = np.clip(a, 0, self.n)
        b = np.clip(np.maximum(b, a + 1), 0, self.n)
        return (cs[b] - cs[a]) / np.maximum(b - a, 1)


def find_headers(t):
    """Sample positions just after each SSTV calibration header (leader, break, leader, start bit)."""
    import numpy as np
    ms = RATE // 1000
    pos = np.arange(0, t.n - 700 * ms, ms)
    if not len(pos):
        return []
    s = lambda cs, a, b: t.mean(cs, pos + a * ms, pos + b * ms)
    l1, l2 = s(t.d19, 20, 290), s(t.d19, 330, 590)
    br, vs = s(t.d12, 302, 308), s(t.d12, 614, 636)
    ok = (l1 < 90) & (l2 < 90) & (br < 250) & (vs < 170)          # clean signal
    m1, m2 = s(t.f, 20, 290), s(t.f, 330, 590)                      # noisy: averages still show the tones
    lead = (m1 + m2) / 2
    ok |= (np.abs(m1 - 1900) < 70) & (np.abs(m2 - 1900) < 70) & \
          (s(t.f, 302, 308) < lead - 250) & (s(t.f, 614, 636) < lead - 250)
    score = l1 + l2 + br / 3 + vs / 2
    out, i = [], 0
    idx = np.flatnonzero(ok)
    while i < len(idx):
        j = i
        while j + 1 < len(idx) and idx[j + 1] - idx[j] <= 30:
            j += 1
        run = idx[i:j + 1]
        out.append(int(pos[run[np.argmin(score[run])]] + 640 * ms))
        i = j + 1
    return out


def read_vis(t, start):
    import numpy as np
    bit = int(0.030 * RATE)
    bits = []
    for k in range(8):
        a = start + k * bit
        fr = float(t.mean(t.f, np.array([a + bit // 6]), np.array([a + bit * 5 // 6]))[0])
        if not 950 < fr < 1450:
            return None, None                  # not VIS tones: picture content that looked like a header
        bits.append(1 if fr < 1200 else 0)
    if sum(bits) % 2:
        return None, "parity error"
    v = sum(b << k for k, b in enumerate(bits[:7]))
    return (v, None) if v in MODES else (None, "unsupported mode (VIS %d)" % v)


def decode_at(t, start, m):
    """Decode one picture starting at sample `start`. Returns (RGB array, info) or (None, why)."""
    import numpy as np
    nl = -(-m["h"] // m["rows"])
    line, sync = m["line"] * RATE, m["sync"] * RATE
    slen = max(2, int(m["slen"] * RATE * 0.8))
    nominal = start + np.arange(nl) * line + sync + (m["slen"] - m["slen"] * 0.8) / 2 * RATE
    K = int(0.012 * RATE)                      # timing can be off by a start-sync pulse or so
    cand = (nominal[:, None] + np.arange(-K, K + 1)[None, :]).astype(np.int64)
    dev = t.mean(t.d12, cand, cand + slen)
    best = cand[np.arange(nl), dev.argmin(1)].astype(float)
    good = dev.min(1) < 150
    have = nominal + slen < t.n
    lines = np.arange(nl)
    fit = nominal.copy()
    use = good & have
    if use.sum() >= max(8, nl // 10):
        keep = use.copy()
        for _ in range(3):
            p = np.polyfit(lines[keep], best[keep], 1)
            res = np.abs(best - np.polyval(p, lines))
            new = use & (res < 0.0015 * RATE)
            if new.sum() < 8:
                break
            keep = new
        fit = np.polyval(p, lines)
    ls = fit - sync - (m["slen"] - m["slen"] * 0.8) / 2 * RATE      # line starts
    chans, end = [], 0
    for off, scan in m["ch"]:
        w = m["w"]
        px = scan / w * RATE
        c = ls[:, None] + off * RATE + (np.arange(w)[None, :] + 0.5) * px
        a = np.round(c - px / 2).astype(np.int64)
        b = a + max(1, int(round(px)))
        end = max(end, int(b[:, -1].max()) if len(b) else 0)
        v = t.mean(t.f, a, b)
        v[b >= t.n] = np.nan
        chans.append(np.clip((v - 1500) / 800 * 255, 0, 255))
    full = ~np.isnan(np.stack(chans)).any(axis=(0, 2))
    got = int(full.sum())
    if got < nl // 4:
        return None, "recording ends before a quarter of the picture"
    chans = [np.nan_to_num(c[:got]) for c in chans]
    from PIL import Image
    u8 = lambda a: np.clip(a, 0, 255).astype("uint8")
    col = m["col"]
    if col == "GBR":
        rgb = np.stack([chans[2], chans[0], chans[1]], -1)
    else:
        if col == "R36":
            so, sl = m["sep"]
            sa = (ls[:got] + so * RATE).astype(np.int64)
            is_r = t.mean(t.f, sa, sa + int(sl * RATE)) < 1900       # 1500 Hz: R-Y line, 2300: B-Y
            y, c = chans
            idx = np.arange(got)
            def pick(want):                     # this row's colour if it carries it, else a neighbour's
                src = np.where(want, idx, -1)
                for d in (-1, 1):
                    nb = np.clip(idx + d, 0, got - 1)
                    src = np.where((src < 0) & want[nb], nb, src)
                return c[np.where(src < 0, idx, src)]
            cr, cb = pick(is_r), pick(~is_r)
        elif col == "R72":
            y, cr, cb = chans
        else:                                                     # PD: Y even, R-Y, B-Y, Y odd
            y0, cr0, cb0, y1 = chans
            y = np.empty((got * 2, m["w"])); y[0::2], y[1::2] = y0, y1
            cr, cb = np.repeat(cr0, 2, 0), np.repeat(cb0, 2, 0)
        img = Image.merge("YCbCr", [Image.fromarray(u8(a)) for a in (y, cb, cr)]).convert("RGB")
        rgb = np.asarray(img).astype(float)
    rgb = rgb[:m["h"]]
    g = rgb.mean(-1)
    g = g - g.mean(1, keepdims=True)
    num = (g[1:] * g[:-1]).sum(1)
    den = np.sqrt((g[1:] ** 2).sum(1) * (g[:-1] ** 2).sum(1)) + 1e-9
    corr = float(np.median(num / den)) if len(num) else 0.0
    info = {"mode": m["name"], "rows": int(rgb.shape[0]), "of": m["h"], "corr": round(corr, 2),
            "sync": round(float(good[:got].mean()), 2), "end": int(ls[min(got, nl - 1)] + line)}
    if corr < MIN_CORR or g.std() < 4:
        return None, "looked like noise (row match %.2f)" % corr
    return u8(rgb), info


def denoise(rgb):
    """Median smoothing for a noisy picture: light on brightness, stronger on colour (Robot modes send colour
    on alternate lines, so it carries the most noise)."""
    from PIL import Image, ImageFilter
    import numpy as np
    y, cb, cr = Image.fromarray(rgb).convert("YCbCr").split()
    out = Image.merge("YCbCr", [y.filter(ImageFilter.MedianFilter(3)), cb.filter(ImageFilter.MedianFilter(7)),
                                cr.filter(ImageFilter.MedianFilter(7))]).convert("RGB")
    return np.asarray(out)


def decode_file(path):
    """All pictures in a recording: [(RGB array, info)], plus notes on headers that didn't decode."""
    x = load_audio(path)
    t, tn = Track(track(x)), Tones(x)
    pics, notes, after = [], [], 0
    heads = sorted([(h, "f") for h in find_headers(t)] + [(h, "e") for h in find_headers_tones(tn)])
    merged = []
    for h, how in heads:                          # the same header found both ways: keep the first
        if merged and h - merged[-1][0] < int(0.1 * RATE):
            continue
        merged.append((h, how))
    for h, how in merged:
        if h < after:
            continue
        v, why = read_vis(t, h)
        if v is None:
            v, st, why2 = read_vis_tones(tn, h)
            if v is not None:
                h = st
            else:
                why = why or why2
        if v is None:
            if why and len(notes) < 10:
                notes.append("%.0f s: %s" % (h / RATE, why))
            continue
        m = MODES[v]
        img, info = decode_at(t, h + int(0.270 * RATE) + int(m["gap"] * RATE), m)
        if img is None:
            notes.append("%.0f s: %s, %s" % (h / RATE, m["name"], info))
            after = h + int(0.3 * RATE)
            continue
        info["at_s"] = round(h / RATE, 1)
        if info["corr"] < 0.6:                     # a noisy picture: smooth it
            img = denoise(img)
            info["smoothed"] = True
        pics.append((img, info))
        after = info["end"]
    return pics, notes


# ---------- running for a pass ----------
def obs_info(obs):
    for i in range(3):
        try:
            req = urllib.request.Request(API + "observations/%s/?format=json" % obs,
                                         headers={"User-Agent": "SatNOGS-Station-Kit/" + KIT_VERSION})
            return json.load(urllib.request.urlopen(req, timeout=30))
        except Exception as e:
            err = e
            time.sleep(10 * (i + 1))
    raise RuntimeError("couldn't read observation %s from SatNOGS: %s" % (obs, err))


def log_result(entry):
    path = os.path.join(HOME, "log.json")
    try:
        log = json.load(open(path))
    except (OSError, ValueError):
        log = []
    log = ([entry] + [e for e in log if e.get("obs") != entry.get("obs")])[:LOG_N]
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(log, f)
    os.replace(tmp, path)


def save_png(rgb, path):
    from PIL import Image
    tmp = os.path.join(os.path.dirname(path), "receiving_" + os.path.basename(path))
    Image.fromarray(rgb).save(tmp, format="PNG")
    os.replace(tmp, path)


def run_pass(a):
    obs = str(a.obs)
    if not re.fullmatch(r"\d{1,10}", obs):
        sys.exit("bad observation id")
    sats = {int(s) for s in re.findall(r"\d+", a.sats or "")}
    tmpd = "/tmp/kit-sstv"
    os.makedirs(tmpd, exist_ok=True)
    copy = os.path.join(tmpd, "%s.ogg" % obs)
    shutil.copyfile(a.audio, copy)                     # first, before the client uploads and deletes it
    try:
        o = obs_info(obs)
    except Exception:
        os.remove(copy)
        raise
    try:
        _run(a, obs, o, sats, copy)
    finally:
        if os.path.exists(copy):
            os.remove(copy)


def _run(a, obs, o, sats, copy):
    norad, mode = o.get("norad_cat_id"), (o.get("transmitter_mode") or "")
    if norad not in sats:
        return                                         # not an SSTV satellite on the list: nothing to do
    entry = {"obs": int(obs), "norad": norad, "sat": o.get("tle0") or "", "tx_mode": mode,
             "at": int(time.time()), "pictures": []}
    if not re.search(r"FM|SSTV", mode, re.I):
        entry["note"] = "skipped: the %s transmitter isn't FM audio; schedule the SSTV/FM one" % (mode or "?")
        log_result(entry)
        return
    out = os.path.join(HOME, "out")
    os.makedirs(out, exist_ok=True)
    olds = sorted((f for f in os.listdir(out) if f.endswith(".png")),
                  key=lambda f: os.path.getmtime(os.path.join(out, f)))
    for f in olds[:-100]:                              # keep the newest 100 here
        os.remove(os.path.join(out, f))
    entry["note"] = "waiting to decode"
    log_result(entry)
    with open(os.path.join(HOME, ".lock"), "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)                 # one decode at a time
        t0 = time.time()
        try:
            pics, notes = decode_file(copy)
        except Exception as e:
            pics, notes = [], ["decoder error: %r" % e]
        for n, (img, info) in enumerate(pics, 1):
            name = "data_%s_sstv_%d.png" % (obs, n)
            save_png(img, os.path.join(out, name))
            if a.upload:
                try:
                    save_png(img, os.path.join(DATA, name))   # the client uploads data_<ID>_* files
                    info["uploaded"] = True
                except OSError as e:
                    info["upload_err"] = str(e)[:100]
            info["file"] = name
            entry["pictures"].append(info)
        entry["note"] = ("%d picture%s" % (len(pics), "" if len(pics) == 1 else "s")) if pics else \
            ("no SSTV picture found" + (" (%s)" % "; ".join(notes[:3]) if notes else ""))
        entry["secs"] = round(time.time() - t0)
        log_result(entry)
    say("obs %s: %s" % (obs, entry["note"]))


def main():
    p = argparse.ArgumentParser(description="SSTV pictures from SatNOGS pass recordings")
    p.add_argument("--obs")
    p.add_argument("--audio")
    p.add_argument("--sats", default="")
    p.add_argument("--upload", action="store_true")
    p.add_argument("--file", help="test: decode this recording and save the pictures")
    p.add_argument("--out", default=".")
    a = p.parse_args()
    try:
        os.nice(19)
    except OSError:
        pass
    if a.file:
        t0 = time.time()
        pics, notes = decode_file(a.file)
        for n, (img, info) in enumerate(pics, 1):
            path = os.path.join(a.out, "sstv_%d.png" % n)
            save_png(img, path)
            say("%s: %s" % (path, json.dumps(info)))
        for n in notes:
            say("not decoded: " + n)
        say("%d picture(s) in %.1f s" % (len(pics), time.time() - t0))
        return
    if not (a.obs and a.audio):
        p.error("--obs and --audio are needed (or --file to test)")
    run_pass(a)


if __name__ == "__main__":
    main()
