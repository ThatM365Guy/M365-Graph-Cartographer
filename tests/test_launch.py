"""Launch readiness (v1.1.0): link-preview tags, the phone screen, script test status (scripts/tested.json), the tier
wording, and the feedback route (issue forms and the prefilled "Something wrong here?" links)."""
import datetime
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scanner"))
import build_page  # noqa: E402

NODE = shutil.which("node")
PAGE_URL = "https://thatm365guy.github.io/M365-Graph-Cartographer/"
REPO = "https://github.com/ThatM365Guy/M365-Graph-Cartographer"
SCRIPTS = os.path.join(ROOT, "scripts", "scenarios")


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


GRAPH = json.loads(read("data", "graph-map.json"))
TEMPLATE = read("web", "template.html")


def built():
    """The page as the release builds it (scripts embedded)."""
    if not hasattr(built, "html"):
        built.html = build_page.render(TEMPLATE, GRAPH, scripts=build_page.load_scripts(SCRIPTS))
    return built.html


def head(html):
    return html.split("</head>", 1)[0]


def meta(html, key):
    m = re.search(r'<meta (?:name|property)="' + re.escape(key) + r'" content="([^"]*)"', head(html))
    return m and m.group(1)


class LinkPreview(unittest.TestCase):
    def test_head_tags(self):
        html, n, svc = built(), len(GRAPH["scenarios"]), len(GRAPH["workloads"])
        title = "M365 Graph Cartographer: a free map of Microsoft Graph"
        desc = (f"Every Microsoft Graph API on one map, with {n} security and Purview scenarios. Least-privileged "
                "permissions, licences, limits and read-only scripts. Free, no sign-up.")
        self.assertIn(f"<title>{title}</title>", html)
        self.assertEqual(meta(html, "description"), desc)
        self.assertEqual(meta(html, "og:type"), "website")
        self.assertEqual(meta(html, "og:title"), title)
        self.assertEqual(meta(html, "og:description"), desc)
        self.assertEqual(meta(html, "og:url"), PAGE_URL)
        self.assertEqual(meta(html, "og:image"), PAGE_URL + "social-preview.png")
        self.assertEqual(meta(html, "og:image:width"), "1200")
        self.assertEqual(meta(html, "og:image:height"), "630")
        self.assertEqual(meta(html, "og:image:alt"),
                         f"The M365 Graph Cartographer map: Microsoft Graph at the centre, ringed by {svc} services")
        self.assertEqual(meta(html, "twitter:card"), "summary_large_image")
        self.assertIn(f'<link rel="canonical" href="{PAGE_URL}">', head(html))
        self.assertNotIn("{{", html.split("<script>", 1)[0], "a build marker was left in the page")

    def test_page_never_loads_the_preview(self):
        body = built().split("</head>", 1)[1]
        self.assertNotIn("social-preview", body)
        self.assertIn("img-src 'self' data:;", head(built()))   # the policy is as strict as before

    def test_build_copies_the_preview_next_to_the_page(self):
        tmp = tempfile.mkdtemp()
        try:
            png = os.path.join(tmp, "src.png")
            with open(png, "wb") as f:
                f.write(b"\x89PNG test")
            out = os.path.join(tmp, "site", "index.html")
            build_page.main(["--out", out, "--preview", png])
            with open(os.path.join(tmp, "site", "social-preview.png"), "rb") as f:
                self.assertEqual(f.read(), b"\x89PNG test")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_preview_image_and_source_are_in_the_repo(self):
        with open(os.path.join(ROOT, "assets", "social-preview.png"), "rb") as f:
            data = f.read()
        self.assertTrue(data.startswith(b"\x89PNG"))
        self.assertEqual((int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")), (1200, 630))
        svg = read("assets", "social-preview.svg")
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", svg.split("<defs>")[0] + svg.split("</defs>")[1]))
        self.assertIn(f"Every Microsoft Graph API on one map, with {len(GRAPH['scenarios'])} security and Purview scenarios.", text)
        for t in ("Free community tool", "Least-privilege permissions", "Read-only scripts", "thatm365guy.github.io · no sign-up · no tracking"):
            self.assertIn(t, text)

    def test_workflow_publishes_the_preview(self):
        yml = read(".github", "workflows", "scan.yml")
        self.assertIn('test -s "${{ runner.temp }}/site/social-preview.png"', yml)
        self.assertEqual(build_page.PREVIEW_SRC, os.path.join(ROOT, "assets", "social-preview.png"))


class PhoneScreen(unittest.TestCase):
    def test_markup(self):
        html, n = built(), len(GRAPH["scenarios"])
        for text in ["Microsoft Graph, mapped for real security and Purview jobs",
                     f"Every v1.0 API on one map. {n} step-by-step scenarios with the call, the least-privileged permission, the licence and the catch.",
                     "Copy link to open on a computer", "Share…", "Watch the 90-second tour",
                     "M365 Graph Cartographer is built for a computer: the map needs a screen at least 1,000 pixels wide.",
                     "Free and community-built · no sign-up · no tracking", "You opened a link to", "Link copied"]:
            self.assertIn(text, html)
        self.assertNotIn("It is designed for desktop screens", html)

    def test_map_is_only_built_when_wide(self):
        self.assertIn("matchMedia('(max-width: 999px)')", TEMPLATE)
        self.assertRegex(TEMPLATE, r"if \(NARROW\.matches\) \{ mobRing\(\); mobText\(\); return; \}")
        self.assertIn("@media (max-width:999px){.app,.about-back{display:none!important}.mob{display:block}", TEMPLATE)

    def test_tour_video_setting(self):
        self.assertEqual(build_page.load_version()["tourVideoUrl"], "")
        self.assertEqual(json.loads(built().split("const D = ", 1)[1].split(";\nconst $", 1)[0])["site"], {"tourVideoUrl": ""})
        tmp = tempfile.mkdtemp()
        try:
            p = os.path.join(tmp, "v.json")
            for bad in ("http://example.com/tour", "javascript:alert(1)", "https://x/\"><b>"):
                with open(p, "w", encoding="utf-8") as f:
                    json.dump({"version": "1.1.0", "released": "2026-11-28", "tourVideoUrl": bad}, f)
                with self.assertRaises(build_page.BuildError, msg=bad):
                    build_page.load_version(p)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ScriptStatus(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.folder = os.path.join(self.tmp, "scenarios")
        os.makedirs(self.folder)
        for name in ("a.ps1", "b.ps1", "c.ps1"):
            with open(os.path.join(self.folder, name), "w", encoding="utf-8", newline="\r\n") as f:
                f.write("#Requires -Version 7.0\n<#\n.SYNOPSIS\nx\n\nTested: see scripts/tested.json\n#>\nGet-MgUser\n")
        self.tested = os.path.join(self.tmp, "tested.json")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rec):
        with open(self.tested, "w", encoding="utf-8") as f:
            json.dump(rec, f)

    def entry(self, name, **kw):
        return {"tested": "2026-11-30", "sha256": build_page.script_hash(os.path.join(self.folder, name)),
                "environment": "dev tenant", **kw}

    def test_the_real_record_is_well_formed(self):
        """Only the owner adds entries (tools/record-test.py); each holds a date, a hash and "dev tenant", nothing else."""
        rec = build_page.load_tested(os.path.join(ROOT, "scripts", "tested.json"), os.path.join(ROOT, "scripts", "scenarios"))
        for name, e in rec.items():
            self.assertEqual(sorted(e), ["environment", "sha256", "tested"], name)
            self.assertEqual(e["environment"], "dev tenant", name)

    def test_hash_ignores_line_endings(self):
        crlf = build_page.script_hash(os.path.join(self.folder, "a.ps1"))
        with open(os.path.join(self.folder, "lf.ps1"), "w", encoding="utf-8", newline="\n") as f:
            f.write("#Requires -Version 7.0\n<#\n.SYNOPSIS\nx\n\nTested: see scripts/tested.json\n#>\nGet-MgUser\n")
        self.assertEqual(crlf, build_page.script_hash(os.path.join(self.folder, "lf.ps1")))

    def test_three_statuses(self):
        changed = self.entry("b.ps1")
        changed["sha256"] = "0" * 64
        self.write({"a.ps1": self.entry("a.ps1"), "b.ps1": changed})
        sc = build_page.load_scripts(self.folder, self.tested)
        self.assertEqual(sc["a"]["status"], "tested")
        self.assertEqual(sc["a"]["testedText"], "30 Nov 2026")
        self.assertEqual(sc["a"]["line"], "Ran end to end in a dev tenant with the read permissions listed. Results may differ in your tenant.")
        self.assertEqual(sc["b"]["status"], "changed")
        self.assertEqual(sc["b"]["line"], "Tested 30 Nov 2026, but the script has changed since. Read it before you run it.")
        self.assertEqual(sc["c"]["status"], "untested")
        self.assertEqual(sc["c"]["line"], "Written from Microsoft Learn but not yet run end to end. Read it before you run it.")
        # the downloaded copy carries the status in its header
        self.assertIn("\nTested: 2026-11-30. Ran end to end in a dev tenant", sc["a"]["text"])
        self.assertIn("\nTested: 2026-11-30, but the script has changed since.", sc["b"]["text"])
        self.assertIn("\nTested: not yet. Written from Microsoft Learn", sc["c"]["text"])
        self.assertNotIn("see scripts/tested.json", sc["a"]["text"])

    def test_build_fails_on_an_invalid_entry(self):
        good = self.entry("a.ps1")
        bad = [
            {"a.ps1": {**good, "tenant": "contoso.onmicrosoft.com"}},     # any other field
            {"a.ps1": {**good, "user": "someone"}},
            {"a.ps1": {k: v for k, v in good.items() if k != "sha256"}},   # a missing field
            {"a.ps1": {**good, "environment": "Contoso production"}},     # free text could name a tenant
            {"a.ps1": {**good, "tested": "30/11/2026"}},
            {"a.ps1": {**good, "tested": "2026-02-30"}},
            {"a.ps1": {**good, "sha256": "ABC"}},
            {"missing.ps1": good},
            {"../a.ps1": good},
            {"a.ps1": "2026-11-30"},
        ]
        for rec in bad:
            self.write(rec)
            with self.assertRaises(build_page.BuildError, msg=json.dumps(rec)):
                build_page.load_scripts(self.folder, self.tested)
        self.write(["a.ps1"])
        with self.assertRaises(build_page.BuildError):
            build_page.load_tested(self.tested)

    def test_build_page_cli_fails_on_an_invalid_entry(self):
        self.write({"a.ps1": {**self.entry("a.ps1"), "tenantId": "x"}})
        with self.assertRaises(SystemExit) as cm:
            build_page.main(["--scripts", self.folder, "--tested", self.tested, "--out", os.path.join(self.tmp, "o", "index.html")])
        self.assertIn("not allowed: tenantId", str(cm.exception))

    def test_record_helper(self):
        spec = importlib.util.spec_from_file_location("record_test", os.path.join(ROOT, "tools", "record-test.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.write({})
        e = mod.record("c", datetime.date(2026, 12, 1), scripts=self.folder, tested=self.tested)
        self.assertEqual(e, {"tested": "2026-12-01", "sha256": build_page.script_hash(os.path.join(self.folder, "c.ps1")),
                             "environment": "dev tenant"})
        self.assertEqual(json.loads(read(self.tested))["c.ps1"], e)
        self.assertEqual(build_page.load_scripts(self.folder, self.tested)["c"]["status"], "tested")
        with self.assertRaises(SystemExit):
            mod.record("nope.ps1", scripts=self.folder, tested=self.tested)

    def test_page_shows_the_status(self):
        for text in ["✓ Tested ", "Changed since last test", "Not yet tested in a tenant", "Not yet tested</span>"]:
            self.assertIn(text, TEMPLATE)
        self.assertIn("${testTag(SCRIPTS[x.id])}", TEMPLATE)   # on each scenario in the list


class Wording(unittest.TestCase):
    def test_tiers_are_named_plainly(self):
        self.assertIn(">Summarised</span>", TEMPLATE)
        self.assertIn(">Explained in depth</span>", TEMPLATE)
        self.assertNotIn(">Generated</span>", TEMPLATE)
        self.assertNotIn(">Curated</span>", TEMPLATE)
        self.assertIn("Beta-only APIs (summarised)", TEMPLATE)
        self.assertIn("explained in depth, the rest summarised from the Graph schema", TEMPLATE)
        # the footer names its unit (APIs, and the v1.0 types they cover) so it can't be read against Coverage's type count
        self.assertIn("${nf(nodes.filter(n => !isGen(n)).length)} APIs${cov && cov.curated != null ? ` (${nf(cov.curated)} v1.0 types)` : ''} explained in depth", TEMPLATE)
        self.assertIn("Summarised from the Graph schema. The path, permissions and schema are generated and checked.", TEMPLATE)
        self.assertIn("and all of them are on the map too", TEMPLATE)
        self.assertIn("Explained in depth: ${nf(curOf(cov))}", TEMPLATE)

    def test_legacy_badge_names_the_old_path(self):
        self.assertNotIn(">Legacy API<", TEMPLATE)
        self.assertIn("'Legacy path in beta'", TEMPLATE)
        sens = next(n for n in GRAPH["nodes"] if n["id"] == "sensitivityLabel")
        self.assertTrue(all(l["path"].startswith("/beta/") for l in sens["legacy"]))


def issue_block():
    return re.search(r"/\* ---- issue links.*?/\* ---- end issue links ---- \*/", TEMPLATE, re.S).group(0)


def form(name):
    return read(".github", "ISSUE_TEMPLATE", name)


class Feedback(unittest.TestCase):
    def test_issue_forms(self):
        cfg = form("config.yml")
        self.assertIn("blank_issues_enabled: false", cfg)
        self.assertIn(f"url: {REPO}/discussions", cfg)
        rp = form("report-problem.yml")
        self.assertIn("name: Report something wrong", rp)
        self.assertIn('labels: ["data-fix"]', rp)
        for fid, label in [("item", "API or scenario step"), ("kind", "What's wrong?"), ("correct", "What should it say?"),
                           ("source", "Source"), ("privacy", "Privacy")]:
            self.assertRegex(rp, rf"id: {fid}\n\s+attributes:\n\s+label: {re.escape(label)}\n")
        self.assertIn("- Permission\n        - Path\n        - Licence\n        - Limit or gotcha\n        - Script\n        - Something else", rp)
        ss = form("suggest-scenario.yml")
        self.assertIn("name: Suggest a scenario", ss)
        self.assertIn('labels: ["new-scenario"]', ss)
        for text in (rp, ss):
            self.assertIn("- label: I've removed tenant names, user names, IDs and tokens from anything I've pasted.\n          required: true", text)
            self.assertTrue(text.startswith("name: ") and "\ndescription: " in text and "\nbody:\n" in text)

    def test_about_links(self):
        for href in (f"{REPO}/issues/new?template=report-problem.yml", f"{REPO}/issues/new?template=suggest-scenario.yml", f"{REPO}/discussions"):
            self.assertIn(f'href="{href}"', TEMPLATE)
        self.assertIn("Free and community-built. An independent community project, not affiliated with or endorsed by Microsoft.", TEMPLATE)

    def test_links_carry_only_static_identifiers(self):
        block = issue_block()
        self.assertNotIn("MGCLive", block)
        self.assertNotIn("location", block)
        self.assertNotRegex(TEMPLATE, r"issueLink\([^)]*(LIVE|R\.|result|input)")

    @unittest.skipUnless(NODE, "Node.js is not installed")
    def test_every_prefilled_link_decodes_to_the_right_form_and_values(self):
        cases = []
        for n in GRAPH["nodes"]:
            path = ("POST " if n.get("pathMethod") == "POST" else "") + (n.get("path") or "") if n.get("tier") == "generated" else n.get("path")
            cases.append({"kind": "api", "label": n["label"], "path": path})
        nodes = {n["id"]: n for n in GRAPH["nodes"]}
        for s in GRAPH["scenarios"]:
            groups = []
            for st in s["steps"]:
                if st.get("or") and groups:
                    groups[-1].append(st)
                else:
                    groups.append([st])
            for i, g in enumerate(groups, 1):
                for st in g:
                    n = nodes[st["node"]]
                    cases.append({"kind": "step", "scenario": s["label"], "num": i, "label": n["label"], "path": st.get("call") or n.get("path")})
        js = (issue_block() + "\nlet input='';process.stdin.on('data',d=>input+=d).on('end',()=>{"
              "const cs=JSON.parse(input);process.stdout.write(JSON.stringify(cs.map(c=>c.kind==='api'?"
              "issueLink(apiItem(c.label,c.path)):issueLink(stepItem(c.scenario,c.num,c.label,c.path)))));});")
        p = subprocess.run([NODE, "-e", js], input=json.dumps(cases), capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        urls = json.loads(p.stdout)
        self.assertEqual(len(urls), len(cases))
        first = lambda x: str(x or "").split("·")[0].strip()
        for c, u in zip(cases, urls):
            api = c["label"] + (" · " + first(c["path"]) if first(c["path"]) else "")
            want = api if c["kind"] == "api" else f"{c['scenario']} · Step {c['num']}: {api}"
            want = want[:240]
            parts = urlsplit(u)
            self.assertEqual((parts.scheme, parts.netloc, parts.path), ("https", "github.com", "/ThatM365Guy/M365-Graph-Cartographer/issues/new"), u)
            self.assertNotIn(" ", u)
            q = parse_qs(parts.query, keep_blank_values=True)
            self.assertEqual(sorted(q), ["item", "template", "title"], u)
            self.assertEqual(q["template"], ["report-problem.yml"])
            self.assertEqual(q["title"], [want])
            self.assertEqual(q["item"], [want])
        sens = urls[[c.get("label") for c in cases].index("Sensitivity label")]
        self.assertEqual(parse_qs(urlsplit(sens).query)["item"], ["Sensitivity label · GET /security/dataSecurityAndGovernance/sensitivityLabels"])

    def test_readme_sections(self):
        md = read("README.md")
        for h in ("## How to use it in three steps", "## Free forever, community-built", "## How to contribute"):
            self.assertIn(h, md)
        for step in ("Start with a job", "Walk the route", "Try it safely"):
            self.assertIn(step, md)


if __name__ == "__main__":
    unittest.main()
