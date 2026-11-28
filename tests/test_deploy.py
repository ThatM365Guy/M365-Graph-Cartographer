"""Checks on the deployment wrappers: the Azure Function package and the GitHub Actions workflow."""
import json
import os
import pathlib
import re
import sys
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scanner"))
import build_page  # noqa: E402
import scan  # noqa: E402

REAL_BUILD_MAP = scan.build_map


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def local_imports(module):
    """Names of the scanner modules that scanner/<module>.py imports."""
    here = {f[:-3] for f in os.listdir(os.path.join(ROOT, "scanner")) if f.endswith(".py")}
    found = set(re.findall(r"^\s*import (\w+)", read("scanner", module + ".py"), re.M))
    found |= set(re.findall(r"^\s*from (\w+) import", read("scanner", module + ".py"), re.M))
    return found & here


class FunctionPackage(unittest.TestCase):
    def test_package_scripts_copy_every_scanner_module_the_function_imports(self):
        needed = {"scan", "build_page"} | local_imports("scan") | local_imports("build_page")
        self.assertIn("generate", needed)
        for script, sep in (("package.sh", "/"), ("package.ps1", "\\")):
            text = read("function_app", script)
            if f"..{sep}scanner{sep}*.py" in text:
                continue
            missing = [m for m in needed if f"{m}.py" not in text]
            self.assertEqual(missing, [], f"{script} doesn't copy {missing}")

    def test_package_scripts_copy_the_app_version(self):
        # build_page.render() reads data/version.json next to the scanner folder, so the Function needs its own copy
        self.assertEqual(os.path.basename(os.path.dirname(build_page.VERSION_FILE)), "data")
        for script, sep in (("package.sh", "/"), ("package.ps1", "\\")):
            self.assertIn(f"..{sep}data{sep}version.json", read("function_app", script), script)

    def test_package_scripts_copy_the_live_runner(self):
        # build_page.render() builds in the runner's code, MSAL, the allow list and the samples from next to the scanner
        for script, sep in (("package.sh", "/"), ("package.ps1", "\\")):
            text = read("function_app", script)
            for part in (f"..{sep}web{sep}live", f"..{sep}vendor{sep}msal-browser", f"..{sep}scripts{sep}allowlist.json",
                         f"..{sep}data{sep}samples"):
                self.assertIn(part, text, script)


class Workflow(unittest.TestCase):
    def setUp(self):
        self.yml = read(".github", "workflows", "scan.yml")

    def test_bot_commits_every_file_the_scan_writes(self):
        add = re.search(r"git add ([^\n]+)", self.yml).group(1).split()
        for f in ("data/graph-map.json", "data/changelog.json", "data/coverage.json", "data/generated.json"):
            self.assertIn(f, add)

    def test_runs_queue_and_the_bot_rebases_before_pushing(self):
        self.assertRegex(self.yml, r"concurrency:\s+group: mgc-scan\s+cancel-in-progress: false")
        commit = self.yml[self.yml.index("git add"):]
        self.assertLess(commit.index("git pull --rebase"), commit.index("git push"))
        self.assertNotIn("|| git commit", commit)    # 'a || b && c' pushed even when nothing was committed

    def test_page_is_built_outside_the_checkout_and_deployed_from_there(self):
        """A build into tracked dist/ left an unstaged change, and 'git pull --rebase' refused to run (run 46168716587)."""
        out = re.search(r"build_page\.py [^\n]*--out \"([^\"]+)\"", self.yml).group(1)
        self.assertTrue(out.startswith("${{ runner.temp }}/"), out)
        site = re.search(r"upload-pages-artifact@\S+\s+with: \{ path: \"([^\"]+)\" \}", self.yml).group(1)
        self.assertEqual(out.rsplit("/", 1)[0], site)
        steps = [self.yml.index(s) for s in ("build_page.py", "git commit", "upload-pages-artifact")]
        self.assertEqual(steps, sorted(steps))   # the build check runs before any data is committed

    def test_scan_step_has_a_github_token(self):
        step = self.yml[self.yml.index("python scanner/scan.py"):self.yml.index("python scanner/build_page.py")]
        self.assertRegex(step, r"GITHUB_TOKEN: \$\{\{ github\.token \}\}")

    def test_push_trigger_covers_every_build_input_but_not_bot_output(self):
        m = re.search(r"paths: \[([^\]]+)\]", self.yml)
        paths = re.findall(r'"([^"]+)"', m.group(1))
        for p in ("data/curated.json", "data/placement.json", "data/version.json", "web/**", "scanner/**",
                  "scripts/scenarios/**", "scripts/allowlist.json", "scripts/tested.json", "assets/**", "vendor/**",
                  "data/samples/**"):
            self.assertIn(p, paths)
        for bot in ("data/graph-map.json", "data/changelog.json", "data/coverage.json", "data/generated.json"):
            self.assertFalse(any(p == bot or p in ("data/**", "**") for p in paths), bot)


