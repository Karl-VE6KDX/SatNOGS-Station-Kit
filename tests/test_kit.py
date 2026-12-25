"""Checks run on every pull request (GitHub Actions) and before each release.

    python3 -m unittest discover -s tests -v

Needs Python 3 with PyYAML; sgp4 and Node.js are used when present (their tests are skipped
otherwise). Nothing here talks to SatNOGS: network calls are replaced with test data.
"""
import gzip, importlib.util, io, json, os, shutil, stat, subprocess, sys, tempfile, time, unittest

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
        for path in ("dashboard/satnogs-dash.py", "grader/grade_obs.py", "grader/grade_watcher.py"):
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
        self.real = (dash.db_cached, dash.station_meta, dash.station_id, dash.existing_obs)
        dash.db_cached = lambda name, path, max_age=0: self.tles if name == "tle" else self.txs
        dash.station_meta = lambda sid: {"id": 2009, "lat": 54.89, "lon": -112.299, "alt": 550, "min_horizon": 0,
                                         "min_culmination": 0, "antennas": [(430e6, 440e6)]}
        dash.station_id = lambda: 2009
        dash.existing_obs = lambda sid: []

    def tearDown(self):
        dash.db_cached, dash.station_meta, dash.station_id, dash.existing_obs = self.real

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


if __name__ == "__main__":
    unittest.main()
