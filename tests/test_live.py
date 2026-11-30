"""Phase 8: the live read-only runner (web/live, the `live` blocks in data/curated.json, data/samples, the page's
Content Security Policy and auth.html).

The guard and runner tests run the page's own JavaScript under Node (tests/live_harness.js) and are skipped when
Node isn't installed (GitHub's ubuntu-latest runners have it). Everything else is plain Python. The guard tests
loop over every `live` block, so a scenario added to the runner is tested without new tests."""
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scanner"))
import build_page  # noqa: E402

with open(os.path.join(ROOT, "data", "curated.json"), encoding="utf-8") as f:
    CURATED = json.load(f)
ALLOW = build_page.load_allowlist()
GRAPH = "https://graph.microsoft.com"
NODE = shutil.which("node")
PILOT = "copilot-oversharing"


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def live_scenarios():
    return [s for s in CURATED["scenarios"] if any("live" in st for st in s["steps"])]


def harness(tasks):
    p = subprocess.run([NODE, os.path.join(ROOT, "tests", "live_harness.js")], input=json.dumps({"allow": ALLOW, "tasks": tasks}),
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    if p.returncode:
        raise AssertionError(p.stderr)
    return json.loads(p.stdout)


def samples(sid):
    return build_page.load_samples({"scenarios": CURATED["scenarios"], "liveScenarios": [sid]})[sid]


@unittest.skipUnless(NODE, "Node.js is not installed")
class Guard(unittest.TestCase):
    """The read-only guard (web/live/guard.js): every rule, including writes hidden inside a batch."""
    def check(self, reqs):
        return harness([{"kind": "guard", "req": r} for r in reqs])

    def assertAllowed(self, *reqs):
        for r, v in zip(reqs, self.check(list(reqs))):
            self.assertTrue(v["ok"], f"{r} was refused: {v.get('reason')}")

    def assertRefused(self, *reqs):
        for r, v in zip(reqs, self.check(list(reqs))):
            self.assertFalse(v["ok"], f"{r} was allowed")
            self.assertTrue(v["reason"].strip(), r)

    @staticmethod
    def get(url, scopes=("Sites.Read.All",), **kw):
        return {"method": "GET", "url": url, "scopes": list(scopes), **kw}

    @staticmethod
    def batch(requests, url=GRAPH + "/v1.0/$batch", scopes=("Files.Read.All",)):
        return {"method": "POST", "url": url, "scopes": list(scopes), "body": {"requests": requests}}

    def test_graph_v1_and_beta_only(self):
        self.assertAllowed(self.get(GRAPH + "/v1.0/sites?search=*"), self.get(GRAPH + "/beta/sites/root"))
        self.assertRefused(
            self.get("http://graph.microsoft.com/v1.0/sites"),                  # not https
            self.get("https://graph.microsoft.com.evil.example/v1.0/sites"),    # look-alike host
            self.get("https://evil.example/v1.0/sites"),
            self.get("https://user:pw@graph.microsoft.com/v1.0/sites"),         # credentials in the address
            self.get("https://graph.microsoft.com:8443/v1.0/sites"),            # another port
            self.get(GRAPH + "/v2.0/sites"), self.get(GRAPH + "/sites"), self.get(GRAPH + "/v1.0/"),
            self.get(GRAPH + "/v1.0/../v2.0/sites"),                             # .. resolved before the check
            self.get(GRAPH + "/v1.0/%2e%2e/v2.0/sites"),
            self.get("graph.microsoft.com/v1.0/sites"), self.get("javascript:alert(1)"),
        )

    def test_methods(self):
        for m in ("POST", "PATCH", "PUT", "DELETE", "HEAD", "OPTIONS"):
            self.assertRefused({"method": m, "url": GRAPH + "/v1.0/me/messages", "scopes": ["Mail.Read"]})
        self.assertRefused({"method": "get", "url": GRAPH + "/v1.0/sites", "scopes": ["Sites.Read.All"]},   # exact capitals
                           {"method": "POST", "url": GRAPH + "/v1.0/me/sendMail", "scopes": ["Mail.Read"], "body": {}},
                           self.get(GRAPH + "/v1.0/sites", body={"a": 1}))                          # GET with a body

    def test_read_only_posts_come_from_the_shared_allow_list(self):
        self.assertAllowed(
            {"method": "POST", "url": GRAPH + "/v1.0/search/query", "scopes": ["Files.Read.All"], "body": {"requests": []}},
            {"method": "POST", "url": GRAPH + "/v1.0/drives/b!x/items/01AB/extractSensitivityLabels", "scopes": ["Files.Read.All"]},
            {"method": "POST", "url": GRAPH + "/beta/security/runHuntingQuery", "scopes": ["ThreatHunting.Read.All"], "body": {}})
        self.assertRefused(
            {"method": "POST", "url": GRAPH + "/v1.0/search/query/extra", "scopes": ["Files.Read.All"]},
            {"method": "POST", "url": GRAPH + "/v1.0/drives/b!x/items/01AB/assignSensitivityLabel", "scopes": ["Files.Read.All"]},
            {"method": "POST", "url": GRAPH + "/v1.0/drives/b!x/extractSensitivityLabels", "scopes": ["Files.Read.All"]})
        # one source: take search/query off the list and the guard refuses it
        trimmed = copy.deepcopy(ALLOW)
        trimmed["uris"] = {k: v for k, v in trimmed["uris"].items() if "search/query" not in v["call"]}
        v = harness([{"kind": "guard", "allow": trimmed, "req": {"method": "POST", "url": GRAPH + "/v1.0/search/query", "scopes": ["Files.Read.All"]}}])[0]
        self.assertFalse(v["ok"])
        # every POST on the scripts' list is a POST the browser allows, unless it is marked for the scripts only
        for entry in ALLOW["uris"].values():
            m, path = entry["call"].split(" ", 1)
            self.assertEqual(m, "POST")
            v = self.check([{"method": "POST", "url": GRAPH + "/v1.0" + path.replace("{id}", "x"), "scopes": ["Files.Read.All"]}])[0]
            self.assertEqual(v["ok"], entry.get("runner") is not False, entry["call"])

    def test_posts_that_create_something_are_for_the_scripts_only(self):
        """The audit log search creates a search, so the page never sends it; the build check agrees with the guard."""
        audit = ALLOW["uris"]["/security/auditLog/queries"]
        self.assertIs(audit.get("runner"), False)
        self.assertRefused({"method": "POST", "url": GRAPH + "/v1.0/security/auditLog/queries", "scopes": ["AuditLogsQuery-Entra.Read.All"], "body": {}})
        self.assertFalse(any(p.match("/security/auditLog/queries") for p in build_page.post_patterns(ALLOW)))
        self.assertTrue(any(p.match("/search/query") for p in build_page.post_patterns(ALLOW)))

    def test_batch_only_when_every_request_inside_is_a_get(self):
        ok = {"id": "1", "method": "GET", "url": "/sites/x/drive"}
        self.assertAllowed(self.batch([ok, {"id": "2", "method": "GET", "url": "/drives/d/root/permissions"}]),
                           self.batch([ok], url=GRAPH + "/beta/$batch"),
                           self.batch([{"id": str(i), "method": "GET", "url": "/sites"} for i in range(20)]),
                           self.batch([{**ok, "headers": {"ConsistencyLevel": "eventual"}}]))
        self.assertRefused(
            self.batch([ok, {"id": "2", "method": "PATCH", "url": "/me", "body": {"x": 1}, "headers": {"Content-Type": "application/json"}}]),
            self.batch([ok, {"id": "2", "method": "DELETE", "url": "/drives/d/items/i"}]),
            self.batch([ok, {"id": "2", "method": "POST", "url": "/search/query", "body": {}}]),   # even an allowed POST
            self.batch([{"id": "1", "method": "get", "url": "/sites"}]),
            self.batch([{"id": "1", "method": "GET", "url": "/sites", "body": {"x": 1}}]),
            self.batch([{"id": "1", "method": "GET", "url": "/$batch"}]),                          # nested batch
            self.batch([{"id": "1", "method": "GET", "url": "https://evil.example/x"}]),
            self.batch([{"id": "1", "method": "GET", "url": "//evil.example/x"}]),
            self.batch([{"id": "1", "method": "GET", "url": "sites"}]),
            self.batch([{"id": "1", "method": "GET", "url": "/../v2.0/sites"}]),
            self.batch([{"id": "1", "method": "GET", "url": "/sites", "headers": {"Authorization": "Bearer x"}}]),
            self.batch([ok, {"id": "1", "method": "GET", "url": "/sites"}]),                       # duplicate id
            self.batch([{"id": str(i), "method": "GET", "url": "/sites"} for i in range(21)]),
            self.batch([]),
            {**self.batch([ok]), "body": {"requests": [ok], "extra": 1}},
            {**self.batch([ok]), "body": "not json"},
            {**self.batch([ok]), "body": json.dumps({"requests": [ok]})},                          # a string, not an object
            {**self.batch([ok]), "url": GRAPH + "/v1.0/$batch?x=1"},
            self.get(GRAPH + "/v1.0/$batch"),
            # fields Graph might read case-insensitively, or that the guard doesn't know
            self.batch([{**ok, "Method": "DELETE"}]), self.batch([{**ok, "Body": {"x": 1}}]), self.batch([{**ok, "URL": "/me"}]),
            self.batch([{**ok, "headers": {"X-HTTP-Method-Override": "DELETE"}}]),
            # inner addresses are resolved by Graph, so they are checked as written
            self.batch([{"id": "1", "method": "GET", "url": "/sites/../drive"}]),
            self.batch([{"id": "1", "method": "GET", "url": "/sites/%2e%2e/drive"}]),
            self.batch([{"id": "1", "method": "GET", "url": "/sites/a%2Fb"}]),
            self.batch([{"id": "1", "method": "GET", "url": "/sites/x y"}]))
        # an encoded slash in a query value (a filled-in web address) is fine; in the path it is not
        self.assertAllowed(self.batch([{"id": "1", "method": "GET", "url": "/sites?$filter=webUrl%20eq%20'https%3A%2F%2Fx.example%2Fsites%2Fa'"}]))

    def test_allow_list_placeholders_are_plain_segments(self):
        url = GRAPH + "/v1.0/drives/{d}/items/{i}/extractSensitivityLabels"
        self.assertAllowed({"method": "POST", "url": url.format(d="b!AbC-1_2.x~", i="01ABC"), "scopes": ["Files.Read.All"]})
        for d in ("a%2F..%2F..%2Fme%2FsendMail", "a;b", "a:b", "a%5Cb"):
            self.assertRefused({"method": "POST", "url": url.replace("{d}", d).replace("{i}", "01ABC"), "scopes": ["Files.Read.All"]})

    def test_bodies_are_absent_or_objects(self):
        self.assertRefused(self.get(GRAPH + "/v1.0/sites", body=None), self.get(GRAPH + "/v1.0/sites", body=""),
                           {"method": "POST", "url": GRAPH + "/v1.0/search/query", "scopes": ["Files.Read.All"], "body": "{}"},
                           {"method": "POST", "url": GRAPH + "/v1.0/search/query", "scopes": ["Files.Read.All"], "body": []})

    def test_scopes_must_end_read_or_read_all(self):
        self.assertAllowed(self.get(GRAPH + "/v1.0/me", scopes=["User.Read"]),
                           self.get(GRAPH + "/v1.0/me", scopes=["AuditLogsQuery-Entra.Read.All", "Reports.Read.All"]),
                           # read-only names that merely contain "Manage": whole words only count as writes
                           self.get(GRAPH + "/v1.0/me", scopes=["RecordsManagement.Read.All", "EntitlementManagement.Read.All",
                                                                "DeviceManagementManagedDevices.Read.All", "ManagedTenants.Read.All"]))
        self.assertEqual(harness([{"kind": "writeScopes", "scopes": ["RecordsManagement.Read.All", "Sites.Manage.Read.All"]}])[0],
                         ["Sites.Manage.Read.All"])
        for bad in (["Files.ReadWrite.All"], ["Mail.Send"], ["Sites.Read.All", "Sites.FullControl.All"], ["Files.Read.All.Evil"],
                    ["Mail.ReadWrite.Read"], ["Mail-ReadWrite.Read"], ["Sites.Manage.Read.All"],
                    ["https://graph.microsoft.com/Files.Read.All"], ["Read"], [""], [], None, ["User.Read "]):
            self.assertRefused(self.get(GRAPH + "/v1.0/me", scopes=bad or []) if bad is not None else
                               {"method": "GET", "url": GRAPH + "/v1.0/me"})

    def test_every_live_block_passes_the_guard(self):
        results = harness([{"kind": "liveBlocks", "scenarios": live_scenarios()}])[0]
        self.assertTrue(results)
        for r in results:
            self.assertTrue(r["verdict"]["ok"], f"{r['where']}: {r['verdict'].get('reason')}")


@unittest.skipUnless(NODE, "Node.js is not installed")
class Runner(unittest.TestCase):
    """The engine (web/live/runner.js) on the sample data and on made-up answers."""
    @classmethod
    def setUpClass(cls):
        cls.runs = {s["id"]: harness([{"kind": "runSamples", "scenario": s, "samples": samples(s["id"])}])[0]
                    for s in live_scenarios() if s["id"] in CURATED.get("liveScenarios", [])}

    def test_every_live_scenario_runs_on_its_samples_without_a_refusal(self):
        for sid, steps in self.runs.items():
            for i, st in enumerate(steps, 1):
                if st is None:
                    continue
                self.assertIsNone(st["refused"], f"{sid} step {i}")
                self.assertGreater(st["rows"], 0, f"{sid} step {i} returned no rows on its sample data")
                self.assertNotIn(404, st["statuses"], f"{sid} step {i} asked for something its sample file doesn't answer")
                self.assertTrue(all(404 not in x for x in st["inner"]), f"{sid} step {i}: a batched request has no sample answer")

    def test_pilot_sample_run(self):
        s1, s2, s3, s4, s5 = self.runs[PILOT]
        self.assertEqual(s1["statuses"], [200, 200])                       # two pages, through @odata.nextLink
        self.assertEqual(s1["counts"], {"Sites found": 9})
        self.assertIn(429, sum(s2["inner"], []))                           # the throttled answer was retried
        self.assertEqual(s2["counts"], {"Files and folders checked": 12, "Permissions read": 40, "Broad permissions": 7,
                                        "Anyone links": 2, "Organisation links": 3, "Sites with a broad permission": 7})
        self.assertEqual(s2["read"], 41)   # 40 permissions + the IT Ops folder with none returned (keepEmpty): all feed counts and ticks...
        self.assertEqual(s2["rows"], 7)                                    # ...and only the broad ones are shown
        self.assertEqual(s3["counts"]["Files found"], 16)
        self.assertEqual(s4["counts"], {"Files checked": 11, "With a label": 6, "Without a label": 5, "Skipped": 3})
        self.assertEqual(len(s4["errors"]), 2)                              # the locked file and the PDF, in plain words
        self.assertIn("locked", s4["errors"][0])
        self.assertEqual(len(s4["statuses"]), 14)                           # the label list once, then 16 files less 3 skipped
        self.assertEqual(s5["counts"]["Users in the report"], 6)

    def test_step2_ticks_sites_by_the_broad_permission_rule(self):
        """Legal has no sharing links; one file is shared directly with Everyone except external users (loginName
        spo-grid-all-users). All Company's grant has only a display name, so the fallback finds it."""
        s2 = self.runs[PILOT][1]
        cols = [c["label"] for c in next(s for s in live_scenarios() if s["id"] == PILOT)["steps"][1]["live"]["columns"]]
        rows = [dict(zip(cols, c)) for c in s2["cells"]]
        legal = [r for r in rows if r["Site"].endswith("/sites/legal")]
        self.assertEqual([(r["Item"], r["Reason"], r["Granted to"], r["Sharing link"]) for r in legal],
                         [("Contract playbook.docx", "Everyone except external users", "Everyone except external users", "none")])
        allco = [r["Reason"] for r in rows if r["Site"].endswith("/sites/all-company")]
        self.assertEqual(allco, ["Everyone except external users (display name only, no loginName)"])
        self.assertTrue(all(r["Reason"] for r in rows), "only broad rows are shown")
        ticked = {c["label"].rsplit("/", 1)[1] for c in s2["carry"] if c["tick"]}
        self.assertEqual(ticked, {"finance", "hr-hub", "project-larch", "all-company", "sales-emea", "board", "legal"})
        self.assertEqual({c["label"].rsplit("/", 1)[1] for c in s2["carry"] if not c["tick"]}, {"it-ops", "marketing"})
        self.assertIn("Reason", s2["csv"].splitlines()[0])

    def test_step3_search_results_are_cleaned(self):
        s3 = self.runs[PILOT][2]
        cols = [c["label"] for c in next(s for s in live_scenarios() if s["id"] == PILOT)["steps"][2]["live"]["columns"]]
        rows = [dict(zip(cols, c)) for c in s3["cells"]]
        addresses = [r["Address"] for r in rows]
        self.assertEqual(len(addresses), len(set(addresses)), "a file search returns twice is shown once")
        budget = next(r for r in rows if r["File"].startswith("FY27 budget"))
        self.assertEqual(budget["Summary"], "Confidential: FY27 budget by cost centre headcount and confidential salary lines")
        self.assertEqual(budget["Site"], "https://hollowbrook.sharepoint.example/sites/finance")
        self.assertNotRegex(s3["csv"], r"<c0>|</c0>|<ddd/>")

    def pilot_step(self, n):
        return copy.deepcopy(next(s for s in live_scenarios() if s["id"] == PILOT)["steps"][n - 1]["live"])

    def test_step4_reads_labels_and_skips_what_cant_carry_one(self):
        """Step 4 on its samples: the labels come from {labels: [...]} at the top level; the CSV file, the folder and the
        PNG are rows that say why they were skipped, with no request; a failed read leaves Label and Label ID blank."""
        s4 = self.runs[PILOT][3]
        cols = [c["label"] for c in self.pilot_step(4)["columns"]]
        rows = {r["File"]: r for r in (dict(zip(cols, c)) for c in s4["cells"])}
        board = [f for f in rows if "/sites/board/" in rows[f]["Address"]]   # in the order step 3 found them
        self.assertEqual(board, ["Board minutes - October (confidential).docx", "Director expenses - confidential.xlsx",
                                 "Board attendance (confidential).csv", "Confidential board papers",
                                 "Org chart - confidential.png", "Strategy review 2027 - confidential.pdf"])
        self.assertEqual(rows["Board minutes - October (confidential).docx"]["Label ID"], "c0a8f1e2-0000-4000-8000-00000000c0f1")
        self.assertEqual(rows["Director expenses - confidential.xlsx"]["Label"], "no label")
        self.assertEqual(rows["Board attendance (confidential).csv"]["Why not read"], "Skipped: this file type can’t carry a sensitivity label")
        self.assertEqual(rows["Org chart - confidential.png"]["Why not read"], "Skipped: this file type can’t carry a sensitivity label")
        self.assertEqual(rows["Confidential board papers"]["Why not read"], "Skipped: folder")
        for skipped in ("Board attendance (confidential).csv", "Org chart - confidential.png", "Confidential board papers"):
            self.assertEqual((rows[skipped]["Label"], rows[skipped]["Label ID"]), ("", ""), skipped)
        pdf = rows["Strategy review 2027 - confidential.pdf"]
        self.assertEqual((pdf["Label"], pdf["Label ID"]), ("", ""))           # a problem is not "no label"
        self.assertIn("Label support for PDF and MP4 files is switched on separately", pdf["Why not read"])
        locked = rows["Disciplinary case notes.docx"]
        self.assertEqual((locked["Label"], locked["Label ID"], locked["How it was applied"]), ("", "", ""))
        self.assertIn("locked", locked["Why not read"])

    def test_step4_shows_label_names(self):
        """Names from the tenant's label list (a parent with two sublabels in the samples): "Parent / Label", the ID kept
        beside it, and an ID the list doesn't have shown as unknown."""
        s4 = self.runs[PILOT][3]
        cols = [c["label"] for c in self.pilot_step(4)["columns"]]
        self.assertEqual(cols[2:4], ["Label", "Label ID"])
        rows = {r["File"]: r for r in (dict(zip(cols, c)) for c in s4["cells"])}
        fy = rows["FY27 budget - confidential.xlsx"]
        self.assertEqual((fy["Label"], fy["Label ID"]), ("Confidential / Finance", "c0a8f1e2-0000-4000-8000-00000000c0f1"))
        self.assertEqual(rows["Salary bands 2026 - confidential.xlsx"]["Label"], "Confidential / HR")
        self.assertEqual(rows["Confidential pricing - EMEA.xlsx"]["Label"], "Unknown label (c0a8f1e2-0000-4000-8000-0000000009e1)")
        self.assertEqual((rows["Supplier bank details.xlsx"]["Label"], rows["Supplier bank details.xlsx"]["Label ID"]), ("no label", ""))
        self.assertEqual(rows["Disciplinary case notes.docx"]["Label"], "")       # locked: no data, so nothing to name
        header = s4["csv"].lstrip("﻿").split("\r\n")[0]
        self.assertIn("Label,Label ID", header)                                  # the export keeps both

    def test_label_list_is_read_once_with_paging_and_can_fail(self):
        live = self.pilot_step(4)
        carried = [{"key": k, "value": {"id": k, "name": k + ".docx", "parentReference": {"driveId": "d"}}} for k in ("f1", "f2", "f3")]
        lab = {"labels": [{"sensitivityLabelId": "B2"}]}
        files = [{"has": "/items/", "status": 200, "body": lab}]
        paged = harness([{"kind": "runWith", "live": live, "carried": carried, "answers": [
            {"has": "skiptoken=2", "status": 200, "body": {"value": [{"id": "b2", "displayName": "Second page"}]}},
            {"has": "/sensitivityLabels", "status": 200, "body": {"value": [{"id": "a1", "name": "First"}],
                                                                  "@odata.nextLink": GRAPH + "/v1.0/security/dataSecurityAndGovernance/sensitivityLabels?$skiptoken=2"}},
            *files]}])[0]
        self.assertEqual(sum("/sensitivityLabels" in u for u in paged["sent"]), 2)   # one list, two pages, not one per file
        self.assertEqual([c[2] for c in paged["cells"]], ["Second page"] * 3)
        self.assertEqual(paged["notices"], [])
        for answer in ({"has": "/sensitivityLabels", "status": 403, "body": {"error": {"code": "Forbidden", "message": "no"}}},
                       {"has": "/sensitivityLabels", "throws": "Your organisation needs an admin to approve this permission"}):
            r = harness([{"kind": "runWith", "live": live, "carried": carried, "answers": [answer, *files]}])[0]
            self.assertIsNone(r["refused"])
            self.assertEqual(r["read"], 3, "the step still runs without the label list")
            self.assertEqual([(c[2], c[3]) for c in r["cells"]], [("Name not read", "B2")] * 3)   # the IDs are shown
            self.assertEqual(len(r["notices"]), 1)
            self.assertIn("An admin needs to approve SensitivityLabel.Read", r["notices"][0])
            self.assertEqual(r["problems"], 0)
        other = harness([{"kind": "runWith", "live": live, "carried": carried, "answers": [
            {"has": "/sensitivityLabels", "status": 503, "body": {}}, *files]}])[0]
        self.assertTrue(other["notices"][0].startswith("Label names aren't shown, only their IDs. Microsoft Graph is busy"), other["notices"])

    def test_label_names_match_the_fixture(self):
        sys.path.insert(0, os.path.dirname(__file__))
        from test_scripts import LABEL_LIST_FIXTURE   # noqa: E402
        with open(LABEL_LIST_FIXTURE, encoding="utf-8") as f:
            fx = json.load(f)
        got = harness([{"kind": "labelNames", "list": fx["value"], "expected": fx["expected"]}])[0]
        self.assertEqual(dict(zip(fx["expected"], got)), fx["expected"])
        two = harness([{"kind": "rules", "rule": "labelNames", "values": [None]}])[0]   # one argument: no labels
        self.assertEqual(two, [""])

    def test_label_permission_is_optional_and_read_only(self):
        r = harness([{"kind": "scopes", "live": self.pilot_step(4)}])[0]
        self.assertEqual((r["required"], r["optional"], r["check"]), (["Files.Read.All"], ["SensitivityLabel.Read"], ""))
        ui = read("web", "live", "ui.js")
        self.assertIn("const need = MGCRunner.requiredScopes(lv);", ui)          # the consent pop-up asks only for what is required
        self.assertIn("pca.acquireTokenPopup({scopes: need,", ui)
        self.assertIn("if (!MGCRunner.requiredScopes(lv).every(x => AUTH.granted.has(x)))", ui)
        self.assertIn("SensitivityLabel.Read", read("docs", "live-runner.md"))

    def test_label_answer_shapes(self):
        """labels at the top level (what Graph sends); value.labels (Learn's example) only when labels is missing."""
        a, b = {"sensitivityLabelId": "a"}, {"sensitivityLabelId": "b"}
        got = harness([{"kind": "rules", "rule": "sensitivityLabels",
                        "values": [{"labels": [a]}, {"value": {"labels": [b]}}, {"labels": [], "value": {"labels": [b]}}, {"labels": None, "value": {"labels": [b]}}, {}, None, "x"]}])[0]
        self.assertEqual(got, [[a], [b], [], [b], [], [], []])
        live = self.pilot_step(4)
        carried = [{"key": k, "value": {"id": k, "name": k + ".docx", "parentReference": {"driveId": "d"}}} for k in ("top", "wrapped", "none")]
        r = harness([{"kind": "runWith", "live": live, "carried": carried, "answers": [
            {"has": "/items/top/", "status": 200, "body": {"labels": [a]}},
            {"has": "/items/wrapped/", "status": 200, "body": {"value": {"@odata.type": "#microsoft.graph.extractSensitivityLabelsResult", "labels": [b]}}},
            {"has": "/items/none/", "status": 200, "body": {"labels": []}}]}])[0]
        self.assertEqual([c[3] for c in r["cells"]], ["a", "b", ""])                    # Label ID
        self.assertEqual(r["counts"], {"Files checked": 3, "With a label": 2, "Without a label": 1, "Skipped": 0})

    def test_step4_skips_before_sending_and_explains_415(self):
        live = self.pilot_step(4)
        names = ["a.docx", "b.csv", "c.pdf", "d.mp4", "e.pptx", "Folder", "f.png"]
        carried = [{"key": n, "value": {"id": "i%d" % k, "name": n, "parentReference": {"driveId": "d"}}} for k, n in enumerate(names)]
        r = harness([{"kind": "runWith", "live": live, "carried": carried, "answers": [
            {"has": "/items/i0/", "status": 200, "body": {"labels": []}},
            {"has": "/items/i4/", "status": 415, "body": {"error": {"code": "unsupportedMediaType", "message": "x"}}},
            {"has": "/extractSensitivityLabels", "status": 415, "body": {"error": {"code": "unsupportedMediaType", "message": "x"}}}]}])[0]
        self.assertEqual(sorted(u.split("/items/")[1].split("/")[0] for u in r["sent"] if "/items/" in u), ["i0", "i2", "i3", "i4"])
        self.assertEqual((r["skipped"], r["problems"], r["read"]), (3, 3, 1))
        self.assertEqual([c[0] for c in r["cells"]], names)                 # rows stay in the ticked order, skipped ones too
        why = {c[0]: c[5] for c in r["cells"]}
        self.assertIn("may be switched off in this tenant", why["c.pdf"])
        self.assertIn("may be switched off in this tenant", why["d.mp4"])
        self.assertNotIn("switched off", why["e.pptx"])
        self.assertTrue(why["e.pptx"].startswith("Microsoft Graph says it can't read labels on this file type."))
        self.assertEqual((why["Folder"], why["f.png"]), ("Skipped: folder", "Skipped: this file type can’t carry a sensitivity label"))
        self.assertEqual(r["counts"]["Skipped"], 3)

    def test_label_file_check_matches_the_fixture(self):
        """The runner's labelSkipReason and fileExtension give what Get-LabelSkipReason and Get-FileExtension give in
        the scripts (tests/test_scripts.py), on the same items, with the same list of file types."""
        sys.path.insert(0, os.path.dirname(__file__))
        from test_scripts import LABEL_FIXTURE, LABEL_FILE_TYPES   # noqa: E402
        with open(LABEL_FIXTURE, encoding="utf-8") as f:
            items = json.load(f)["items"]
        reasons, exts, types = harness([{"kind": "rules", "rule": "labelSkipReason", "values": [x["item"] for x in items]},
                                        {"kind": "rules", "rule": "fileExtension", "values": [x["item"] for x in items]},
                                        {"kind": "labelTypes"}])
        for x, why, ext in zip(items, reasons, exts):
            self.assertEqual(why or None, x["expected"], x["id"])
            self.assertEqual(ext, x["ext"], x["id"])
        self.assertEqual(types, LABEL_FILE_TYPES)

    def test_every_failed_item_counts_as_a_problem(self):
        """Two sites with no default library: one message (listed once), two problems, and the 404 says so plainly."""
        live = self.pilot_step(2)
        carried = [{"key": k, "value": {"id": k, "webUrl": "https://t.example/sites/" + k}} for k in ("a", "b", "c")]
        r = harness([{"kind": "runWith", "live": live, "carried": carried, "answers": [
            {"has": "/sites/c/drive", "status": 200, "body": {"id": "dc"}},
            {"has": "/drives/dc/root/children", "status": 200, "body": {"value": []}}]}])[0]
        self.assertEqual(len(r["errors"]), 1)
        self.assertEqual(r["problems"], 2)
        self.assertTrue(r["errors"][0].startswith("No default document library"), r["errors"][0])
        self.assertNotIn("deleted", r["errors"][0])
        self.assertEqual(len(r["cells"]), 2)                                 # the two failed sites are rows
        ui = read("web", "live", "ui.js")
        self.assertNotIn("problem(s)", ui)
        self.assertIn("res.problems", ui)

    def test_a_redirect_is_explained_not_followed(self):
        """In a tenant run on 30 Nov 2026 the v1.0 Copilot usage report answered with a redirect. The page never follows
        one: liveSend() passes it on as 302 with no body, and step 5 says what to do instead. Step 5 reads the beta report."""
        live = self.pilot_step(5)
        self.assertTrue(live["calls"][0]["url"].startswith("/beta/copilot/reports/"))
        r = harness([{"kind": "runWith", "live": live, "answers": [{"has": "/copilot/reports/", "status": 302, "body": None}]}])[0]
        self.assertEqual(r["problems"], 1)
        self.assertTrue(r["errors"][0].startswith("Microsoft Graph sent this report as a download from another address"), r["errors"][0])
        self.assertIn("script", r["errors"][0])
        ui = read("web", "live", "ui.js")
        self.assertIn("if (res.type === 'opaqueredirect') return {status: 302,", ui)
        self.assertIn("redirect: 'manual'", ui)   # still never followed
        # the beta report answered 200 with {"value": []} in the dev tenant (no Copilot licences): the step says why
        r = harness([{"kind": "runWith", "live": live, "answers": [{"has": "/copilot/reports/", "status": 200, "body": {"value": []}}]}])[0]
        self.assertEqual((r["cells"], r["problems"]), ([], 0))
        self.assertIn("Copilot licence", live["show"]["empty"])
        cols = [c["label"] for c in live["columns"]]
        users = [dict(zip(cols, c)) for c in self.runs[PILOT][4]["cells"]]
        self.assertEqual(next(u for u in users if u["Name"] == "Priya Sample")["Word"], "2026-11-26")
        self.assertEqual(next(u for u in users if u["Name"] == "Alex Placeholder")["Last activity"], "none")

    def test_a_calls_own_note_wins_and_notes_can_depend_on_the_item(self):
        live = {"scopes": ["Files.Read.All"], "from": {"carry": "files", "as": "file"},
                "derive": [{"as": "ext", "rule": "fileExtension", "from": "file", "before": True}],
                "notes": {"404": "Step words.", "415": [{"when": {"field": "ext", "is": ["pdf"]}, "text": "PDF words."}, {"text": "Other words."}]},
                "calls": [{"method": "GET", "url": "/v1.0/drives/d/items/{file.id}", "as": "x", "notes": {"404": "Call words."}}],
                "columns": [{"label": "P", "from": "_error", "error": True}]}
        carried = [{"key": k, "value": {"id": k, "name": n}} for k, n in (("a", "a.pdf"), ("b", "b.docx"), ("c", "c.docx"))]
        r = harness([{"kind": "runWith", "live": live, "carried": carried, "answers": [
            {"has": "/items/a", "status": 415, "body": {}}, {"has": "/items/b", "status": 415, "body": {}}]}])[0]
        self.assertEqual([c[0] for c in r["cells"]], ["PDF words.", "Other words.", "Call words. Graph said: itemNotFound: none"])

    def test_broad_permission_rule_matches_the_script(self):
        """The runner's broadPermission and grantedTo give what Test-BroadPermission and Get-GrantedTo give in the
        scripts, on the same saved permissions response (tests/fixtures/permissions-broad.json)."""
        sys.path.insert(0, os.path.dirname(__file__))
        import test_scripts   # noqa: E402  (the script-side expectations, so both sides are held to one list)
        with open(test_scripts.PERMISSIONS_FIXTURE, encoding="utf-8") as f:
            perms = json.load(f)["value"]
        reasons, names = harness([{"kind": "rules", "rule": "broadPermission", "values": perms},
                                  {"kind": "rules", "rule": "grantedTo", "values": perms}])
        self.assertEqual({p["id"]: (r or None) for p, r in zip(perms, reasons)}, test_scripts.BROAD_EXPECTED)
        got = dict(zip((p["id"] for p in perms), names))
        self.assertEqual(got["eeeu-grant"], "Everyone except external users")
        self.assertEqual(got["existing-access-link"], "Ada Example")
        self.assertEqual(got["anyone-link"], "")
        self.assertEqual(harness([{"kind": "rules", "rule": "broadPermission", "values": [None, {}, {"link": {"scope": "ORGANIZATION"}}]}])[0],
                         ["", "", "Organisation link"])

    def test_search_clean_up_rules(self):
        strip, site = harness([
            {"kind": "rules", "rule": "stripHighlights", "values": ["<c0>Salary</c0> bands<ddd/>", "<C0>x</C0>", None, "a <b>b</b>"]},
            {"kind": "rules", "rule": "siteOf", "values": [
                "https://t.example/sites/Finance/Shared%20Documents/a.xlsx", "https://t.example/teams/Sales/x.docx",
                "https://t-my.example/personal/ada_t_example/Documents/b.docx", "https://t.example/Shared%20Documents/c.docx",
                "not a url", None]}])
        self.assertEqual(strip, ["Salary bands", "x", "", "a <b>b</b>"])
        self.assertEqual(site, ["https://t.example/sites/Finance", "https://t.example/teams/Sales",
                                "https://t-my.example/personal/ada_t_example", "https://t.example", "", ""])
        d = harness([{"kind": "derive", "live": {"unique": "hit.webUrl", "show": {"where": {"field": "hit.name", "exists": True}}},
                      "rows": [{"hit": {"webUrl": "u1", "name": "a"}}, {"hit": {"webUrl": "u1", "name": "b"}},
                               {"_error": "x"}, {"_error": "x"}, {"hit": {"webUrl": "u2"}}]}])[0]
        self.assertEqual(len(d["all"]), 4)        # the second u1 goes; failed rows are never dropped
        self.assertEqual(len(d["shown"]), 3)      # the row without a name isn't shown; failed rows are

    def test_csv_dates_are_iso_utc(self):
        cols = [{"label": "When", "from": "t"}, {"label": "Day", "from": "d"}, {"label": "Text", "from": "x"}]
        out = harness([{"kind": "csv", "columns": cols, "text": "", "rows": [
            {"t": "2026-03-24T16:16:00.1234567Z", "d": "2026-03-24", "x": "24/03/2026"},
            {"t": "2026-03-24T17:16:00+01:00", "d": "", "x": "2026-03-24T16:16"},
            {"t": "2026-03-24T16:16Z", "d": "", "x": "not 2026-03-24T16:16:00Z"}]}])[0]["out"]
        self.assertEqual(out.lstrip("﻿").split("\r\n")[1:4], [
            "2026-03-24T16:16:00Z,2026-03-24,24/03/2026",
            "2026-03-24T16:16:00Z,,2026-03-24T16:16",
            "2026-03-24T16:16:00Z,,not 2026-03-24T16:16:00Z"])

    def test_derive_rules_are_the_same_in_the_build_and_the_runner(self):
        self.assertEqual(harness([{"kind": "ruleNames"}])[0], sorted(build_page.DERIVE_RULES))
        self.assertEqual(build_page.live_problems(CURATED, ALLOW), [])
        gm = copy.deepcopy(CURATED)
        lv = next(s for s in gm["scenarios"] if s["id"] == PILOT)["steps"][1]["live"]
        lv["derive"] = [{"as": "x", "rule": "runAnything", "from": "perm"}]
        self.assertTrue(any("derive rule 'runAnything'" in e for e in build_page.live_problems(gm, ALLOW)))
        lv["derive"] = [{"as": "perm", "rule": "broadPermission", "from": "perm"}]
        self.assertTrue(any("derive 'as' must be a new name" in e for e in build_page.live_problems(gm, ALLOW)))
        lv["derive"] = []
        lv["show"] = {"where": "broad"}
        self.assertTrue(any("'show' is {where, empty}" in e for e in build_page.live_problems(gm, ALLOW)))

    def test_retry_after_is_respected(self):
        r = harness([{"kind": "throttle"}, {"kind": "throttleGivesUp"}])
        self.assertEqual(r[0]["waits"], [7000])
        self.assertEqual(r[0]["statuses"], [429, 200])
        self.assertEqual(r[0]["rows"], 1)
        self.assertEqual(r[1]["attempts"], 3)
        self.assertIn("busy", r[1]["errors"][0])

    def test_token_with_a_write_permission_is_refused(self):
        """A token carries every permission consented for the app; liveSend() stops if any could change data."""
        ok, bad = harness([{"kind": "writeScopes", "scopes": ["openid", "profile", "email", "offline_access", "User.Read", "Sites.Read.All",
                                                                "https://graph.microsoft.com/Reports.Read.All"]},
                           {"kind": "writeScopes", "scopes": ["openid", "Sites.Read.All", "Mail.Send", "Sites.ReadWrite.All", "Directory.AccessAsUser.All"]}])
        self.assertEqual(ok, [])
        self.assertEqual(bad, ["Mail.Send", "Sites.ReadWrite.All", "Directory.AccessAsUser.All"])
        ui = read("web", "live", "ui.js")
        self.assertIn("MGCGuard.writeScopesIn(result.scopes)", ui)
        self.assertLess(ui.index("writeScopesIn(result.scopes)"), ui.index("await fetch("))

    def test_post_is_not_retried_after_503(self):
        r = harness([{"kind": "postNoRetry"}])[0]
        self.assertEqual((r["sent"], r["statuses"]), (1, [503]))

    def test_batches_of_twenty_and_inner_throttling(self):
        r = harness([{"kind": "batching"}])[0]
        self.assertEqual(r["sizes"], [20, 1, 20, 5])   # the throttled request goes again in its own batch
        self.assertEqual(r["waits"], [4000])
        self.assertEqual(r["rows"], 45)
        self.assertEqual(r["errors"], [])

    def test_cut_off_results_are_reported(self):
        cut, failed = harness([{"kind": "truncation"}, {"kind": "batchPageFails"}])
        self.assertEqual((cut["cut"], cut["rows"], cut["whole"]), (1, 2, 0))
        self.assertEqual(failed["rows"], 2)                                  # the first pages are kept
        self.assertEqual(len(failed["errors"]), 1)
        self.assertIn("Some results for one item are missing", failed["errors"][0])
        ui = read("web", "live", "ui.js")
        self.assertIn("Not everything was read", ui)                         # the step says so

    def test_the_runner_sends_the_address_the_guard_parsed(self):
        self.assertEqual(harness([{"kind": "sentUrl"}])[0], [GRAPH + "/v1.0/sites?search=a%20b"])

    def test_next_link_to_another_host_is_refused(self):
        r = harness([{"kind": "foreignNextLink"}])[0]
        self.assertEqual(r["sent"], [GRAPH + "/v1.0/sites?search=x"])
        self.assertIn("graph.microsoft.com", r["refused"])

    def test_item_missing_a_value_fails_alone(self):
        r = harness([{"kind": "missingValue"}])[0]
        self.assertEqual(len(r["sent"]), 1)
        self.assertEqual((r["rows"], r["errors"]), (2, 1))

    def test_403_uses_the_steps_own_note(self):
        r = harness([{"kind": "notes"}])[0]
        self.assertTrue(r["errors"][0].startswith("Needs a reports role."))

    def test_quotes_in_the_persons_own_search_words_are_kept(self):
        body = {"q": '{input} path:"{site.webUrl}"'}
        r = harness([{"kind": "fillBody", "body": body, "inputs": ['"project falcon"', 'salary', '"unbalanced']}])[0]
        self.assertEqual(r[0]["q"], '"project falcon" path:"https://x.example/sites/ab"')   # a phrase stays a phrase
        self.assertEqual(r[1]["q"], 'salary path:"https://x.example/sites/ab"')             # a value inside quotes can't close them
        self.assertEqual(r[2]["q"], 'unbalanced path:"https://x.example/sites/ab"')         # an odd quote would swallow the path: filter

    def test_csv_export_and_parse(self):
        cols = [{"label": "Name", "from": "a"}, {"label": "Note", "from": "b"}]
        rows = [{"a": "=HYPERLINK(\"x\")", "b": "has, comma"}, {"a": "+1", "b": "line\nbreak"}, {"a": "@SUM(1)", "b": "-2"},
                {"a": "  =1+1", "b": "\n=2"}]
        text = 'A,B\r\n"x, y","say ""hi"""\r\n1,\r\n'
        r = harness([{"kind": "csv", "columns": cols, "rows": rows, "text": "﻿" + text}])[0]
        lines = r["out"].lstrip("﻿").split("\r\n")
        self.assertEqual(lines[1], '"\'=HYPERLINK(""x"")","has, comma"')   # a formula is neutralised
        self.assertTrue(lines[2].startswith("+1,"))                         # a plain number stays a number
        self.assertEqual(lines[3], "'@SUM(1),-2")
        self.assertTrue(r["out"].lstrip("\ufeff").split("\r\n", 4)[4].startswith("'  =1+1,\"'\n=2\""))   # leading spaces or a line feed
        self.assertEqual(r["parsed"], [{"A": "x, y", "B": 'say "hi"'}, {"A": "1", "B": ""}])


class LiveBlocks(unittest.TestCase):
    """The schema check in build_page.py, and the pilot's data."""
    def gm(self):
        return {"scenarios": copy.deepcopy(CURATED["scenarios"]), "liveScenarios": list(CURATED["liveScenarios"])}

    def pilot(self, gm):
        return next(s for s in gm["scenarios"] if s["id"] == PILOT)

    def test_curated_live_blocks_pass(self):
        self.assertEqual(build_page.live_problems(self.gm(), ALLOW), [])

    def test_pilot_only(self):
        """Phase 8 is a pilot: the Run page is on one scenario until the owner decides (docs/plan-map-all-graph.md)."""
        self.assertEqual(CURATED["liveScenarios"], [PILOT])
        self.assertEqual([s["id"] for s in live_scenarios()], [PILOT])

    def test_schema_check_refuses_bad_blocks(self):
        cases = {
            "method 'PATCH'": lambda lv: lv["calls"][0].update(method="PATCH"),
            "method 'DELETE'": lambda lv: lv["calls"][0].update(method="DELETE"),
            "not on the read-only allow list": lambda lv: lv["calls"][0].update(method="POST", url="/v1.0/me/sendMail"),
            "not read-only": lambda lv: lv.update(scopes=["Sites.ReadWrite.All"]),
            "'says'": lambda lv: lv.pop("says"),
            "unknown field 'scope'": lambda lv: lv.update(scope="x"),
            "unknown field 'headers'": lambda lv: lv["calls"][0].update(headers={"x": 1}),
            "must start with /v1.0/": lambda lv: lv["calls"][0].update(url="https://evil.example/x"),
            "names nothing": lambda lv: lv["calls"][0].update(url="/v1.0/sites/{nope.id}"),
            "'columns'": lambda lv: lv.update(columns=[]),
            "'scopes'": lambda lv: lv.update(scopes=[]),
            "'as'": lambda lv: lv["calls"][0].pop("as"),
            "'pages'": lambda lv: lv["calls"][0].update(pages=500),
        }
        for want, mutate in cases.items():
            gm = self.gm()
            mutate(self.pilot(gm)["steps"][0]["live"])
            errs = build_page.live_problems(gm, ALLOW)
            self.assertTrue(any(want in e for e in errs), f"{want}: {errs}")
        gm = self.gm()
        self.pilot(gm)["steps"][1]["live"]["calls"][0].update(method="POST")   # batched POST
        self.assertTrue(any("only GET calls can be batched" in e for e in build_page.live_problems(gm, ALLOW)))
        gm = self.gm()
        self.pilot(gm)["steps"][2]["live"]["from"]["carry"] = "files"          # carried before any step carries it
        self.assertTrue(any("no earlier step carries" in e for e in build_page.live_problems(gm, ALLOW)))
        gm = self.gm()
        gm["liveScenarios"].append("no-such-scenario")
        self.assertTrue(any("is not a scenario" in e for e in build_page.live_problems(gm, ALLOW)))

    def test_schema_check_reports_odd_shapes_instead_of_crashing(self):
        cases = {
            "must be an object": lambda st: st.update(live=None) or st.update(live="todo"),
            "'notes'": lambda st: st["live"].update(notes=["403"]),
            "'from'": lambda st: st["live"].update({"from": {"carry": ["sites"], "as": "site"}}),
            "'carry'": lambda st: st["live"].update(carry={"name": ["x"], "key": "a", "keep": "b"}),
            "'skip'": lambda st: st["live"].update(skip="no"),
            "not read-only": lambda st: st["live"].update(scopes=["Sites.Read.All\n"]),   # the browser guard refuses it too
            "must start with /v1.0/": lambda st: st["live"]["calls"][0].update(url="/v1.0/sites\n"),
        }
        for want, mutate in cases.items():
            gm = self.gm()
            mutate(self.pilot(gm)["steps"][1])
            errs = build_page.live_problems(gm, ALLOW)
            self.assertTrue(any(want in e for e in errs), f"{want}: {errs}")
        gm = self.gm()   # read-only names that contain "Manage" pass the build, as they pass the guard
        self.pilot(gm)["steps"][0]["live"]["scopes"] = ["RecordsManagement.Read.All"]
        self.assertEqual(build_page.live_problems(gm, ALLOW), [])

    def test_schema_check_for_skips_notes_and_tick_only(self):
        cases = {
            "'skipWhen' names a field": lambda st: st[3]["live"].update(skipWhen="labels"),
            "can only read what the step has then": lambda st: st[3]["live"]["derive"][1].update({"from": "res"}),
            "each 'derive' entry": lambda st: st[3]["live"]["derive"][0].update(before="yes"),
            "'notes' maps an HTTP status": lambda st: st[3]["live"]["notes"].update({"415": [{"when": "pdf"}]}),
            "call 1: 'notes'": lambda st: st[1]["live"]["calls"][0].update(notes={"404": 5}),
            "carry 'tickOnly'": lambda st: st[2]["live"]["carry"].update(tickOnly={"label": "x", "rule": "runAnything"}),
        }
        for want, mutate in cases.items():
            gm = self.gm()
            mutate(self.pilot(gm)["steps"])
            errs = build_page.live_problems(gm, ALLOW)
            self.assertTrue(any(want in e for e in errs), f"{want}: {errs}")
        lv = self.pilot(self.gm())["steps"]
        self.assertEqual(lv[2]["live"]["carry"]["tickOnly"], {"label": "Tick only files that can carry a label", "rule": "labelSkipReason"})
        self.assertEqual(lv[3]["live"]["skipWhen"], "cantLabel")
        self.assertNotIn("rows", lv[3]["live"]["calls"][0])   # the whole answer is the row: {labels: [...]}, not value

    def test_build_fails_on_a_bad_live_block(self):
        gm = self.gm()
        self.pilot(gm)["steps"][0]["live"]["calls"][0]["method"] = "DELETE"
        with self.assertRaises(build_page.BuildError):
            build_page.render(read("web", "template.html"), gm, app={"version": "0.0.0", "released": "2026-01-01"})

    def test_every_live_step_has_a_fictional_sample(self):
        for sid in CURATED["liveScenarios"]:
            s = next(x for x in CURATED["scenarios"] if x["id"] == sid)
            got = samples(sid)
            for i, st in enumerate(s["steps"]):
                if (st.get("live") or {}).get("calls"):
                    self.assertIn(str(i), got, f"{sid} step {i + 1}")
            folder = os.path.join(ROOT, "data", "samples", sid)
            for name in os.listdir(folder):
                text = read("data", "samples", sid, name)
                for host in re.findall(r"https?://([^/\"\s?:]+)", text):
                    self.assertTrue(host.endswith(".example") or host == "graph.microsoft.com", f"{name}: {host} isn't a reserved example domain")
                for mail in re.findall(r"[\w.+-]+@([\w.-]+)", text):
                    self.assertTrue(mail.endswith(".example"), f"{name}: {mail}")
                self.assertNotRegex(text.lower(), r"contoso|fabrikam|northwind|adventure ?works")


class PageSafety(unittest.TestCase):
    """The built page: the Content Security Policy, the MSAL bundle, auth.html and the runner's code rules."""
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        out = os.path.join(cls.tmp, "index.html")
        build_page.main(["--out", out, "--data", os.path.join(ROOT, "data", "graph-map.json"),
                         "--template", os.path.join(ROOT, "web", "template.html"), "--scripts", os.path.join(ROOT, "scripts", "scenarios")])
        cls.html = open(out, encoding="utf-8").read()
        cls.auth = open(os.path.join(cls.tmp, "auth.html"), encoding="utf-8").read()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @staticmethod
    def csp(html):
        return dict((p.split(" ", 1) + [""])[:2] for p in
                    re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)">', html).group(1).split("; "))

    def test_csp_hashes_every_inline_script_and_the_style_block(self):
        pol = self.csp(self.html)
        h = lambda t: "'sha256-" + __import__("base64").b64encode(hashlib.sha256(t.encode()).digest()).decode() + "'"
        scripts = re.findall(r"<script>(.*?)</script>", self.html, re.S)
        self.assertEqual(len(scripts), 2)   # MSAL, then the page
        self.assertEqual(pol["script-src"].split(), [h(s) for s in scripts])
        self.assertEqual(pol["style-src"].split(), [h(s) for s in re.findall(r"<style>(.*?)</style>", self.html, re.S)])
        self.assertEqual(pol["default-src"], "'none'")
        self.assertEqual(pol["connect-src"].split(), ["https://login.microsoftonline.com", "https://graph.microsoft.com"])
        self.assertIn("data:", pol["img-src"].split())         # the favicon is a data: image
        self.assertNotIn("unsafe", " ".join(pol.values()))
        self.assertEqual(self.html.count("Content-Security-Policy\""), 1)
        self.assertLess(self.html.index("Content-Security-Policy"), self.html.index("<script>"))

    def test_no_style_attributes_and_no_inline_handlers(self):
        tpl = read("web", "template.html")
        self.assertNotRegex(tpl, r"<[a-z][^>]*\sstyle\s*=", "use a class, or set el.style from script (the CSP blocks style=\"\")")
        self.assertNotRegex(self.html, r"<[a-z][^>]*\son[a-z]+\s*=\s*[\"']")

    def test_msal_is_built_in_at_the_pinned_version(self):
        man = json.loads(read("vendor", "msal-browser", build_page.MSAL_VERSION, "checksums.json"))
        self.assertEqual(man["version"], build_page.MSAL_VERSION)
        for name, digest in man["sha256"].items():
            with open(os.path.join(ROOT, "vendor", "msal-browser", build_page.MSAL_VERSION, name), "rb") as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), digest, name)
        self.assertIn(f"/*! @azure/msal-browser v{build_page.MSAL_VERSION} ", self.html)
        self.assertNotRegex(self.html, r"<script[^>]+src=")   # nothing loaded from a CDN
        # the manifest that lets dependency scanners see the vendored copy names the same version, exactly
        pkg = json.loads(read("vendor", "msal-browser", "package.json"))
        self.assertEqual(pkg["dependencies"], {"@azure/msal-browser": build_page.MSAL_VERSION})
        self.assertIs(pkg["private"], True)

    def test_auth_page_runs_only_the_redirect_bridge(self):
        pol = self.csp(self.auth)
        scripts = re.findall(r"<script>(.*?)</script>", self.auth, re.S)
        self.assertEqual(len(scripts), 2)
        self.assertEqual(pol["script-src"].split(), [build_page.csp_hash(s) for s in scripts])
        self.assertNotIn("connect-src", pol)   # default-src 'none': the bridge page makes no requests
        self.assertIn("broadcastResponseToMainFrame", scripts[1])
        self.assertIn('content="no-referrer"', self.auth)
        self.assertNotIn("<title>Microsoft", self.auth)   # MGC's own page, so it doesn't call itself Microsoft's

    def test_runner_code_rules(self):
        code = {n: read("web", "live", n) for n in build_page.LIVE_FILES}
        for name, text in code.items():
            self.assertNotRegex(text, r"\.innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function", name)
            self.assertNotRegex(text, r"XMLHttpRequest|sendBeacon|WebSocket|importScripts|navigator\.sendBeacon", name)
        allc = "\n".join(code.values())
        bare = re.sub(r"/\*.*?\*/", "", allc, flags=re.S)
        bare = re.sub(r"(?m)^\s*//.*$", "", bare)   # comments may mention fetch(); code may not
        self.assertEqual(len(re.findall(r"(?<![\w.])fetch\(", bare)), 1, "liveSend() in ui.js is the only fetch()")
        # the browser keeps the tenant, the client ID and the 'I understand' tick, and nothing else
        self.assertEqual(sorted(set(re.findall(r"'(mgc-live-[a-z]+)'", allc))), ["mgc-live-client", "mgc-live-tenant", "mgc-live-understood"])
        self.assertNotRegex(allc, r"(local|session)Storage\.setItem\(")   # only through store(), with those keys
        # blocked storage throws on the accessor itself, so it is only ever read inside store()'s try
        self.assertEqual(len(re.findall(r"\b(?:local|session)Storage\b", bare)), 2, "only the LOCAL and SESSION getters name storage")
        self.assertNotRegex(code["ui.js"], r"Sites\.Read\.All|Hollowbrook")   # nothing about one scenario in the runner's own text
        self.assertIn("cacheLocation: 'memoryStorage'", code["ui.js"])
        self.assertIn("serverTelemetryEnabled: false", code["ui.js"])
        self.assertIn("redirect: 'manual'", code["ui.js"])   # a Graph redirect to another host is never followed
        self.assertIn("MGCGuard.checkScopes(lv.scopes)", code["ui.js"])   # checked again before the consent pop-up
        self.assertLess(code["ui.js"].index("MGCGuard.checkScopes(lv.scopes)"), code["ui.js"].index("acquireTokenPopup("))
        self.assertIn("signal: flight.signal", code["ui.js"])   # signing out cancels requests in flight
        self.assertIn("res.type === 'opaqueredirect'", code["ui.js"])

    def test_live_origins_match_the_redirect_uris_in_the_docs(self):
        doc = read("docs", "live-runner.md")
        for o in build_page.LIVE_ORIGINS:
            self.assertTrue(urlparse(o).scheme == "https" or urlparse(o).hostname == "localhost", o)
            self.assertIn(o + build_page.AUTH_PAGE, doc)

    def test_rule_4_is_amended_not_broken(self):
        claude = read("CLAUDE.md")
        rule = re.search(r"4\. \*\*One self-contained page\.\*\*([^\n]+)", claude).group(1)
        self.assertIn("live runner", rule)
        self.assertIn("login.microsoftonline.com", rule)

    def test_how_to_add_a_scenario_checklist(self):
        self.assertIn("How to add a scenario to the runner", read("CLAUDE.md"))


if __name__ == "__main__":
    unittest.main()
