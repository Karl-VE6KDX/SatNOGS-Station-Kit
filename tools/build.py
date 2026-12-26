#!/usr/bin/env python3
"""Build the files stations download from the parts that are edited.

    dashboard/src/app.py      the dashboard's Python (with an @@PAGE@@ marker)
    dashboard/src/page.html   the page, with /*@@CSS@@*/ and //@@JS@@ markers
    dashboard/src/page.css    the page's styling
    dashboard/src/page.js     the page's script
        -> dashboard/satnogs-dash.py   (one file, as stations install it)

    dashboard/satnogs-dash.py, grader/grade_obs.py, grader/grade_watcher.py, grader/kit_sstv.py
        -> firstboot/vendor-data       (the first-boot installer carries all four)
        -> docs/index.html             (the setup wizard carries the installer)

The version number lives in KIT_VERSION and is written into every file.

    python3 tools/build.py                   build
    python3 tools/build.py --version 2026.34.0   set a new version, then build
    python3 tools/build.py --check           only check the built files are up to date (for tests)
"""
import base64, os, re, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P = lambda *a: os.path.join(ROOT, *a)
VERSION_RE = re.compile(r'^KIT_VERSION = "([0-9.]+)"', re.M)
VERSIONED = ["dashboard/src/app.py", "grader/grade_obs.py", "grader/grade_watcher.py", "grader/kit_sstv.py"]


def read(path):
    with open(P(path), encoding="utf-8") as f:
        return f.read()


def fail(msg):
    sys.exit("build: " + msg)


def kit_version():
    v = read("KIT_VERSION").strip()
    if not re.fullmatch(r"\d{4}\.\d+\.\d+", v):
        fail("KIT_VERSION should look like 2026.33.0, not %r" % v)
    if int(v.split(".")[1]) <= 12:
        fail("the middle number must stay above 12 (old date-style versions had a month there)")
    return v


def set_version(text, v, name):
    if len(VERSION_RE.findall(text)) != 1:
        fail("%s should have exactly one KIT_VERSION line" % name)
    return VERSION_RE.sub('KIT_VERSION = "%s"' % v, text)


def build_dashboard(v):
    app = set_version(read("dashboard/src/app.py"), v, "app.py")
    page = read("dashboard/src/page.html")
    css, js = read("dashboard/src/page.css"), read("dashboard/src/page.js")
    for text, marker, name in ((app, "@@PAGE@@", "app.py"), (page, "/*@@CSS@@*/", "page.html"), (page, "//@@JS@@", "page.html")):
        if text.count(marker) != 1:
            fail("%s should contain %s exactly once" % (name, marker))
    page = page.replace("/*@@CSS@@*/", css).replace("//@@JS@@", js)
    if '"""' in page:
        fail('the page may not contain """ (it sits in a Python r"""...""" string)')
    return app.replace("@@PAGE@@", page)


def build_vendor_data(dash, obs, watcher, sstv):
    import yaml                                   # PyYAML: apt install python3-yaml / pip install pyyaml
    vd = read("firstboot/vendor-data")
    d = yaml.safe_load(vd)
    bc = d["bootcmd"][0]
    for tag, new in (("DASHPY", dash), ("GRADEOBS", obs), ("GRADEW", watcher), ("KITSSTV", sstv)):
        start = "<<'%s'\n" % tag
        a = bc.index(start) + len(start)
        b = bc.index("\n%s\n" % tag, a)
        if "\n%s\n" % tag in "\n" + new:
            fail("%s would end the installer's heredoc early" % tag)
        bc = bc[:a] + new.rstrip("\n") + bc[b:]
    head, rest = vd[:vd.index("bootcmd:")], vd[vd.index("bootcmd:"):]
    m = re.match(r"bootcmd:\n  - \|\n", rest)
    if not m:
        fail("vendor-data: bootcmd block not where expected")
    lines = rest[m.end():].split("\n")
    n = next((i for i, l in enumerate(lines) if l and not l.startswith("    ")), len(lines))
    block = "".join(("    " + l if l else "") + "\n" for l in bc.rstrip("\n").split("\n"))
    out = head + "bootcmd:\n  - |\n" + block + "\n".join(lines[n:])
    d2 = yaml.safe_load(out)
    if d2["bootcmd"][0].rstrip("\n") != bc.rstrip("\n"):
        fail("vendor-data: the installer didn't survive the round trip")
    if yaml.safe_load(out.replace("\n", "\r\n"))["bootcmd"][0].replace("\r", "") != d2["bootcmd"][0]:
        fail("vendor-data: breaks with Windows line endings")
    if any(d2[k] != d[k] for k in d if k != "bootcmd"):
        fail("vendor-data: other settings changed")
    with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as f:
        f.write(d2["bootcmd"][0])
    try:
        r = subprocess.run(["sh", "-n", f.name], capture_output=True, text=True)
        if r.returncode:
            fail("vendor-data: shell syntax error: " + r.stderr.strip())
    finally:
        os.unlink(f.name)
    return out


def build_wizard(vd, v):
    page = read("docs/index.html")
    b64 = base64.b64encode(vd.encode()).decode()
    page, n = re.subn(r'(<script type="text/plain" id="vdsrc">)[^<]*(</script>)', lambda m: m.group(1) + b64 + m.group(2), page)
    if n != 1:
        fail("docs/index.html: installer slot (vdsrc) not found")
    return re.sub(r"SatNOGS Station Kit v?20\d\d\.[0-9.]*[0-9]", "SatNOGS Station Kit v" + v, page)


def main():
    args = sys.argv[1:]
    if "--version" in args:
        v = args[args.index("--version") + 1]
        with open(P("KIT_VERSION"), "w") as f:
            f.write(v + "\n")
    v = kit_version()
    want = {}
    for path in VERSIONED[1:]:
        want[path] = set_version(read(path), v, path)
    want["dashboard/src/app.py"] = set_version(read("dashboard/src/app.py"), v, "app.py")
    want["dashboard/satnogs-dash.py"] = build_dashboard(v)
    want["firstboot/vendor-data"] = build_vendor_data(want["dashboard/satnogs-dash.py"], want["grader/grade_obs.py"], want["grader/grade_watcher.py"], want["grader/kit_sstv.py"])
    want["docs/index.html"] = build_wizard(want["firstboot/vendor-data"], v)
    stale = [p for p, text in want.items() if not os.path.exists(P(p)) or read(p) != text]
    if "--check" in args:
        if stale:
            fail("out of date, run python3 tools/build.py: " + ", ".join(stale))
        print("build: everything up to date (v%s)" % v)
        return
    for p in stale:
        with open(P(p), "w", encoding="utf-8") as f:
            f.write(want[p])
    print("build: v%s, %s" % (v, ("updated " + ", ".join(stale)) if stale else "nothing to change"))


if __name__ == "__main__":
    main()