def import_function_app():
    """function_app.py with the azure-* packages stubbed (they are only installed in the Function)."""
    stubs = {name: types.ModuleType(name) for name in ("azure", "azure.functions", "azure.identity", "azure.storage",
                                                        "azure.storage.blob")}
    stubs["azure.functions"].__dict__.update(FunctionApp=mock.MagicMock, AuthLevel=mock.MagicMock(),
                                             HttpResponse=mock.MagicMock, TimerRequest=object, HttpRequest=object)
    stubs["azure.identity"].DefaultAzureCredential = mock.MagicMock
    stubs["azure.storage.blob"].__dict__.update(BlobServiceClient=mock.MagicMock, ContentSettings=mock.MagicMock)
    with mock.patch.dict(sys.modules, stubs):
        sys.modules.pop("function_app", None)
        sys.path.insert(0, os.path.join(ROOT, "function_app"))
        try:
            import function_app
        finally:
            sys.path.remove(os.path.join(ROOT, "function_app"))
    return function_app


class FakeContainer:
    def __init__(self):
        self.blobs = {}

    def get_blob_client(self, name):
        c = self
        blob = mock.MagicMock()
        blob.exists.side_effect = lambda: name in c.blobs
        blob.download_blob.side_effect = lambda: mock.MagicMock(readall=lambda: c.blobs[name])
        blob.upload_blob.side_effect = lambda data, **kw: c.blobs.__setitem__(name, data)
        return blob


class FunctionScan(unittest.TestCase):
    """run_scan() places the generated tier like the Actions run, and checks the build before it writes anything."""

    def run_with(self, fake_build_map):
        fa = import_function_app()
        box = FakeContainer()
        with mock.patch.object(fa, "HERE", pathlib.Path(ROOT)),                 mock.patch.object(fa, "_container", lambda: (box, None)),                 mock.patch.object(fa.scan, "build_map", fake_build_map):
            try:
                return fa.run_scan(), box
            except build_page.BuildError as e:
                return e, box

    def test_scan_places_generated_entries_and_writes_every_file(self):
        seen = {}

        def fake(curated, previous, **kw):   # the real merge, without fetching $metadata
            seen.update(kw)
            return REAL_BUILD_MAP(curated, previous, scan=False, prev_generated=kw["prev_generated"],
                                  placement=kw["placement"], generated_out=kw["generated_out"],
                                  coverage_out=kw["coverage_out"])

        summary, box = self.run_with(fake)
        self.assertTrue(seen["placement"]["rules"])
        self.assertTrue(seen["prev_generated"]["entries"])      # bundled copy on the first run
        self.assertTrue(seen["fetch_github"])
        self.assertEqual(sorted(box.blobs), ["changelog.json", "generated.json", "graph-map.json", "index.html"])
        page = json.loads(box.blobs["graph-map.json"])
        self.assertTrue(any(n.get("tier") == "generated" for n in page["nodes"]))
        self.assertEqual(summary["changes"], 0)

    def test_failed_build_check_writes_nothing(self):
        def fake(curated, previous, **kw):   # no placement: curated nodes only, so sub-services are empty
            return REAL_BUILD_MAP(curated, previous, scan=False)

        err, box = self.run_with(fake)
        self.assertIsInstance(err, build_page.BuildError)
        self.assertEqual(box.blobs, {})


if __name__ == "__main__":
    unittest.main()
