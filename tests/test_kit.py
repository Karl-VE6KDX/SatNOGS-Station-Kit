"""Checks run on every pull request (GitHub Actions) and before each release.

    python3 -m unittest discover -s tests -v

Needs Python 3 with PyYAML; sgp4 and Node.js are used when present (their tests are skipped
otherwise). Nothing here talks to SatNOGS: network calls are replaced with test data.
"""
import types, gzip, importlib.util, io, json, os, shutil, stat, subprocess, sys, tempfile, time, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="kit-tests-")
os.environ.update(DASH_STATE=os.path.join(TMP, "state"), DASH_BINDMOUNTS=os.path.join(TMP, "bm"),
                  DASH_WATERFALLS=os.path.join(TMP, "wf"), DASH_PICTURES=os.path.join(TMP, "pics"))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


dash = load("dash", "dashboard/satnogs-dash.py")

# JAMX01: six-digit NORAD number, orbit data in the "Alpha-5" format, named "OBJECT F" by Space-Track
JAMX_TLE = ["1 A0470U 26195F   26359.15672024  .00004430  00000-0  26893-3 0  9998",
            "2 A0470  97.5324  71.0464 0011708 209.1853 150.8724 15.10972755 18424"]
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


class Build(unittest.TestCase):
    def test_built_files_up_to_date(self):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "build.py"), "--check"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def test_versions_match(self):
        v = open(os.path.join(ROOT, "KIT_VERSION")).read().strip()
        for path in ("dashboard/satnogs-dash.py", "grader/grade_obs.py", "grader/grade_watcher.py", "grader/kit_sstv.py"):
            self.assertIn('KIT_VERSION = "%s"' % v, open(os.path.join(ROOT, path)).read(), path)

    def test_old_version_file_frozen(self):
        # older dashboards read VERSION and only accept date-style numbers: it must stay above them all
        v = open(os.path.join(ROOT, "VERSION")).read().strip()
        self.assertEqual(v, "2027.01.03")

    @unittest.skipUnless(shutil.which("node"), "Node.js not installed")
    def test_page_script_syntax(self):
        page = dash.PAGE
        js = page[page.index("<script>") + 8:page.rindex("</script>")]
        f = os.path.join(TMP, "page.js")
        with open(f, "w") as fh:
            fh.write(js)
        r = subprocess.run(["node", "--check", f], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_page_compressed_copy(self):
        self.assertEqual(gzip.decompress(dash.PAGE_GZ[0]).decode(), dash.PAGE)


class Versions(unittest.TestCase):
    def test_order(self):
        k = dash.kit_key
        self.assertGreater(k("2026.31.0"), k("2027.01.02"))
        self.assertGreater(k("2026.31.0"), k("2026.12.31"))
        self.assertGreater(k("2026.31.1"), k("2026.31.0"))
        self.assertGreater(k("2026.32.0"), k("2026.31.9"))
        self.assertGreater(k("2027.40.0"), k("2026.99.9"))
        self.assertEqual(k("2026.31"), k("2026.31.0"))


class WaitingToGrade(unittest.TestCase):
    def test_failed_check_is_not_reported_as_none_waiting(self):
        dash.TO_GRADE.update(res=None, err="SatNOGS HTTP 504", at=time.time())
        self.assertEqual(dash.to_grade_state()["error"], "SatNOGS HTTP 504")
        self.assertNotIn("n", dash.to_grade_state())
        dash.TO_GRADE.update(res={"n": 17, "more": False, "link": "x"}, err="timeout")
        self.assertEqual((dash.to_grade_state()["n"], dash.to_grade_state()["error"]), (17, "timeout"))
        dash.TO_GRADE.update(res=None, err=None)
        self.assertIsNone(dash.to_grade_state())


class Names(unittest.TestCase):
    def setUp(self):
        dash.catalog.update(at=time.time(), names={"100470": ["JAMX01", ["BJ1BJA"]]})

    def test_real_name_over_orbit_data_name(self):
        self.assertEqual(dash.sat_name({"norad_cat_id": 100470, "tle0": "0 OBJECT F"}), "JAMX01")
        self.assertEqual(dash.sat_aka(100470, "0 OBJECT F"), ["BJ1BJA", "OBJECT F"])

    def test_unknown_falls_back_to_orbit_data(self):
        self.assertEqual(dash.sat_name({"norad_cat_id": 12345, "tle0": "0 SOMESAT"}), "SOMESAT")

    def test_catalog_refresh(self):
        real = dash.fetch_json
        dash.fetch_json = lambda url, **k: [{"norad_cat_id": i, "name": "SAT%d" % i, "names": "A%d, B%d" % (i, i)} for i in range(1, 150)]
        try:
            dash.refresh_catalog()
        finally:
            dash.fetch_json = real
        self.assertEqual(dash.catalog["names"]["7"], ["SAT7", ["A7", "B7"]])
        self.assertTrue(os.path.exists(dash.CATALOG_FILE))


class Scheduler(unittest.TestCase):
    def setUp(self):
        dash.catalog.update(at=time.time(), names={"100470": ["JAMX01", ["BJ1BJA"]], "40908": ["LilacSat-2", []]})
        self.tles = [{"norad_cat_id": 100470, "tle0": "0 OBJECT F", "tle1": JAMX_TLE[0], "tle2": JAMX_TLE[1]},
                     {"norad_cat_id": 40908, "tle0": "0 LILACSAT-2", "tle1": JAMX_TLE[0], "tle2": JAMX_TLE[1]}]
        self.txs = [{"uuid": "JAMbeacon0000000000000", "norad_cat_id": 100470, "alive": True, "status": "active", "type": "Transmitter",
                     "downlink_low": 435075000, "mode": "BPSK"},
                    {"uuid": "LILAPRS000000000000000", "norad_cat_id": 40908, "alive": True, "status": "active", "type": "Transmitter",
                     "downlink_low": 144390000, "mode": "AFSK"}]
        self.real = (dash.db_cached, dash.station_meta, dash.station_id, dash.existing_obs, dash.tx_stats, dash.own_record)
        dash.db_cached = lambda name, path, max_age=0: self.tles if name == "tle" else self.txs
        self.stats = {"JAMbeacon0000000000000": [2, 300, 50, 352]}          # almost never heard across SatNOGS
        dash.tx_stats = lambda: self.stats
        dash.own_record = lambda: {}
        dash.station_meta = lambda sid: {"id": 2009, "lat": 54.89, "lon": -112.299, "alt": 550, "min_horizon": 0,
                                         "min_culmination": 0, "antennas": [(430e6, 440e6)]}
        dash.station_id = lambda: 2009
        dash.existing_obs = lambda sid: []

    def tearDown(self):
        dash.db_cached, dash.station_meta, dash.station_id, dash.existing_obs, dash.tx_stats, dash.own_record = self.real

    def test_search_by_any_name(self):
        for q in ("jamx", "BJ1BJA", "100470", "object f"):
            hits = dash.sat_search(q)
            self.assertTrue(hits and hits[0]["norad"] == 100470 and hits[0]["ok"], q)

    def test_search_explains_out_of_range(self):
        hit = dash.sat_search("lilac")[0]
        self.assertFalse(hit["ok"])
        self.assertIn("144.39", hit["why"])

    @unittest.skipUnless(dash.HAVE_SGP4, "sgp4 not installed")
    def test_six_digit_norad_passes(self):
        sat = dash.Satrec.twoline2rv(*JAMX_TLE)
        self.assertEqual((sat.error, sat.satnum), (0, 100470))
        t0 = 1798185600                                    # 2026-12-25 00:00 UTC, near the orbit data's date
        passes = dash.find_sat_passes(JAMX_TLE, dash._observer(54.89, -112.299, 550), t0, t0 + 86400, 0)
        self.assertGreaterEqual(len(passes), 4)            # a polar orbit passes Alberta several times a day

    def test_rarely_heard(self):
        self.assertTrue(dash.rarely_heard([2, 300, 50, 352], None))
        self.assertFalse(dash.rarely_heard([200, 300, 50, 550], None))
        self.assertFalse(dash.rarely_heard([0, 5, 2, 7], None))            # too few graded to judge: "new"
        self.assertFalse(dash.rarely_heard([2, 300, 50, 352], [3, 4]))     # this station hears it: that wins
        self.assertTrue(dash.rarely_heard([200, 100, 0, 300], [0, 6]))     # and the other way round

    def test_marks_and_hiding(self):
        _, sats = dash.candidates()
        t = sats[100470]["tx"][0]
        self.assertTrue(t["rare"] and not t["new"] and t["net"][3] == 352)
        real = dash.find_sat_passes
        dash.find_sat_passes = lambda tle, obs, a, b, h: [(time.time() + 3600, time.time() + 4200, 50)]
        try:
            self.assertEqual(len(dash.compute_passes(6, 0)), 1)
            self.assertEqual(dash.compute_passes(6, 0, skip_rare=True), [])
        finally:
            dash.find_sat_passes = real

    def test_refusals_remembered(self):
        dash.remember_refusals(2009, [("JAMbeacon0000000000000", "No permission to schedule observations on station: 2009"),
                                      ("LILAPRS000000000000000", "overlaps another observation")])
        self.assertEqual(dash.refused_set(2009), {"JAMbeacon0000000000000"})   # only the lasting kind
        self.assertEqual(dash.refused_set(1920), set())
        self.stats = {}
        _, sats = dash.candidates()
        self.assertTrue(sats[100470]["tx"][0].get("refused"))

    def test_gr_transmitter_choice(self):
        txs = [{"uuid": "CW", "gr": False, "fv": False}, {"uuid": "GFSK", "gr": True, "fv": False}]
        self.assertEqual(dash.choose_tx(txs, {"tx": "CW"}, True), "GFSK")
        self.assertEqual(dash.choose_tx(txs, {"tx": "CW", "gr": False}, True), "CW")
        self.assertEqual(dash.choose_tx(txs, {"tx": "CW"}, False), "CW")


class History(unittest.TestCase):
    def test_collect_and_rank(self):
        now = time.time()
        rows = [{"id": 1000 - i, "start": iso(now - 3600 * i), "end": iso(now - 3600 * i + 400),
                 "observer": ("ve6kdx", "pelt", "shiroko")[i % 3], "status": ("good", "bad", "unknown")[i % 3],
                 "demoddata": [{"payload_demod": dash.PIC_HOST + "/x/data_%d_img.png" % (1000 - i)}] if i == 5 else []}
                for i in range(1, 120)]
        rows.insert(0, {"id": 2000, "start": iso(now + 3600), "end": iso(now + 4000), "observer": "x", "status": "future"})

        def fake(url, **k):
            c = int(url.split("cursor=")[1]) if "cursor=" in url else 0
            nxt = "%s/observations/?cursor=%d" % (dash.API, c + 25) if c + 25 < len(rows) else None
            return rows[c:c + 25], nxt
        real = (dash.fetch_json, dash.station_id)
        dash.fetch_json, dash.station_id = fake, (lambda: 2009)
        dash.usage.update(v=dash.USAGE_V, sid=None, obs={}, pics={}, next=None, done=False)
        try:
            for _ in range(5):
                dash.usage_round()
        finally:
            dash.fetch_json, dash.station_id = real
        self.assertTrue(dash.usage["done"])
        self.assertEqual(len(dash.usage["obs"]), 119)                  # the future pass isn't counted
        week = dash.usage_report()["periods"]["week"]["rows"]
        self.assertEqual({r["user"] for r in week}, {"ve6kdx", "pelt", "shiroko"})
        self.assertIn("995", dash.usage["pics"])

    def test_pictures_merge_and_filter(self):
        os.makedirs(dash.PICTURES, exist_ok=True)
        with open(os.path.join(dash.PICTURES, "data_42_a.png"), "wb") as f:
            f.write(PNG)
        dash.usage["pics"] = {"42": {"t": 1, "sat": "ISS", "who": "pelt", "img": [dash.PIC_HOST + "/p/data_42_a.png", dash.PIC_HOST + "/p/data_42_b.png"]}}
        urls = [p["url"] for p in dash.pictures_report()["pictures"]]
        self.assertEqual(urls, ["/picture/data_42_a.png", dash.PIC_HOST + "/p/data_42_b.png"])
        dash.usage_take([{"id": 43, "start": iso(time.time() - 900), "end": iso(time.time() - 500), "observer": "a", "status": "good",
                          "demoddata": [{"payload_demod": "https://evil.example/x.png"}, {"payload_demod": dash.PIC_HOST + "/p/frames"}]}], time.time())
        self.assertNotIn("43", dash.usage["pics"])


try:
    import numpy, scipy, soundfile, PIL      # what the SatNOGS client container has
    HAVE_DSP = True
except ImportError:
    HAVE_DSP = False


def sstv_audio(path, kind="r36", noise=0.25, rate=48000, gap=5.0):
    """A test recording: noise, an SSTV picture (Robot 36 or Martin 2), noise. Made here so the
    tests don't need an SSTV encoder."""
    import numpy as np, soundfile
    seg = [(1900, 300), (1200, 10), (1900, 300), (1200, 30)]            # leader, break, leader, start bit
    vis = 8 if kind == "r36" else 40
    bits = [(vis >> k) & 1 for k in range(7)]
    seg += [(1100 if b else 1300, 30) for b in bits + [sum(bits) % 2]] + [(1200, 30)]
    lum = lambda v: 1500 + v * 800 / 255
    def scan(vals, ms):
        return [(lum(v), ms / len(vals)) for v in vals]
    x = np.arange(320)
    for y in range(240 if kind == "r36" else 256):
        bar = ((x // 40 + y // 40) % 2) * 200 + 30                       # a checkerboard
        if kind == "r36":
            seg += [(1200, 9), (1500, 3)] + scan(bar, 88) + [(1500 if y % 2 == 0 else 2300, 4.5), (1900, 1.5)] + scan(np.full(320, 128), 44)
        else:
            seg += [(1200, 4.862), (1500, 0.572)]
            for c in range(3):
                seg += scan(bar, 73.216) + [(1500, 0.572)]
    t_end = np.cumsum([ms for _, ms in seg]) / 1000
    n = int(t_end[-1] * rate)
    idx = np.searchsorted(t_end, (np.arange(n) + 0.5) / rate)
    freqs = np.array([hz for hz, _ in seg])[np.minimum(idx, len(seg) - 1)]
    sig = 0.5 * np.sin(2 * np.pi * np.cumsum(freqs) / rate)
    rng = np.random.default_rng(3)
    pad = rng.normal(0, noise, int(gap * rate))
    a = np.concatenate([pad, sig + rng.normal(0, noise, n), pad]).astype("float32")
    soundfile.write(path, a / np.abs(a).max() * 0.9, rate)


@unittest.skipUnless(HAVE_DSP, "numpy/scipy/soundfile/Pillow not installed")
class Sstv(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.k = load("kit_sstv", "grader/kit_sstv.py")

    def test_robot36_found_and_straight(self):
        f = os.path.join(TMP, "r36.wav")
        sstv_audio(f, "r36")
        pics, notes = self.k.decode_file(f)
        self.assertEqual(len(pics), 1, notes)
        img, info = pics[0]
        self.assertEqual((info["mode"], img.shape[:2]), ("Robot 36", (240, 320)))
        self.assertGreater(info["corr"], 0.5)
        g = img.mean(-1)
        self.assertGreater(g[100, 60] - g[100, 20], 80)                     # checkerboard squares where they belong

    def test_weak_pass(self):
        """Noisy audio like a weak pass (VA6RPI's QMR-KWT 2 pass 15765996): the header is found by its tones'
        energy and the picture still comes out, where the frequency track alone found nothing."""
        f = os.path.join(TMP, "r36weak.wav")
        sstv_audio(f, "r36", noise=1.2)
        pics, notes = self.k.decode_file(f)
        self.assertEqual([p[1]["mode"] for p in pics], ["Robot 36"], notes)
        g = pics[0][0].mean(-1)
        self.assertGreater(g[100, 60] - g[100, 20], 40)                     # the checkerboard, through the noise

    def test_martin2(self):
        f = os.path.join(TMP, "m2.wav")
        sstv_audio(f, "m2")
        pics, notes = self.k.decode_file(f)
        self.assertEqual([p[1]["mode"] for p in pics], ["Martin 2"], notes)

    def test_noise_gives_nothing(self):
        import numpy as np, soundfile
        f = os.path.join(TMP, "noise.wav")
        soundfile.write(f, np.random.default_rng(5).normal(0, 0.3, 48000 * 120).astype("float32"), 48000)
        self.assertEqual(self.k.decode_file(f)[0], [])


def ax25_frame(dst, src, path, info):
    """Build an AX.25 UI frame (as SatNOGS's decoders hand it over: no flags, no checksum)."""
    def addr(c, last, h=False):
        call, _, ssid = c.rstrip("*").partition("-")
        b = bytes((ord(ch) << 1) for ch in call.ljust(6))
        return b + bytes([0x60 | (int(ssid or 0) << 1) | (0x80 if h or c.endswith("*") else 0) | (1 if last else 0)])
    calls = [dst, src] + path
    return b"".join(addr(c, i == len(calls) - 1) for i, c in enumerate(calls)) + b"\x03\xf0" + info.encode("latin-1")


class Digipeater(unittest.TestCase):
    """AX.25 and APRS decoding for the Digipeater traffic card (cross-checked against aprslib)."""

    def test_position_via_iss(self):
        f = ax25_frame("APRS", "VE6KDX-7", ["ARISS*"], "!5353.40N/11317.94W>Hello from Plamondon")
        p = dash.decode_frame(f, 15, 1700000000, 25544, "ISS")
        self.assertEqual((p["src"], p["path"], p["kind"]), ("VE6KDX-7", ["ARISS*"], "pos"))
        self.assertAlmostEqual(p["lat"], 53.89, 3)
        self.assertAlmostEqual(p["lon"], -113.299, 3)
        self.assertEqual(p["grid"], "DO33iv")
        self.assertFalse(p["own"])

    def test_mic_e_and_message(self):
        a = dash.aprs("T2TQ5U", "`c.l+@&'/'\"G:}".encode())
        self.assertAlmostEqual(a["lat"], 42.6925, 3)
        self.assertAlmostEqual(a["lon"], -71.3133, 3)
        m = dash.aprs("APRS", b":VE6KDX-1 :Hello from space{001")
        self.assertEqual((m["kind"], m["to"], m["text"]), ("msg", "VE6KDX-1", "Hello from space"))

    def test_compressed_and_json_frame(self):
        self.assertAlmostEqual(dash.aprs("APRS", b"!/5L!!<*e7>7P[")["lon"], -72.75, 3)
        import base64
        raw = json.dumps({"pdu": base64.b64encode(ax25_frame("CQ", "DP0PQA", [], ">beacon")).decode()}).encode()
        dash.catalog["names"]["101098"] = ["ERMINAZ-2U", ["DP0PQA"]]
        p = dash.decode_frame(raw, 16, 1700000000, 101098, "ERMINAZ-2U")
        self.assertTrue(p["own"])                                          # the satellite's own beacon

    def test_not_ax25(self):
        self.assertIsNone(dash.ax25(b"\x00\x01telemetry that isn't AX.25"))

    def test_only_digipeater_satellites_and_no_duplicates(self):
        dash.digi["packets"], dash.digi["seen"] = [], []
        f = ax25_frame("APRS", "N0CALL", ["ARISS*"], ">hi")
        frames = [("a", f, 1, 100, (25544, "ISS")), ("b", f, 1, 101, (25544, "ISS")),     # same packet twice
                  ("c", f, 2, 102, (43017, "Some telemetry satellite"))]
        new = dash.digi_add(frames)
        self.assertEqual([p["obs"] for p in new], [1])
        self.assertEqual(dash.digi_add(frames), [])                       # files already read


class TransmitterTypes(unittest.TestCase):
    """Find passes > Type: what each transmitter is for, from SatNOGS DB mode and description."""

    def test_kinds(self):
        k = lambda d, m: dash.tx_kind({"description": d, "mode": m})
        self.assertEqual(k("Mode U - SSTV", "SSTV"), "sstv")
        self.assertEqual(k("Mode U - Robot 36 SSTV", "FM"), "sstv")
        self.assertEqual(k("Mode V APRS", "AFSK"), "digi")
        self.assertEqual(k("Mode U/U - FSK9k6 - Digipeater", "FSK"), "digi")
        self.assertEqual(k("Mode V/U FM - Voice Repeater CTCSS 67.0 Hz", "FM"), "voice")
        self.assertEqual(k("Mode U - CW", "CW"), "cw")
        self.assertEqual(k("Mode U - GMSK4k8 - AX.25", "GMSK"), "data")


class ScheduleRefusals(unittest.TestCase):
    """SatNOGS checks the frequency-violator limit on the whole request: one violator over its
    limit (SCION-X) refuses every pass sent with it."""

    def run_case(self, batch_answer, flag_violator):
        orig = (dash.http_json, dash.tokens, dash.station_id, dash.time.sleep, dash.sched.get("found"))
        msg = {"non_field_errors": ["Observations for violator satellite with sat_id PRGL-6119 exceed limit"]}
        sent = []
        def http_json(url, token=None, body=None, timeout=60, method=None):
            sent.append(len(body))
            if any(b["transmitter_uuid"] == "scionxxxxx" for b in body):
                return 400, batch_answer(msg, len(body))
            return 201, [{"id": 7}] * len(body)
        dash.http_json, dash.tokens, dash.station_id, dash.time.sleep = http_json, lambda: ("tok", ""), lambda: "2009", lambda s: None
        dash.sched["found"] = [{"norad": 98266, "start": "x", "name": "SCION-X", "tx": [{"uuid": "scionxxxxx", "fv": flag_violator}]}]
        try:
            items = [{"norad": n, "tx": tx, "start": iso(time.time() + 3600 * i), "end": iso(time.time() + 3600 * i + 300)}
                     for i, (n, tx) in enumerate([(60237, "grbbetaxxx"), (98266, "scionxxxxx"), (69916, "koyoxxxxxx")], 1)]
            n, text = dash.schedule_obs(items)
            self.assertEqual(n, 2, text)
            self.assertIn("violator", text)
            return sent
        finally:
            dash.http_json, dash.tokens, dash.station_id, dash.time.sleep, dash.sched["found"] = orig

    def test_violator_sent_on_its_own(self):
        self.assertEqual(self.run_case(lambda m, n: m, True), [2, 1])      # the others together, SCION-X alone

    def test_unknown_violator_one_complaint_for_the_batch(self):
        self.run_case(lambda m, n: m, False)

    def test_unknown_violator_complaint_on_every_pass(self):
        self.run_case(lambda m, n: [m] * n, False)


class RotatorSettings(unittest.TestCase):
    """The SatNOGS client looks the rotator model up by name: a number crashes tracking."""

    def test_number_becomes_name(self):
        clean, err = dash.validate({"satnogs_rot_model": "601"})
        self.assertEqual((clean.get("satnogs_rot_model"), err), ("ROT_MODEL_GS232A", {}))

    def test_unknown_number_refused(self):
        clean, err = dash.validate({"satnogs_rot_model": "1234"})
        self.assertIn("satnogs_rot_model", err)

    def test_test_script_uses_names_only(self):
        compile(dash.ROT_PY, "rot", "exec")
        self.assertIn("hasattr(Hamlib, m)", dash.ROT_PY)
        self.assertNotIn("isdigit", dash.ROT_PY)

    def test_old_boxes_gone(self):
        keys = [f[0] for f in dash.FIELDS]
        self.assertNotIn("hamlib_utils_rot_enabled", keys)
        self.assertNotIn("hamlib_utils_rot_opts", keys)


class UpdateCount(unittest.TestCase):
    def test_opt_out_skips_the_counted_file(self):
        seen = []
        class R:
            def __init__(self, body): self.body = body
            def read(self, n): return self.body
            def __enter__(self): return self
            def __exit__(self, *a): pass
        def urlopen(req, timeout=None):
            seen.append(req.full_url)
            return R(b"2026.38.0")
        orig = (dash.urllib.request.urlopen, dash.check_satnogs)
        dash.urllib.request.urlopen, dash.check_satnogs = urlopen, lambda: True
        try:
            for count in (True, False):
                os.makedirs(dash.STATE, exist_ok=True)
                with open(dash.count_file(), "w") as f:
                    json.dump({"count": count}, f)
                seen.clear(); dash.latest["checked"] = 0
                dash.check_latest()
                self.assertEqual(seen[0].startswith(dash.KIT_RELEASE_FILE), count, seen)
                self.assertEqual(dash.latest["version"], "2026.38.0")
        finally:
            dash.urllib.request.urlopen, dash.check_satnogs = orig


class RotatorBaud(unittest.TestCase):
    def test_baud_setting(self):
        self.assertEqual(dash.validate({"satnogs_rot_baud": "9600"}), ({"satnogs_rot_baud": "9600"}, {}))
        self.assertIn("satnogs_rot_baud", dash.validate({"satnogs_rot_baud": "9601"})[1])
        self.assertEqual(dash.validate({"satnogs_rot_baud": ""})[0], {"satnogs_rot_baud": None})   # not set: client default

    def test_test_uses_the_clients_speed_rule(self):
        self.assertIn('int(os.environ.get("SATNOGS_ROT_BAUD", 19200))', dash.ROT_PY)
        self.assertIn("r.state.rotport.parm.serial.rate = baud", dash.ROT_PY)
        compile(dash.ROT_LIST_PY, "list", "exec")


class ClientSafetyNet(unittest.TestCase):
    """The grader starts the SatNOGS client again only when Docker failed to start it."""

    def run_case(self, inspect_out, devices_exist):
        w = load("watcher2", "grader/grade_watcher.py")
        calls = []
        class R:
            def __init__(self, out, rc=0): self.stdout, self.returncode, self.stderr = out, rc, ""
        def fake_run(cmd, **kw):
            calls.append(cmd[1])
            return R(inspect_out) if cmd[1] == "inspect" else R("satnogs_satnogs-client")
        from types import SimpleNamespace as NS       # only this copy of the grader sees the fakes
        w.subprocess = NS(run=fake_run)
        w.os = NS(path=NS(exists=lambda p: devices_exist))
        w.note = lambda **kw: calls.append(("note", kw))
        st = {"since": time.time() - 200}
        w.client_check(st)
        return calls

    def test_starts_after_failed_start_once_device_is_there(self):
        calls = self.run_case("created||/dev/ttyUSB0 ", True)
        self.assertIn("start", calls)
        self.assertTrue(any(isinstance(c, tuple) and c[0] == "note" for c in calls))

    def test_waits_while_device_missing(self):
        self.assertNotIn("start", self.run_case("exited|error gathering device information: /dev/ttyUSB0|/dev/ttyUSB0 ", False))

    def test_leaves_a_deliberately_stopped_client_alone(self):
        self.assertNotIn("start", self.run_case("exited||/dev/ttyUSB0 ", True))
        self.assertNotIn("start", self.run_case("running||/dev/ttyUSB0 ", True))


class SharedRotator(unittest.TestCase):
    """One rotator, two stations: the first to send a move command holds it until it disconnects."""

    def setUp(self):
        import socket, socketserver
        self.moves = []
        test = self
        class Fake(socketserver.StreamRequestHandler):           # stands in for rotctld
            def handle(self):
                for line in self.rfile:
                    t = line.decode().strip()
                    if t.startswith("P"):
                        test.moves.append(t)
                        self.wfile.write(b"RPRT 0\n")
                    elif t == "p":
                        self.wfile.write(b"10.000000\n20.000000\n")
        class S(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True
        self.fake = S(("127.0.0.1", 0), Fake)
        threading_start(self.fake)
        handler = type("H", (dash.ShareHandler,), {"back_port": self.fake.server_address[1]})
        self.broker = dash.ShareServer(("127.0.0.1", 0), handler)
        threading_start(self.broker)
        dash.share.update(holder=None, since=0, log=[])

    def tearDown(self):
        for srv in (self.broker, self.fake):
            srv.shutdown(); srv.server_close()

    def station(self, ip):
        import socket
        s = socket.socket()
        s.bind((ip, 0))
        s.connect(self.broker.server_address)
        s.settimeout(3)
        return s

    def ask(self, s, cmd, lines=1):
        s.sendall(cmd.encode() + b"\n")
        buf = b""
        while buf.count(b"\n") < lines:
            buf += s.recv(100)
        return buf.decode()

    def test_first_come_first_served(self):
        a, b = self.station("127.0.0.1"), self.station("127.0.0.2")
        self.assertEqual(self.ask(a, "P 180 45"), "RPRT 0\n")        # station A takes the rotator
        self.assertEqual(self.ask(b, "P 90 10"), "RPRT 0\n")         # B is told OK but not passed on
        self.assertEqual(self.ask(b, "p", 2), "10.000000\n20.000000\n")   # B can still read the position
        time.sleep(0.2)
        self.assertEqual(self.moves, ["P 180 45"])
        self.assertEqual(dash.share["holder"], "127.0.0.1")
        a.close(); time.sleep(0.3)                                    # A's pass ends: rotator free
        self.assertIsNone(dash.share["holder"])
        self.ask(b, "P 90 10"); time.sleep(0.2)
        self.assertEqual(self.moves, ["P 180 45", "P 90 10"])
        self.assertEqual(dash.share["holder"], "127.0.0.2")
        b.close()

    def test_flipped_pass(self):
        """A pass across the end stop: moves go to the rotator turned round, positions come back as the client expects."""
        saved = dash.flip_plan
        try:
            dash.flip_plan = lambda who: (True, {"sat": "TEST"})
            a = self.station("127.0.0.1")
            self.assertEqual(self.ask(a, "P 350 20"), "RPRT 0\n")
            got = self.ask(a, "p", 2).split()
            self.assertEqual([round(float(x)) for x in got], [190, 160])      # the fake answers 10/20 (flipped: 190/160)
            self.ask(a, "P 5 25")
            time.sleep(0.2)
            self.assertEqual(self.moves, ["P 170.00 160.00", "P 185.00 155.00"])
            self.assertTrue(any("over the top" in m for _, m in dash.share["log"]))
            a.close()
        finally:
            dash.flip_plan = saved

    def test_move_commands(self):
        self.assertTrue(dash.is_move("P 10 20") and dash.is_move("\\set_pos 1 2") and dash.is_move("+P 1 2"))
        self.assertFalse(dash.is_move("p") or dash.is_move("\\dump_state") or dash.is_move(""))

    def test_settings(self):
        c, fill = dash.save_share({"mode": "host", "model": "ROT_MODEL_GS232B", "device": "/dev/ttyUSB0", "baud": "9600", "linked": "1920"})
        self.assertEqual((c["mode"], c["linked"], fill["satnogs_rot_model"]), ("host", 1920, "ROT_MODEL_NETROTCTL"))
        self.assertTrue(fill["satnogs_rot_port"].endswith(":4533"))
        with self.assertRaises(ValueError):
            dash.save_share({"mode": "host", "model": "ROT_MODEL_NETROTCTL", "device": "/dev/ttyUSB0"})
        dash.save_share({"mode": "off"})


class ParkAndApply(unittest.TestCase):
    """Park after each pass, shared-rotator settings applied after a pass, header pill."""

    def setUp(self):
        self.saved = {k: getattr(dash, k) for k in ("pass_now", "rotor_cmd", "rotor_info", "share_conf", "share_status",
                                                     "read_config", "write_config", "start_apply", "apply_state", "slog")}
        self.calls, self.logs = [], []
        dash.rotor_info = lambda: {"enabled": True}
        dash.rotor_cmd = lambda *a, **k: self.calls.append((a, k)) or {"az": 1, "el": 2}
        dash.share_conf = lambda: {"mode": "off"}
        dash.slog = self.logs.append
        dash.apply_state = lambda: {"running": False}
        dash.save_park(after=True, az=10.0, el=45.0)
        dash.park_state.update(was=False, ended=None)

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(dash, k, v)
        os.remove(dash.ROT_PARK)
        dash.share.pop("pending", None)

    def test_parks_30s_after_the_pass(self):
        dash.pass_now = lambda sid, ahead=300: (True, "pass in progress")
        dash.park_tick()
        dash.pass_now = lambda sid, ahead=300: (False, "")
        dash.park_tick()
        self.assertEqual(self.calls, [])                    # not straight away
        dash.park_state["ended"] -= 31
        dash.park_tick()
        self.assertEqual(self.calls, [(("goto", 10.0, 45.0), {"what": "Park after pass"})])
        dash.park_tick()
        self.assertEqual(len(self.calls), 1)                # once per pass

    def test_off_or_other_station_holds_it(self):
        dash.save_park(after=False)
        dash.park_state.update(was=True)
        dash.pass_now = lambda sid, ahead=300: (False, "")
        dash.park_tick()
        self.assertFalse(dash.park_state["was"])
        dash.save_park(after=True)
        dash.share_conf = lambda: {"mode": "client", "linked": 2009}
        dash.share_status = lambda: {"holder": "192.0.2.77"}
        dash.park_state.update(was=False, ended=time.time() - 40)
        dash.park_tick()
        self.assertEqual(self.calls, [])
        self.assertIn("station 2009", self.logs[-1])

    def test_apply_waits_for_the_pass(self):
        dash.read_config = lambda: ({"satnogs_rot_enabled": "false", "satnogs_rot_model": "", "satnogs_rot_port": ""}, None)
        target = {"satnogs_rot_enabled": True, "satnogs_rot_model": "ROT_MODEL_NETROTCTL",
                  "satnogs_rot_port": "192.168.0.49:4533", "satnogs_rot_baud": ""}
        ch = dash.share_changes(target)
        self.assertEqual(set(ch), {"satnogs_rot_enabled", "satnogs_rot_model", "satnogs_rot_port"})
        written = []
        dash.write_config = written.append
        dash.start_apply = lambda what: written.append(what)
        dash.pass_now = lambda sid, ahead=300: (True, "SECOR 7 pass in progress")
        self.assertIn("after the SECOR 7 pass", dash.share_apply(ch))
        self.assertEqual(written, [])
        dash.pass_now = lambda sid, ahead=300: (False, "")
        dash.share_pending()
        self.assertEqual(written[0]["satnogs_rot_model"], "ROT_MODEL_NETROTCTL")
        self.assertNotIn("pending", dash.share)

    def test_pill(self):
        dash.share_conf = lambda: {"mode": "client", "linked": 3345}
        for holder, state in ((None, "free"), (dash.lan_ip() or "127.0.0.1", "here"), ("192.0.2.5", "other")):
            dash.share_pill_cache["at"] = 0
            dash.share_status = lambda h=holder: {"holder": h, "err": None}
            self.assertEqual(dash.share_pill()["state"], state)
        # the host's own client connects from Docker (172.x): "here" on the host, "other" on the client station
        dash.share_pill_cache["at"] = 0
        dash.share_status = lambda: {"holder": "172.18.0.2", "err": None}
        self.assertEqual(dash.share_pill()["state"], "other")
        dash.share_conf = lambda: {"mode": "host", "linked": 1920}
        dash.share_pill_cache["at"] = 0
        self.assertEqual(dash.share_pill()["state"], "here")
        self.assertEqual(dash.host_words("this station took the rotator", {"linked": 3345}), "station 3345 took the rotator")
        dash.share_conf = lambda: {"mode": "off"}
        self.assertIsNone(dash.share_pill())


def threading_start(srv):
    import threading
    threading.Thread(target=srv.serve_forever, daemon=True).start()


class Updater(unittest.TestCase):
    """Updating the kit from the dashboard: the installer runs as its own systemd unit, from the release tag."""

    def setUp(self):
        self.saved = {k: getattr(dash, k) for k in ("pass_now", "fetch_installer", "grader_installed", "apply_state", "slog")}
        self.saved_run, self.saved_which = dash.subprocess.run, dash.shutil.which
        self.runs = []
        dash.pass_now = lambda sid, ahead=300: (False, "")
        dash.fetch_installer = lambda v: ("#!/bin/sh\n# SatNOGS Station Kit installer\n", dash.KIT_TAG_BASE % ("v" + v))
        dash.grader_installed = lambda: False
        dash.apply_state = lambda: {"running": False}
        dash.slog = lambda m: None
        dash.subprocess.run = lambda cmd, **k: self.runs.append(cmd) or types.SimpleNamespace(returncode=0, stdout="", stderr="")
        dash.shutil.which = lambda n: "/usr/bin/" + n
        self.latest = dict(dash.latest)
        os.makedirs(dash.STATE, exist_ok=True)
        for f in (dash.UPD_STATE, dash.UPD_LOG, dash.UPD_AUTO):
            if os.path.exists(f):
                os.remove(f)

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(dash, k, v)
        dash.subprocess.run, dash.shutil.which = self.saved_run, self.saved_which
        dash.latest.clear(); dash.latest.update(self.latest)

    def test_start_runs_installer_from_tag(self):
        dash.latest["version"] = "2099.99.0"
        ok, msg = dash.start_update()
        self.assertTrue(ok, msg)
        cmd = self.runs[0]
        self.assertEqual(cmd[0], "systemd-run")
        self.assertIn("--setenv=KIT_BASE=https://raw.githubusercontent.com/Karl-VE6KDX/SatNOGS-Station-Kit/v2099.99.0", cmd)
        self.assertIn("--dashboard", cmd[-1])                      # no grader here: don't add one
        self.assertEqual(dash.update_status()["state"], "running")

    def test_refused(self):
        dash.latest["version"] = dash.KIT_VERSION
        self.assertFalse(dash.start_update()[0])                   # already up to date
        dash.latest["version"] = "2099.99.0"
        dash.pass_now = lambda sid, ahead=300: (True, "ISS pass in progress")
        ok, msg = dash.start_update()
        self.assertFalse(ok)
        self.assertIn("ISS pass", msg)
        self.assertEqual(self.runs, [])

    def test_grader_only_when_dashboard_is_newer(self):
        """A test build of the dashboard with an older grader: the banner offers an update, so the button must
        update the grader (2026.48 fix: it said "already the latest" and did nothing)."""
        saved = dash.kit_behind
        try:
            dash.kit_behind = lambda grader=False: ["grader"]
            dash.latest["version"] = "2026.1.0"                  # older than this dashboard
            ok, msg = dash.start_update()
            self.assertTrue(ok, msg)
            self.assertIn("--grader", self.runs[0][-1])
            with open(dash.UPD_LOG, "a") as f:
                f.write("EXIT=0\n")
            self.assertEqual(dash.update_status()["state"], "done")   # no dashboard restart to wait for
        finally:
            dash.kit_behind = saved

    def test_status_after_install(self):
        dash.upd_write({"state": "running", "from": "2026.1.0", "to": dash.KIT_VERSION, "started": time.time()})
        with open(dash.UPD_LOG, "w") as f:
            f.write("Updating\nDone.\nEXIT=0\n")
        self.assertEqual(dash.update_status()["state"], "done")    # the new dashboard sees its own version
        dash.upd_write({"state": "running", "from": "2026.1.0", "to": "2099.99.0", "started": time.time()})
        self.assertEqual(dash.update_status()["state"], "restarting")   # the old one, still answering
        with open(dash.UPD_LOG, "w") as f:
            f.write("\x1b[31mERROR:\x1b[0m couldn't download\nEXIT=1\n")
        d = dash.update_status()
        self.assertEqual((d["state"], d["log"]), ("failed", ["ERROR: couldn't download"]))   # colour codes gone
        self.assertFalse(d["newer"] and dash.latest["version"] == dash.KIT_VERSION)

    def test_automatic(self):
        dash.latest["version"] = "2099.99.0"
        dash.auto_update_tick()
        self.assertEqual(self.runs, [])                            # off by default
        with open(dash.UPD_AUTO, "w") as f:
            json.dump({"on": True}, f)
        dash.auto_update_tick()
        self.assertEqual(len(self.runs), 1)
        with open(dash.UPD_LOG, "a") as f:
            f.write("EXIT=1\n")
        dash.update_status()
        dash.auto_update_tick()
        self.assertEqual(len(self.runs), 1)                        # a failed version waits 6 hours


class Watchdogs(unittest.TestCase):
    """The network watchdog script (with stand-in commands) and the Settings switches."""

    def nw(self, t, up=False, rec=False):
        d = self.d
        for name, body in (("ping", "[ -f %s/up ]" % d), ("pgrep", "[ -f %s/rec ]" % d),
                           ("ip", "echo default via 192.168.0.1 dev wlan0")):
            with open(os.path.join(d, "bin", name), "w") as f:
                f.write("#!/bin/sh\n%s\n" % body)
        for name in ("logger", "lsmod", "modprobe", "systemctl"):
            with open(os.path.join(d, "bin", name), "w") as f:
                f.write("#!/bin/sh\necho %s \"$*\" >> %s/calls\n" % (name, d))
        for n in os.listdir(os.path.join(d, "bin")):
            os.chmod(os.path.join(d, "bin", n), 0o755)
        for flag, on in (("up", up), ("rec", rec)):
            if on:
                open(os.path.join(d, flag), "w").close()
            elif os.path.exists(os.path.join(d, flag)):
                os.remove(os.path.join(d, flag))
        env = dict(os.environ, KIT_STATE=d + "/st", KIT_RUN=d + "/run", KIT_NOW=str(1800000000 + t),
                   PATH=d + "/bin:" + os.environ["PATH"])
        subprocess.run(["sh", "-c", dash.NETWATCH_SH], env=env, check=True)
        try:
            calls = open(d + "/calls").read()
        except OSError:
            calls = ""
        return calls.count("restart NetworkManager"), calls.count("systemctl reboot")

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="nw-")
        os.makedirs(self.d + "/bin"); os.makedirs(self.d + "/st")
        open(self.d + "/st/netwatch.on", "w").close()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_network_lost(self):
        self.assertEqual(self.nw(0), (0, 0))                    # first miss: just noted
        self.assertEqual(self.nw(300), (1, 0))                  # 5 min: restart the network
        self.assertEqual(self.nw(700, rec=True), (1, 0))        # 10 min, but recording: wait
        self.assertEqual(self.nw(800), (1, 1))                  # then reboot
        shutil.rmtree(self.d + "/run")                          # (a reboot empties /run)
        self.nw(1000); self.nw(1300)
        self.assertEqual(self.nw(1700), (2, 1))                 # within the hour: no second reboot
        self.nw(2400, up=True)
        log = open(self.d + "/st/netwatch.log").read()
        self.assertIn("rebooting", log)
        self.assertIn("network back", log)

    def test_off(self):
        os.remove(self.d + "/st/netwatch.on")
        self.nw(0); self.nw(900)
        self.assertFalse(os.path.exists(self.d + "/calls"))

    def test_switches(self):
        saved = (dash.FREEZE_CONF, dash.NET_ON, dash.netwatch_install, dash.subprocess.run, dash.slog)
        try:
            dash.FREEZE_CONF = self.d + "/conf.d/kit-watchdog.conf"
            dash.NET_ON = self.d + "/st/netwatch2.on"
            dash.netwatch_install = lambda: None
            dash.subprocess.run = lambda *a, **k: types.SimpleNamespace(returncode=0, stdout="", stderr="")
            dash.slog = lambda m: None
            dash.set_freeze(True)
            self.assertIn("RuntimeWatchdogSec=15", open(dash.FREEZE_CONF).read())
            dash.set_freeze(False)
            self.assertFalse(os.path.exists(dash.FREEZE_CONF))
            dash.set_netwatch(True)
            self.assertTrue(os.path.exists(dash.NET_ON))
            dash.set_netwatch(False)
            self.assertFalse(os.path.exists(dash.NET_ON))
        finally:
            dash.FREEZE_CONF, dash.NET_ON, dash.netwatch_install, dash.subprocess.run, dash.slog = saved


class DeletePass(unittest.TestCase):
    """Deleting a pass that's in the way: only future observations on this station."""

    def setUp(self):
        self.calls = []
        self.orig = (dash.http_json, dash.tokens, dash.station_id)
        dash.tokens = lambda: ("tok", "")
        dash.station_id = lambda: "2009"

    def tearDown(self):
        dash.http_json, dash.tokens, dash.station_id = self.orig

    def fake(self, obs):
        def http_json(url, token=None, body=None, timeout=60, method=None):
            self.calls.append((method or "GET", url))
            return (200, {"detail": "Observation deleted successfully."}) if method == "DELETE" else (200, obs)
        dash.http_json = http_json

    def test_deletes_future_obs_on_this_station(self):
        self.fake({"id": 5, "ground_station": 2009, "status": "future", "start": iso(time.time() + 3600), "norad_cat_id": 25544})
        ok, msg = dash.delete_obs(5)
        self.assertTrue(ok, msg)
        self.assertEqual(self.calls[-1], ("DELETE", dash.NET + "/observations/5/"))

    def test_refuses_other_station_and_started(self):
        self.fake({"id": 6, "ground_station": 1920, "status": "future", "start": iso(time.time() + 3600)})
        self.assertFalse(dash.delete_obs(6)[0])
        self.fake({"id": 7, "ground_station": 2009, "status": "future", "start": iso(time.time() + 20)})
        self.assertFalse(dash.delete_obs(7)[0])
        self.assertFalse(any(m == "DELETE" for m, _ in self.calls))


class Rotator(unittest.TestCase):
    def test_no_rotator_no_command(self):
        orig = dash.rotor_info
        dash.rotor_info = lambda: {"enabled": False, "model": "", "port": "", "flip": False}
        try:
            self.assertIn("error", dash.rotor_cmd("goto", 10, 10))
        finally:
            dash.rotor_info = orig


class Grader(unittest.TestCase):
    """The grader copies waterfalls and decoded pictures out of the SatNOGS container with
    'docker exec ... cat' (its /tmp is a tmpfs that 'docker cp' can't see)."""

    @classmethod
    def setUpClass(cls):
        cls.root = os.path.join(TMP, "container")
        os.makedirs(cls.root + "/tmp/.satnogs/data")
        cls.docker = os.path.join(TMP, "docker")
        with open(cls.docker, "w") as f:
            f.write('#!/bin/sh\n[ "$1" = exec ] && [ "$3" = cat ] && exec cat "%s$4"\nexit 1\n' % cls.root)
        os.chmod(cls.docker, os.stat(cls.docker).st_mode | stat.S_IEXEC)
        os.environ.update(DOCKER_CMD=cls.docker, WATERFALL_KEEP_DIR=os.path.join(TMP, "keepwf"), WATERFALL_KEEP="2",
                          PICTURE_KEEP_DIR=os.path.join(TMP, "keeppics"), PICTURE_KEEP="2", STATUS_FILE=os.path.join(TMP, "st.json"))
        cls.w = load("watcher", "grader/grade_watcher.py")

    def put(self, name, data):
        with open(self.root + "/tmp/.satnogs/data/" + name, "wb") as f:
            f.write(data)
        return "/tmp/.satnogs/data/" + name

    def test_keep_waterfalls_newest_only(self):
        for i in range(4):
            self.w.keep_waterfall(str(i), self.put("waterfall_%d.png" % i, PNG))
            time.sleep(0.02)
        self.assertEqual(sorted(os.listdir(os.environ["WATERFALL_KEEP_DIR"])), ["2.png", "3.png"])
        self.w.keep_waterfall("9", "/tmp/.satnogs/data/missing.png")          # logged, not fatal

    def test_keep_pictures_checks_content(self):
        self.w.keep_picture(self.put("data_7_x.png", PNG))
        self.w.keep_picture(self.put("data_8_x.png", b"not a picture"))
        self.w.keep_picture(self.put("waterfall_9_x.png", PNG))               # not a decoded picture
        self.assertEqual(os.listdir(os.environ["PICTURE_KEEP_DIR"]), ["data_7_x.png"])

    def test_sstv_pictures_collected(self):
        out = os.path.join(TMP, "nf", "sstv", "out")
        os.makedirs(out, exist_ok=True)
        with open(os.path.join(out, "data_77_sstv_1.png"), "wb") as f:
            f.write(PNG)
        self.w.NF_HOST = os.path.join(TMP, "nf")
        self.w.sstv_collect(set())
        self.assertIn("data_77_sstv_1.png", os.listdir(os.environ["PICTURE_KEEP_DIR"]))

    def test_sstv_off_without_settings(self):
        self.w.SSTV_CONF = os.path.join(TMP, "none.json")
        self.assertIsNone(self.w.sstv_conf())


if __name__ == "__main__":
    unittest.main()


class WiFi(unittest.TestCase):
    """Wi-Fi signal in Station health: read from /proc and `iw`, never needs a scan."""
    def fake(self, route, wireless, iw):
        real_open, real_run = open, dash.run
        files = {"/proc/net/route": route, "/proc/net/wireless": wireless}
        def fopen(p, *a, **k):
            return io.StringIO(files[p]) if p in files else real_open(p, *a, **k)
        dash.open = fopen
        dash.run = lambda cmd, timeout=10: iw if cmd[:2] == ["iw", "dev"] else ""
        self.addCleanup(lambda: (delattr(dash, "open"), setattr(dash, "run", real_run)))

    ROUTE_W = "Iface\tDestination\tGateway\nwlan0\t00000000\t0100A8C0\nwlan0\t0000A8C0\t00000000\n"
    WIRELESS = ("Inter-| sta-|   Quality        |   Discarded packets\n face | tus | link level noise |  nwid  crypt\n"
                " wlan0: 0000   63.  -47.  -256        0      0      0      0     36        0\n")

    def test_wifi_reading(self):
        self.fake(self.ROUTE_W, self.WIRELESS, "Connected to 60:83:e7:f0:c2:73 (on wlan0)\n\tSSID: x\n\tfreq: 2422.0\n\tsignal: -47 dBm\n")
        w = dash.wifi_now()
        self.assertEqual((w["iface"], w["ok"], w["dbm"], w["band"]), ("wlan0", True, -47, "2.4 GHz"))

    def test_five_ghz_and_iw_signal(self):
        self.fake(self.ROUTE_W, self.WIRELESS.replace("-47.", "0."), "Connected to x\n\tfreq: 5805\n\tsignal: -78 dBm\n")
        w = dash.wifi_now()
        self.assertEqual((w["dbm"], w["band"]), (-78, "5 GHz"))

    def test_not_connected(self):
        self.fake("Iface\tDestination\n", self.WIRELESS, "Not connected.\n")
        w = dash.wifi_now()
        self.assertEqual((w["ok"], w["dbm"]), (False, None))

    def test_wired(self):
        self.fake("Iface\tDestination\tGateway\neth0\t00000000\t0100A8C0\n", "", "")
        self.assertEqual(dash.wifi_now(), {"wired": "eth0"})


class Telemetry(unittest.TestCase):
    """Telemetry from space: headline values picked by name, units only where the name gives one."""
    FS = {"packet_type": "beacon_basic", "satellite_name": "CTS1", "uptime_ms": 5028850, "eps_battery_voltage_mv": 15619,
          "eps_battery_percent": 89, "eps_battery_temperature_0_cc": 32767, "eps_battery_temperature_1_cc": 1763,
          "obc_temperature_cc": 2050, "reboot_reason": "brownout_reset", "cts1_operation_state": "nominal_with_radio_tx",
          "friendly_message": "Hello from CalgaryToSpace FrontierSat", "crc32": 2007621082, "dest_callsign": "CTS1"}

    def test_highlights(self):
        hl = {h[0]: (h[2], h[3]) for h in dash.tlm_highlights(self.FS)}
        self.assertEqual(hl["Battery"], (15.62, "V"))
        self.assertEqual(hl["Battery charge"], (89, "%"))
        self.assertEqual(hl["Battery temperature"], (17.6, "°C"))         # the 32767 "no reading" one is skipped
        self.assertEqual(hl["Computer temperature"], (20.5, "°C"))
        self.assertEqual(hl["Uptime"], (1.4, "h"))
        self.assertEqual(hl["Last reset"][0], "brownout_reset")
        self.assertIn("FrontierSat", hl["Message"][0])
        self.assertNotIn("crc32", [h[1] for h in dash.tlm_highlights(self.FS)])

    def test_no_unit_guessing(self):
        self.assertEqual(dash.tlm_unit("bcn_eps_batt1_temp", 2126), (2126, ""))  # raw: the name doesn't say

    def test_store_and_round(self):
        dash.tlm.update(sats={}, seen=[], n_undec=0)
        dash.tlm_store(69015, "FrontierSat", "15758318", 1798526967, self.FS)
        dash.tlm_store(69015, "FrontierSat", "15758319", 1798527967, dict(self.FS, eps_battery_voltage_mv=15500))
        s = dash.tlm["sats"]["69015"]
        self.assertEqual((s["frames"], s["obs"]), (2, "15758319"))
        self.assertEqual([v for t, v in s["hist"]["eps_battery_voltage_mv"]], [15619, 15500])   # stored raw
        rep = dash.tlm_report()
        self.assertEqual([v for t, v in rep["sats"][0]["hist"]["eps_battery_voltage_mv"]], [15.62, 15.5])  # shown in volts
        self.assertEqual(rep["sats"][0]["name"], "FrontierSat")


class TelemetryFiles(unittest.TestCase):
    def test_client_json_frames_unwrapped(self):
        """The SatNOGS client stores each packet as JSON with a base64 "pdu"; telemetry must decode the packet."""
        import base64, tempfile
        pkt = bytes.fromhex("86829cac82a6609882a6a04040e103f0")
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "data_15788746_2026-12-31T18-09-32"), "w") as f:
            json.dump({"pdu": base64.b64encode(pkt).decode(), "timestamp": "2026-12-31T18:09:32Z"}, f)
        got = []
        real = (dash.FRAMES, dash.tlm_have, dash.sched_guard, dash.obs_norad, dash.tlm_decode, dash.tlm_save, dash.light_pi)
        dash.FRAMES, dash.tlm_have, dash.sched_guard, dash.light_pi = d, (lambda: True), (lambda: None), (lambda: False)
        dash.obs_norad = lambda oid: (68635, "CANVAS")
        dash.obs_cache["15788746"] = {"norad_cat_id": 68635}
        dash.tlm_decode = lambda items: got.extend(items) or {}
        dash.tlm_save = lambda: None
        dash.catalog["dec"] = {"68635": ["canvas", "X"]}
        dash.TLM_NAMES.clear(); dash.tlm.update(seen=[])
        try:
            dash.tlm_round()
        finally:
            dash.FRAMES, dash.tlm_have, dash.sched_guard, dash.obs_norad, dash.tlm_decode, dash.tlm_save, dash.light_pi = real
        self.assertEqual(got[0][1:], ("canvas", pkt))


class TelemetryUnits(unittest.TestCase):
    """Real-world values from SatNOGS's telemetry dashboards (fixture: parts of the real CANVAS and UmKA-1 ones)."""
    G = json.load(open(os.path.join(os.path.dirname(__file__), "fixtures", "grafana-canvas-umka.json")))

    def test_math(self):
        self.assertAlmostEqual(dash.g_eval("*0.2820000 - 577.700", 2118), 19.576, 3)   # CANVAS battery temperature
        self.assertEqual(dash.g_eval(" / 100", 2370), 23.7)
        self.assertEqual(dash.g_eval(" / -1", 122), -122.0)
        self.assertEqual(dash.g_eval("&49152/16384", 0xC000), 3.0)                    # InfluxQL: & binds like *
        self.assertEqual(dash.g_eval("*1000+400000000", 37250), 437250000.0)
        self.assertIsNone(dash.g_eval("*__import__('os')", 1))

    def test_canvas(self):
        conv = dash.g_fields(self.G["canvas"])
        self.assertNotIn("pid", conv)                                                 # counters and times are left out
        f = {"bcn_eps_batt1_temp": 2118, "bcn_battery_curr": 145, "bcn_pwr_mntr1_all_pnl_curr": 114, "bcn_eps_battery_soc": 97,
             "bcn_mode_system_mode": 1, "bcn_pwr_mntr3_main_bus_voltage": 16720, "bcn_eps_uhf_pwr": True}
        self.assertEqual(dash.tlm_convert("bcn_eps_batt1_temp", 2118, conv), ("BAT 1 TEMP", 19.58, "°C"))
        self.assertEqual(dash.tlm_convert("bcn_battery_curr", 145, conv), ("Battery Current", 0.234, "A"))
        self.assertEqual(dash.tlm_convert("bcn_mode_system_mode", 1, conv), ("CDH Mode", "SAFE", ""))
        self.assertEqual(dash.tlm_convert("bcn_eps_uhf_pwr", True, conv), ("UHF Power State", "ENABLED", ""))
        hl = {h[1]: h for h in dash.tlm_highlights(f, conv)}
        self.assertEqual(hl["bcn_pwr_mntr3_main_bus_voltage"][2:], [16.72, "V"])
        self.assertEqual(hl["bcn_eps_battery_soc"][2:], [97, "%"])

    def test_umka(self):
        conv = dash.g_fields(self.G["umka"])
        self.assertEqual(dash.tlm_convert("uab", 7860, conv), ("Battery Voltage", 7.86, "V"))
        self.assertEqual(dash.tlm_convert("uptime_uhf", 76925, conv), ("Uptime UMKA-1", "21 h 22 min", ""))
        self.assertEqual(dash.tlm_convert("t1_pw", 2370, conv), ("Battery 1", 23.7, "°C"))
        self.assertEqual(dash.tlm_convert("isb1", 1140, conv), ("Solar panel 1", 1140, "mA"))

    def test_zero_battery_is_no_reading(self):
        dash.tlm.update(sats={})
        dash.tlm_store(69015, "FrontierSat", "1", 100, {"eps_battery_voltage_mv": 15619, "obc_temperature_cc": 2050})
        dash.tlm_store(69015, "FrontierSat", "2", 200, {"eps_battery_voltage_mv": 0, "obc_temperature_cc": 3480})
        f = dash.tlm["sats"]["69015"]["fields"]
        self.assertEqual((f["eps_battery_voltage_mv"], f["obc_temperature_cc"]), (15619, 3480))
        self.assertNotIn("Battery", [h[0] for h in dash.tlm_highlights({"eps_battery_voltage_mv": 0, "obc_temperature_cc": 3480})])


class TelemetryRefetch(unittest.TestCase):
    def test_refetch_collects_last_week(self):
        now = time.time()
        rows = [{"id": 501, "start": iso(now - 3600), "norad_cat_id": 68635, "tle0": "0 CANVAS",
                 "demoddata": [{"payload_demod": dash.PIC_HOST + "/x/data_501_a"}, {"payload_demod": dash.PIC_HOST + "/x/data_501_img.png"}]},
                {"id": 502, "start": iso(now - 7200), "norad_cat_id": 99999, "tle0": "0 NODEC", "demoddata": [{"payload_demod": dash.PIC_HOST + "/x/data_502_a"}]},
                {"id": 400, "start": iso(now - 9 * 86400), "norad_cat_id": 68635, "tle0": "0 CANVAS", "demoddata": [{"payload_demod": dash.PIC_HOST + "/x/data_400_a"}]}]
        real = (dash.fetch_json, dash.station_id, dash.tlm_have, dash.tlm_round_inner, dash.save_usage, dash.save_obs_cache)
        ran = []
        dash.fetch_json = lambda url, **k: (rows, None)
        dash.station_id, dash.tlm_have = (lambda: 3345), (lambda: True)
        dash.tlm_round_inner = lambda progress=None: ran.append(1)
        dash.save_usage = dash.save_obs_cache = lambda: None
        dash.catalog["dec"] = {"68635": ["canvas", "X"]}
        dash.usage["tframes"] = {}
        dash.tlm["refetch"] = None
        try:
            dash.tlm_refetch()
            for _ in range(50):
                if (dash.tlm.get("refetch") or {}).get("state") in ("ok", "failed"):
                    break
                time.sleep(0.05)
        finally:
            dash.fetch_json, dash.station_id, dash.tlm_have, dash.tlm_round_inner, dash.save_usage, dash.save_obs_cache = real
        self.assertEqual(dash.tlm["refetch"]["state"], "ok", dash.tlm["refetch"])
        self.assertEqual(list(dash.usage["tframes"]), ["501"])                 # decoder satellites, last 7 days only
        self.assertEqual(dash.usage["tframes"]["501"]["urls"], [dash.PIC_HOST + "/x/data_501_a"])   # pictures left out
        self.assertEqual(ran, [1])
        self.assertIn("502", dash.obs_cache)                                     # every pass's satellite is remembered


class TelemetryFixes(unittest.TestCase):
    def test_sanity_and_durations(self):
        conv = {"cur": {"label": "Battery Current", "unit": "amp", "expr": "*0.0008", "map": {}},
                "t": {"label": "CDH temp", "unit": "celsius", "expr": "", "map": {}},
                "up": {"label": "Uptime", "unit": "s", "expr": "", "map": {}},
                "upm": {"label": "Uptime", "unit": "m", "expr": "/60", "map": {}},
                "v": {"label": "tlm_mb_battpack_0_voltage", "unit": "volt", "expr": "*0.008", "map": {}}}
        self.assertEqual(dash.tlm_convert("cur", 65500, conv)[1], dash.OUT_OF_RANGE)   # 52.4 A: not physical
        self.assertEqual(dash.tlm_convert("t", 2366, conv)[1], dash.OUT_OF_RANGE)
        self.assertEqual(dash.tlm_convert("up", 897546, conv)[1], "10 d 9 h")
        self.assertEqual(dash.tlm_convert("upm", 36565, conv)[1], "10 h 9 min")       # KOSTKA: seconds / 60, in minutes
        hl = dash.tlm_highlights({"cur": 65500, "t": 2366, "v": 376}, conv)
        self.assertEqual([h[1] for h in hl], ["v"])                                    # out-of-range values stay off the tiles

    def test_labels(self):
        dashb = {"panels": [{"title": "Voltages", "fieldConfig": {"defaults": {"unit": "volt"}}, "targets": [
            {"alias": "tlm_mb_battpack_0_voltage", "select": [[{"type": "field", "params": ["tlm_mb_battpack_0_voltage"]}, {"type": "math", "params": ["*0.008"]}]]}]},
            {"title": "Temperatures", "fieldConfig": {"defaults": {"unit": "celsius"}}, "targets": [
            {"alias": "MCU", "select": [[{"type": "field", "params": ["mrg_temp_mcu"]}, {"type": "math", "params": [" / 100"]}]]},
            {"alias": "MCU", "select": [[{"type": "field", "params": ["obc_temp_mcu_f"]}]]}]}]}
        conv = dash.g_fields(dashb)
        self.assertEqual(conv["tlm_mb_battpack_0_voltage"]["label"], "Battpack 0 voltage")
        labels = [h[0] for h in dash.tlm_highlights({"mrg_temp_mcu": 2383, "obc_temp_mcu_f": 17.78}, conv)]
        self.assertEqual(sorted(labels), ["MCU", "MCU (MRG)"])                       # second one gets its subsystem

    def test_hidden(self):
        dash.save_tlm_hidden([68635, "57172"])
        self.assertEqual(dash.tlm_hidden(), {"68635", "57172"})
        dash.save_tlm_hidden([])


class MeteorPictures(unittest.TestCase):
    """Meteor-M: recorder inside the container (grader file run as kit_meteor.py), SatDump on the host,
    the dashboard's switch and the Scheduler's transmitter choice."""
    @classmethod
    def setUpClass(cls):
        cls.home = os.path.join(TMP, "meteor-home")
        os.makedirs(cls.home, exist_ok=True)
        os.environ["KIT_METEOR_HOME"] = cls.home
        cls.w = load("watcher_m", "grader/grade_watcher.py")

    def test_sample_rate_matches_satnogs_client(self):
        # values from satnogsclient/radio/grsat.py find_sample_rate (client 2.2)
        for baud, script, rate in (("40000.0", "satnogs_fsk.py", 160000), ("32000", "satnogs_fsk.py", 128000),
                                   ("72000.0", "satnogs_fm.py", 48000), ("40000.0", "satnogs_bpsk.py", 160000),
                                   ("9600", "satnogs_fsk.py", 57600), ("None", "satnogs_noaa_apt_decoder.py", 66560)):
            self.assertEqual(self.w.iq_rate(baud, script), rate, (baud, script))

    def test_norad_from_tle_argument(self):
        tle = json.dumps({"tle0": "METEOR M2-3", "tle1": "1 57166U ...", "tle2": "2 57166  98.6 100.0"})
        self.assertEqual(self.w.tle_norad(tle), 57166)
        self.assertEqual(self.w.tle_norad("garbage"), 0)

    def _conf(self, on=True):
        with open(os.path.join(self.home, "conf.json"), "w") as f:
            json.dump({"on": on, "upload": True, "sats": [57166, 59051]}, f)

    def test_record_only_meteor_passes_wide_enough(self):
        import socket
        self._conf()
        os.environ["UDP_DUMP_PORT"] = "57391"
        script = os.path.join(ROOT, "grader", "grade_watcher.py")
        env = dict(os.environ)
        tle = json.dumps({"tle2": "2 57166  98.6"})
        subprocess.run([sys.executable, script, "pre", "777", "72000.0", "satnogs_fm.py", tle], env=env, timeout=30)
        self.assertIn("48 kHz", json.load(open(os.path.join(self.home, "log.json")))[0]["note"])
        subprocess.run([sys.executable, script, "pre", "778", "9600", "satnogs_fsk.py", json.dumps({"tle2": "2 25544 51"})], env=env, timeout=30)
        self.assertFalse(os.path.exists(os.path.join(self.home, "rec", "778.pid")))
        subprocess.run([sys.executable, script, "pre", "779", "40000.0", "satnogs_fsk.py", tle], env=env, timeout=30)
        pid = os.path.join(self.home, "rec", "779.pid")
        for _ in range(50):
            if os.path.exists(pid):
                break
            time.sleep(0.1)
        time.sleep(0.5)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        pkt = (b"\x00\x00\x80\x3e" * 2) * 184           # complex 0.25+0.25j
        for _ in range(500):
            s.sendto(pkt, ("127.0.0.1", 57391))
            time.sleep(0.001)
        time.sleep(0.3)
        subprocess.run([sys.executable, script, "post", "779"], env=env, timeout=30)
        meta = os.path.join(self.home, "rec", "779.json")
        for _ in range(50):
            if os.path.exists(meta):
                break
            time.sleep(0.1)
        m = json.load(open(meta))
        self.assertTrue(m["done"])
        self.assertEqual((m["rate"], m["norad"]), (160000, 57166))
        self.assertGreater(m["samples"], 0)
        raw = open(os.path.join(self.home, "rec", "779.raw"), "rb").read()
        self.assertEqual(len(raw), m["samples"] * (4 if m["format"] == "s16" else 8))
        if m["format"] == "s16":
            self.assertEqual(raw[:4], (4096).to_bytes(2, "little", signed=True) * 2)

    def _png(self, path, w=1568, h=800):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + w.to_bytes(4, "big") + h.to_bytes(4, "big") + b"\0" * 20)

    def test_picks_best_pictures(self):
        d = os.path.join(TMP, "sdout", "MSU-MR")
        for n in ("MSU-MR_rgb_AVHRR_221_False_Color.png", "MSU-MR_rgb_AVHRR_221_False_Color_corrected.png",
                  "MSU-MR_rgb_Natural_Color_corrected.png", "MSU-MR_10.8um_Thermal_IR_(Uncalibrated)_corrected.png",
                  "MSU-MR_rgb_AVHRR_124_False_Color_corrected.png", "MSU-MR-1.png",
                  "MSU-MR_rgb_AVHRR_3a21_False_Color_projected.png"):
            self._png(os.path.join(d, n))
        self._png(os.path.join(d, "MSU-MR_rgb_Day_Microphysics_corrected.png"), h=20)   # too short: ignored
        got = [os.path.basename(p) for p in self.w.m_pick(os.path.dirname(d))]
        self.assertEqual(got, ["MSU-MR_rgb_AVHRR_221_False_Color_corrected.png", "MSU-MR_rgb_Natural_Color_corrected.png",
                               "MSU-MR_10.8um_Thermal_IR_(Uncalibrated)_corrected.png"])
        night = os.path.join(TMP, "sdnight")
        self._png(os.path.join(night, "MSU-MR", "MSU-MR-5.png"))
        self.assertEqual([os.path.basename(p) for p in self.w.m_pick(night)], ["MSU-MR-5.png"])

    def test_decode_with_satdump(self):
        w = self.w
        host = os.path.join(TMP, "m-host")
        rec = os.path.join(host, "rec")
        os.makedirs(rec, exist_ok=True)
        os.makedirs(os.path.join(host, "out"), exist_ok=True)
        open(os.path.join(rec, "901.raw"), "wb").write(b"\0" * 4000)
        json.dump({"obs": 901, "norad": 59051, "rate": 160000, "format": "s16", "samples": 1000, "seconds": 300,
                   "peak": 0.2, "done": True}, open(os.path.join(rec, "901.json"), "w"))
        bindir = os.path.join(TMP, "fakebin")
        os.makedirs(bindir, exist_ok=True)
        fake = os.path.join(bindir, "satdump")
        # a fake SatDump: finds nothing at 72k, pictures at 80k; records its arguments
        with open(fake, "w") as f:
            f.write("#!/bin/sh\necho \"$@\" >> %s/args\n[ \"$1\" = meteor_m2-x_lrpt_80k ] || exit 0\n"
                    "mkdir -p \"$4/MSU-MR\"\npython3 -c \"import sys;open(sys.argv[1],'wb').write(b'\\x89PNG\\r\\n\\x1a\\n'+b'\\0\\0\\0\\rIHDR'+(1568).to_bytes(4,'big')+(900).to_bytes(4,'big')+bytes(20))\" \"$4/MSU-MR/MSU-MR_rgb_Natural_Color_corrected.png\"\n" % TMP)
        os.chmod(fake, 0o755)
        calls = []
        saved = (w.M_DIR_HOST, w.PIC_DIR, w.dexec, w.flowgraph_running, os.environ["PATH"])
        try:
            w.M_DIR_HOST, w.PIC_DIR = host, os.path.join(TMP, "m-pics")
            w.dexec = lambda args, timeout=120: calls.append(args) or types.SimpleNamespace(returncode=0, stdout="", stderr="")
            w.flowgraph_running = lambda: False
            os.environ["PATH"] = bindir + os.pathsep + os.environ["PATH"]
            w.m_state["busy"] = "901.json"
            w.m_decode(os.path.join(rec, "901.json"), {"on": True, "upload": True})
        finally:
            w.M_DIR_HOST, w.PIC_DIR, w.dexec, w.flowgraph_running, os.environ["PATH"] = saved
        args = open(os.path.join(TMP, "args")).read().splitlines()
        self.assertEqual([a.split()[0] for a in args], ["meteor_m2-x_lrpt", "meteor_m2-x_lrpt_80k"])
        self.assertIn("--samplerate 160000 --baseband_format cs16", args[0])
        self.assertTrue(os.path.exists(os.path.join(TMP, "m-pics", "data_901_meteor_1.png")))
        self.assertEqual(calls[0][0], "cp")
        self.assertTrue(calls[0][-1].startswith("/tmp/.satnogs/data/data_901_meteor_1"))
        log = json.load(open(os.path.join(host, "log.json")))[0]
        self.assertIn("1 picture (80k)", log["note"])
        self.assertEqual(log["pictures"][0]["what"], "Natural Color")
        self.assertEqual(w.m_what("msu_mr_rgb_AVHRR_221_False_Color_corrected.png"), "AVHRR 221 False Color")
        self.assertEqual(w.m_what("msu_mr_rgb_MSU-MR_124_False_Color.png"), "124 False Color")
        self.assertFalse(os.path.exists(os.path.join(rec, "901.raw")))   # recording deleted afterwards
        self.assertIsNone(w.m_state["busy"])

    def test_script_settings_written_unsafe(self):
        conf = dash.CONF
        os.makedirs(os.path.dirname(conf), exist_ok=True)
        open(conf, "w").write("satnogs_station_id: '1920'\n")
        dash.write_config(dict(dash.M_KEYS))
        text = open(conf).read()
        self.assertIn("satnogs_pre_observation_script: !unsafe 'python3 /opt/satnogs-non-free/kit_meteor.py pre {{ID}}", text)
        self.assertEqual(dash.m_hooks(), "ours")
        dash.write_config({k: None for k in dash.M_KEYS})
        self.assertEqual(dash.m_hooks(), "none")
        open(conf, "a").write("satnogs_post_observation_script: '/home/pi/my-upload.sh {{ID}}'\n")
        self.assertEqual(dash.m_hooks(), "other")
        code, reply = dash.save_meteor({"on": True})
        self.assertEqual(code, 409)
        self.assertIn("own before/after-pass scripts", reply["error"])

    def test_scheduler_picks_iq_transmitter(self):
        txs = [{"uuid": "LRPT72", "desc": "LRPT", "net": [50, 5, 1, 56]},
               {"uuid": "IQ137100", "iq": True, "net": [3, 9, 0, 12]},
               {"uuid": "IQ137900", "iq": True, "net": [40, 10, 0, 50]}]
        self.assertEqual(dash.choose_tx(txs, {"tx": "LRPT72"}, False), "IQ137900")
        self.assertEqual(dash.choose_tx(txs[:1], {"tx": "LRPT72"}, False), "LRPT72")


class GrOnly(unittest.TestCase):
    """Issue #31: Find passes, "Only satellites gr-satellites decodes"."""
    def test_only_gr_satellites_with_gr_transmitter(self):
        gr_norad = sorted(dash.GRSAT_FREQS)[0]
        seen = {}
        def fake(hours, min_el, norads=None, target=None, kind=None, skip_rare=False):
            seen["norads"] = norads
            return [{"norad": gr_norad, "name": "GR", "start": iso(time.time() + 600), "end": iso(time.time() + 1200), "max_el": 40,
                     "conflict": False, "tx": [{"uuid": "CWBEACON", "kind": "cw"}, {"uuid": "GRDATA", "gr": True, "kind": "data"}]},
                    {"norad": 99999, "name": "NOGR", "start": iso(time.time() + 600), "end": iso(time.time() + 1200), "max_el": 40,
                     "conflict": False, "tx": [{"uuid": "X", "kind": "data"}]}]
        saved = (dash.compute_passes, dash.run_job)
        try:
            dash.compute_passes = fake
            dash.run_job = lambda what, job: job() or True
            dash.manual_find(12, 20, False, gr_only=True)
        finally:
            dash.compute_passes, dash.run_job = saved
        self.assertTrue(seen["norads"] <= set(dash.GRSAT_FREQS))
        found = dash.sched["found"]
        self.assertEqual([p["norad"] for p in found], [gr_norad])
        self.assertEqual(found[0]["pick"], "GRDATA")
        self.assertIn("f_gr", dash.PAGE)


class RotatorRange(unittest.TestCase):
    def test_test_accepts_450_and_180(self):
        src = open(os.path.join(ROOT, "dashboard", "src", "app.py")).read()
        self.assertIn("0 <= az <= 450 and 0 <= el <= 180", src)
        self.assertNotIn("Azimuth 0-360", src)


class RotatorMoves(unittest.TestCase):
    def test_travel_and_crossing(self):
        self.assertEqual(dash.az_travel(350, 10), 340)           # north stop: the long way round
        self.assertEqual(dash.az_travel(170, 190), 20)
        self.assertEqual(dash.az_travel(170, 190, 180.0), 340)   # south stop
        self.assertTrue(dash.crosses([330, 345, 0, 15]))
        self.assertFalse(dash.crosses([150, 170, 190, 210]))
        self.assertTrue(dash.crosses([150, 170, 190, 210], 180.0))
        self.assertEqual(dash.flip_azel(350, 20), (170, 160))
        self.assertEqual(dash.flip_azel(10, -3), (190, 180))

    def test_counting(self):
        saved = dict(dash.moves)
        try:
            dash.moves.update(days={}, last=None, saved=time.time())
            for az, el in ((100, 10), (100, 10), (110, 12), (350, 20), (10, 22)):
                dash.count_move(az, el)
            d = dash.moves_report()["today"]
            self.assertEqual(d["starts"], 3)                      # the repeat isn't a move
            self.assertEqual(d["swings"], 2)                      # 110 -> 350 and 350 -> 10 (past north the long way)
            self.assertGreater(d["secs"], 100)
            self.assertTrue(any("long swing: azimuth 350° to 10°" in m for _, m in dash.share["log"]))
        finally:
            dash.moves.update(saved)

    def test_tracking_step_setting(self):
        clean, errs = dash.validate({"satnogs_rot_threshold": "6"})
        self.assertEqual(clean, {"satnogs_rot_threshold": "6"})
        self.assertIn("satnogs_rot_threshold", dash.validate({"satnogs_rot_threshold": "12"})[1])
        self.assertIn("satnogs_rot_threshold", dash.validate({"satnogs_rot_threshold": "1"})[1])


class RotatorPage(unittest.TestCase):
    def test_rotator_settings_on_rotator_page(self):
        self.assertIn('id="rotgroup"', dash.PAGE)
        self.assertIn('data-pane="station rotor" id="stationtail"', dash.PAGE)   # Review/Apply on both pages
        self.assertLess(dash.PAGE.index('id="rotgroup"'), dash.PAGE.index('id="sh_card"'))
        self.assertLess(dash.PAGE.index('id="sh_card"'), dash.PAGE.index('id="rt_card"'))


class WaitAtNextPass(unittest.TestCase):
    def setUp(self):
        self.saved = {k: getattr(dash, k) for k in ("wait_on", "drives_rotor", "wait_passes", "rotor_cmd", "share_conf", "pass_path")}
        self.calls = []
        dash.wait_on = lambda: True
        dash.drives_rotor = lambda: True
        dash.share_conf = lambda: {"mode": "host", "flip": True, "stop": "N"}
        dash.rotor_cmd = lambda cmd, az=None, el=None, what="", ahead=None: self.calls.append((cmd, az, el, what, ahead)) or {"az": az, "el": el}
        dash.share["holder"] = None
        dash.wait_state["pointed"] = None

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(dash, k, v)

    def passes(self, start_in, path):
        now = time.time()
        dash.pass_path = lambda o, sid: path
        dash.wait_passes = lambda: [(now + start_in, now + start_in + 600, {"id": 7, "sat": "BISONSAT"}, 3345)]

    def test_after_a_pass_points_at_next_start_flipped(self):
        self.passes(600, [(321, 0), (350, 20), (20, 26), (79, 0)])   # crosses north: turned round
        self.assertTrue(dash.wait_tick(after_pass=True))
        cmd, az, el, what, ahead = self.calls[0]
        self.assertEqual((cmd, az, el, ahead), ("goto", 141.0, 180.0, 0))
        self.assertIn("over the top", what)
        dash.wait_tick(after_pass=True)
        self.assertEqual(len(self.calls), 1)                       # once per pass

    def test_lone_pass_only_shortly_before(self):
        self.passes(600, [(160, 0), (250, 60), (340, 0)])           # no crossing
        self.assertFalse(dash.wait_tick())                          # 10 min away, not right after a pass: park instead
        self.passes(200, [(160, 0), (250, 60), (340, 0)])
        dash.wait_tick()
        self.assertEqual(self.calls[0][1:3], (160.0, 0.0))

    def test_not_during_a_pass(self):
        now = time.time()
        dash.wait_passes = lambda: [(now - 60, now + 300, {"id": 1}, 3345), (now + 400, now + 900, {"id": 2}, 1920)]
        self.assertTrue(dash.wait_tick(after_pass=True))
        self.assertEqual(self.calls, [])


class ElevationStrip(unittest.TestCase):
    def test_on_the_page(self):
        self.assertIn('id="lv_elev"', dash.PAGE)
        self.assertIn("function lvElev(", dash.PAGE)


class WifiChooser(unittest.TestCase):
    def setUp(self):
        self.saved = {k: getattr(dash, k) for k in ("run", "nm_ok", "wifi_iface", "wifi_saved", "pass_now", "slog", "NM_DIR")}
        self.saved_sub = dash.subprocess.run
        self.calls = []
        dash.nm_ok = lambda: True
        dash.wifi_iface = lambda: "wlan0"
        dash.pass_now = lambda sid, ahead=300: (False, "")
        dash.slog = lambda m: None
        dash.NM_DIR = tempfile.mkdtemp()
        dash.subprocess.run = lambda cmd, **k: self.calls.append(cmd) or types.SimpleNamespace(returncode=0, stdout="", stderr="")
        for f in (dash.WIFI_JOB,):
            if os.path.exists(f):
                os.remove(f)

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(dash, k, v)
        dash.subprocess.run = self.saved_sub

    def test_scan_parses_nmcli(self):
        out = ("*:Home\\:Net:AA\\:BB:6:2437 MHz:72:WPA2\n:Home\\:Net:AA\\:CC:44:5220 MHz:55:WPA2\n"
               ":Cafe:DD\\:EE:1:2412 MHz:30:\n::FF\\:00:11:2462 MHz:20:WPA2\n")
        dash.run = lambda cmd, timeout=20: out if "list" in cmd else ("running" if "RUNNING" in cmd else "")
        dash.wifi_saved = lambda: {"Home:Net": ("netplan-wlan0-Home", "U1")}
        d = dash.wifi_scan()
        self.assertEqual([n["ssid"] for n in d["networks"]], ["Home:Net", "Cafe"])     # hidden network left out
        h = d["networks"][0]
        self.assertTrue(h["in_use"] and h["saved"])
        self.assertEqual((h["bands"], h["signal"], h["band_now"]), (["2.4 GHz", "5 GHz"], 72, "2.4 GHz"))
        self.assertEqual(d["networks"][1]["security"], "open")

    def test_new_network_password_only_in_root_file(self):
        dash.run = lambda cmd, timeout=20: "U0:802-11-wireless:wlan0\n" if "--active" in cmd else ""
        dash.wifi_saved = lambda: {}
        code, reply = dash.wifi_change({"ssid": "Barn;AP", "security": "WPA2", "band": "bg", "password": "\\secret pass"})
        self.assertEqual(code, 200, reply)
        f = [os.path.join(dash.NM_DIR, x) for x in os.listdir(dash.NM_DIR)][0]
        text = open(f).read()
        self.assertEqual(os.stat(f).st_mode & 0o777, 0o600)
        self.assertIn("ssid=66;97;114;110;59;65;80;", text)          # as bytes: the ';' can't break the file
        self.assertIn("psk=\\\\secret pass", text)
        self.assertIn("band=bg", text)
        run = self.calls[-1]
        self.assertEqual(run[0], "systemd-run")
        self.assertNotIn("\\secret pass", " ".join(" ".join(c) for c in self.calls))   # never on a command line
        self.assertEqual(run[-2], "U0")                              # goes back to the old one if it fails

    def test_refusals(self):
        dash.run = lambda cmd, timeout=20: ""
        dash.wifi_saved = lambda: {}
        self.assertEqual(dash.wifi_change({"ssid": "X", "security": "WPA2", "password": "short"})[0], 400)
        self.assertEqual(dash.wifi_change({"ssid": "X", "security": "WPA2 802.1X", "password": "longenough"})[0], 400)
        dash.pass_now = lambda sid, ahead=300: (True, "ISS pass in progress")
        self.assertEqual(dash.wifi_change({"ssid": "X", "security": "", "password": None})[0], 409)

    def test_saved_network_band_only(self):
        dash.run = lambda cmd, timeout=20: "U1:802-11-wireless:wlan0\n" if "--active" in cmd else ""
        dash.wifi_saved = lambda: {"Home": ("netplan-wlan0-Home", "U1")}
        code, reply = dash.wifi_change({"ssid": "Home", "band": "bg"})
        self.assertEqual(code, 200, reply)
        self.assertIn(["nmcli", "connection", "modify", "uuid", "U1", "802-11-wireless.band", "bg"], self.calls)
        self.assertEqual(os.listdir(dash.NM_DIR), [])                # no new profile
