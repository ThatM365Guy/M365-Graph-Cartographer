"""Phase 7: read-only PowerShell scripts for every scenario (scripts/scenarios/<scenario-id>.ps1) and the
PowerShell shown on each scenario step (steps[].ps in data/curated.json).

The guard tests here need no PowerShell, so they run anywhere. The SDK checks (Find-MgGraphCommand, parameters,
PSScriptAnalyzer) run through tests/check_scripts.ps1 when PowerShell 7 and Microsoft.Graph.Authentication are
installed, and are skipped otherwise."""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scanner"))
import build_page  # noqa: E402

SCRIPTS = os.path.join(ROOT, "scripts", "scenarios")
LIVE = "https://thatm365guy.github.io/M365-Graph-Cartographer/#scenario-"
POST_LABEL = "# read-only, uses POST"

with open(os.path.join(ROOT, "scripts", "allowlist.json"), encoding="utf-8") as f:
    ALLOW = json.load(f)
with open(os.path.join(ROOT, "data", "curated.json"), encoding="utf-8") as f:
    CURATED = json.load(f)
NODES = {n["id"]: n for n in CURATED["nodes"]}

# Cmdlets from Microsoft.Graph.Authentication that read or connect, and nothing else.
AUTH_OK = {"Connect-MgGraph", "Get-MgContext", "Invoke-MgGraphRequest"}
# Anything that could send data somewhere other than Microsoft Graph, or run other code.
FORBIDDEN = re.compile(r"\b(Invoke-RestMethod|Invoke-WebRequest|irm|iwr|curl|wget|Send-MailMessage|Start-Process|"
                       r"Invoke-Expression|iex|Net\.WebClient|HttpClient|Start-BitsTransfer|Invoke-Command|"
                       r"Set-Content|Out-File|Add-Content|Remove-Item|Disconnect-MgGraph|"
                       # an alias of Invoke-MgGraphRequest that the -Method check below would not see
                       # (the other alias, Invoke-MgRestMethod, is caught as a non-Get Mg cmdlet)
                       r"Invoke-GraphRequest)\b", re.I)
WRITE_VERBS = ("New", "Set", "Update", "Remove", "Add")


def code_only(text):
    """Drops comment blocks and full-line comments so the guard reads code, not help text."""
    text = re.sub(r"<#.*?#>", "", text, flags=re.S)
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def guard_problems(text, where):
    """The read-only guard: only Get-Mg* cmdlets and GET requests, plus the allow list, each labelled."""
    out = []
    code = code_only(text)
    for i, line in enumerate(code.splitlines(), 1):
        for m in re.finditer(r"\b([A-Za-z]+)-(Mg[A-Za-z0-9]+)\b", line):
            name = m.group(0)
            if name in AUTH_OK or m.group(1) == "Get":
                continue
            if name in ALLOW["cmdlets"]:
                if POST_LABEL not in line:
                    out.append(f"{where}:{i}: {name} needs the comment '{POST_LABEL}' on the same line")
                continue
            kind = "a write cmdlet" if m.group(1) in WRITE_VERBS else "not a Get- cmdlet or on the allow list"
            out.append(f"{where}:{i}: {name} is {kind}")
        if "Invoke-MgGraphRequest" in line:
            meth = re.search(r"-Method\s+['\"]?([A-Za-z]+)", line)
            if not meth:
                out.append(f"{where}:{i}: Invoke-MgGraphRequest needs -Method on the same line")
            elif meth.group(1).upper() == "POST":
                if POST_LABEL not in line or not any(u in line for u in ALLOW["uris"]):
                    out.append(f"{where}:{i}: POST is only allowed to {', '.join(ALLOW['uris'])}, labelled '{POST_LABEL}'")
            elif meth.group(1).upper() != "GET":
                out.append(f"{where}:{i}: Invoke-MgGraphRequest -Method {meth.group(1)} is not read-only")
        f = FORBIDDEN.search(line)
        if f:
            out.append(f"{where}:{i}: {f.group(0)} is not allowed in a read-only scenario script")
        for u in re.findall(r"https?://[^\s'\"`)]+", line):
            if not re.match(r"https://graph\.microsoft\.com(/|$)", u):
                out.append(f"{where}:{i}: {u} is not Microsoft Graph")
    return out


def script_path(sid):
    return os.path.join(SCRIPTS, f"{sid}.ps1")


def read(sid):
    with open(script_path(sid), encoding="utf-8") as f:
        return f.read()


def connect_scopes(text):
    m = re.search(r"\$Scopes\s*=\s*@\(([^)]*)\)", text)
    return re.findall(r"'([^']+)'", m.group(1)) if m else None


class ScriptFiles(unittest.TestCase):
    def test_one_script_per_scenario(self):
        ids = {s["id"] for s in CURATED["scenarios"]}
        files = {f[:-4] for f in os.listdir(SCRIPTS) if f.endswith(".ps1")}
        self.assertEqual(sorted(ids - files), [], "scenarios without a script")
        self.assertEqual(sorted(files - ids), [], "scripts without a scenario")

    def test_headers(self):
        need = ["Purpose:", "Scopes (delegated, read-only):", "Entra roles:", "Licence:", "What it doesn't do:",
                "Tested:", ".PARAMETER OutputFolder", ".EXAMPLE"]
        for s in CURATED["scenarios"]:
            text = read(s["id"])
            head = text.split("#>", 1)[0]
            for n in need:
                self.assertIn(n, head, f"{s['id']}: header lacks '{n}'")
            self.assertIn(LIVE + s["id"], head, f"{s['id']}: header lacks its live scenario link")
            self.assertTrue(text.startswith("#Requires -Version 7"), f"{s['id']}: needs '#Requires -Version 7.0' first")
            # the status lives in scripts/tested.json; the build writes it into this line of the downloaded copy
            self.assertRegex(head, r"(?m)^Tested: see scripts/tested\.json", f"{s['id']}: 'Tested:' should point to scripts/tested.json")

    def test_read_only_guard(self):
        problems = []
        for f in sorted(os.listdir(SCRIPTS)):
            if f.endswith(".ps1"):
                with open(os.path.join(SCRIPTS, f), encoding="utf-8") as fh:
                    problems += guard_problems(fh.read(), f)
        self.assertEqual(problems, [])

    def test_guard_catches_writes(self):
        bad = ("Remove-MgUser -UserId $id\nNew-MgGroup @p\nUpdate-MgApplication -ApplicationId $a\n"
               "Set-MgUserLicense -UserId $u\nAdd-MgGroupMember -GroupId $g\n"
               "Invoke-MgGraphRequest -Method PATCH -Uri '/v1.0/users/x'\n"
               "Invoke-MgGraphRequest -Method POST -Uri '/v1.0/users/x/revokeSignInSessions'\n"
               "Start-MgSecurityHuntingQuery -BodyParameter $b\n"
               "Invoke-RestMethod https://example.com -Body $data\n"
               "Invoke-GraphRequest -Method DELETE -Uri '/v1.0/users/x'\n"
               "Invoke-MgRestMethod -Method DELETE -Uri '/v1.0/users/x'\n"
               "# Remove-MgUser in a comment is fine\n")
        found = guard_problems(bad, "x")
        self.assertEqual(len(found), 12, found)
        self.assertTrue(any("Invoke-GraphRequest" in f for f in found))

    def test_scopes_are_read_only_and_real(self):
        names = set(build_page_state().get("permissionNames") or [])
        for s in CURATED["scenarios"]:
            scopes = connect_scopes(read(s["id"]))
            self.assertTrue(scopes, f"{s['id']}: needs a $Scopes = @(...) list for Connect-MgGraph")
            for sc in scopes:
                self.assertRegex(sc, r"\.Read(Basic)?(\.|$)", f"{s['id']}: {sc} is not a read scope")
                self.assertNotIn("ReadWrite", sc, f"{s['id']}: {sc}")
                if names:
                    self.assertIn(sc, names, f"{s['id']}: {sc} is not a Microsoft Graph permission name")
            self.assertIn("Connect-MgGraph -Scopes $Scopes", read(s["id"]), s["id"])

    def test_names_and_addresses_in_filters_are_quote_escaped(self):
        """A UPN or address can hold an apostrophe (o'brien@contoso.com), which ends an OData string early."""
        raw = re.compile(r"(userPrincipalName|senderAddress|recipientAddress|mail)\s+(eq|ne)\s+'\$(?!\(ConvertTo-ODataLiteral )", re.I)
        bad = []
        for s in CURATED["scenarios"]:
            for i, line in enumerate(code_only(read(s["id"])).splitlines(), 1):
                if raw.search(line):
                    bad.append(f"{s['id']}:{i}: use ConvertTo-ODataLiteral for the value")
        self.assertEqual(bad, [])
        self.assertTrue(raw.search("-Filter \"userPrincipalName eq '$($u.UserPrincipalName)'\""))

    def test_recipient_lists_are_read_one_by_one(self):
        """$list.EmailAddress.Address returns System.Array's Address method once a list has two recipients."""
        rx = re.compile(r"(ForwardTo|RedirectTo|ForwardAsAttachmentTo|Recipients)\.EmailAddress\.Address", re.I)
        bad = [f"{s['id']}:{i}" for s in CURATED["scenarios"]
               for i, line in enumerate(code_only(read(s["id"])).splitlines(), 1) if rx.search(line)]
        self.assertEqual(bad, [], "use Get-RecipientAddress")

    def test_csv_output_only_to_output_folder(self):
        for s in CURATED["scenarios"]:
            text = code_only(read(s["id"]))
            self.assertIn("Export-Csv", text, f"{s['id']}: writes no CSV")
            self.assertNotRegex(text, r"Export-Csv\s+-Path\s+['\"]?[A-Za-z]:", f"{s['id']}: hard-coded output path")


SITE_SCRIPTS = sorted(sid for sid in (f[:-4] for f in os.listdir(SCRIPTS) if f.endswith(".ps1"))
                      if "[string[]]$SiteId" in read(sid))


def function_text(text, name):
    m = re.search(r"(?ms)^function " + re.escape(name) + r" \{\n.*?^\}\n", text)
    return m.group(0) if m else None


class SiteIdHandling(unittest.TestCase):
    """The first tenant test (28 Nov 2026): Get-MgSite -SiteId rejects hostname:/sites/path as malformed (400), and an
    unquoted site ID reaches the script split at its commas. Every script with -SiteId resolves it with Resolve-SiteId
    before signing in, and reads each site with Invoke-MgGraphRequest (Get-NamedSite)."""

    def test_site_scripts_found(self):
        self.assertEqual(SITE_SCRIPTS, ["copilot-oversharing", "guest-external-access", "label-copilot-readiness",
                                        "rot-cleanup", "sharing-link-audit"])

    def test_same_helpers_everywhere(self):
        for name in ("Resolve-SiteId", "Get-NamedSite"):
            texts = {sid: function_text(read(sid), name) for sid in SITE_SCRIPTS}
            for sid, t in texts.items():
                self.assertTrue(t, f"{sid}: has no {name}")
            self.assertEqual(len(set(texts.values())), 1, f"{name} differs between scripts")

    def test_resolved_before_sign_in_and_never_through_get_mgsite(self):
        for sid in SITE_SCRIPTS:
            code = code_only(read(sid))
            self.assertNotRegex(code, r"Get-MgSite\s+-SiteId", sid)
            call = code.find("if ($SiteId) { $SiteId = @(Resolve-SiteId -SiteId $SiteId) }")
            self.assertGreater(call, 0, sid)
            self.assertLess(call, code.find("Connect-MgGraph -Scopes"), f"{sid}: resolve -SiteId before signing in")

    def test_help_shows_both_forms(self):
        for sid in SITE_SCRIPTS:
            head = read(sid).split("#>", 1)[0]
            self.assertIn(":/sites/", head, sid)
            self.assertRegex(head, r"(?m)^\./" + re.escape(sid) + r"\.ps1 -SiteId .*'[\w.-]+\.sharepoint\.com,[0-9a-f-]{36},[0-9a-f-]{36}'", sid)


G1 = "2c7d6f1e-1b3a-4c5d-9e8f-0a1b2c3d4e5f"
G2 = "12e45678-90ab-cdef-1234-567890abcdef"   # starts like a number, to show PowerShell still passes it as text
HOST = "contoso.sharepoint.com"
# Each case is typed after "-SiteId " exactly as a person would, so PowerShell's own argument parsing (which splits an
# unquoted site ID at its commas) is part of the test.
SITE_CASES = {
    f"{HOST}:/sites/Finance": [f"{HOST}:/sites/Finance"],                          # the address form
    f"{HOST}:/sites/Finance/": [f"{HOST}:/sites/Finance"],
    f"https://{HOST}/sites/Finance": [f"{HOST}:/sites/Finance"],                   # a full URL
    f"https://{HOST}/teams/Sales/": [f"{HOST}:/teams/Sales"],
    f"'https://{HOST}/sites/Finance/Shared%20Documents/Forms/AllItems.aspx'": [f"{HOST}:/sites/Finance"],
    f"https://{HOST}/sites/Finance/SitePages/Home.aspx": [f"{HOST}:/sites/Finance"],
    f"https://{HOST}/": [HOST],                                                     # the root site
    f"'{HOST},{G1},{G2}'": [f"{HOST},{G1},{G2}"],                                   # a quoted site ID
    f"{HOST},{G1},{G2}": [f"{HOST},{G1},{G2}"],                                     # a split site ID, joined back
    f"{HOST},{G1},{G2},{HOST}:/sites/HR": [f"{HOST},{G1},{G2}", f"{HOST}:/sites/HR"],
    f"https://{HOST}/sites/HR, '{HOST},{G1},{G2}'": [f"{HOST}:/sites/HR", f"{HOST},{G1},{G2}"],
    HOST: [HOST],
}
SITE_ERRORS = [f"{HOST},{G1}", f"{G1},{G2}", f"{HOST},{G1},{G2},{G1}", "Finance"]

HARNESS = r"""
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:MGC_SCRIPT, [ref]$null, [ref]$null)
$fn = $ast.Find({ param($a) $a -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $a.Name -eq 'Resolve-SiteId' }, $true)
. ([scriptblock]::Create($fn.Extent.Text))
function Test-SiteParameter { param([string[]]$SiteId) @(Resolve-SiteId -SiteId $SiteId) }
$out = [ordered]@{}
foreach ($c in ($env:MGC_CASES | ConvertFrom-Json)) {
    try { $out[$c] = @{ ok = @(Invoke-Expression "Test-SiteParameter -SiteId $c") } }
    catch { $out[$c] = @{ error = "$($_.Exception.Message)" } }
}
$out | ConvertTo-Json -Depth 4 -Compress
"""


@unittest.skipUnless(os.environ.get("MGC_SKIP_PWSH") != "1" and shutil.which("pwsh"), "PowerShell 7 is not installed")
class SiteIdParsing(unittest.TestCase):
    def run_cases(self, sid, cases):
        env = {**os.environ, "MGC_SCRIPT": script_path(sid), "MGC_CASES": json.dumps(cases)}
        r = subprocess.run([shutil.which("pwsh"), "-NoProfile", "-NonInteractive", "-Command", HARNESS],
                           capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        return json.loads(r.stdout.strip().splitlines()[-1])

    def test_forms_resolve(self):
        for sid in SITE_SCRIPTS:
            got = self.run_cases(sid, list(SITE_CASES))
            for case, want in SITE_CASES.items():
                self.assertNotIn("error", got[case], f"{sid}: -SiteId {case}: {got[case].get('error')}")
                self.assertEqual(got[case]["ok"], want, f"{sid}: -SiteId {case}")

    def test_unjoinable_ids_stop_and_ask_for_quotes(self):
        for sid in SITE_SCRIPTS:
            got = self.run_cases(sid, SITE_ERRORS)
            for case in SITE_ERRORS:
                self.assertIn("error", got[case], f"{sid}: -SiteId {case} should stop")
                self.assertIn("Put a site ID in quotes", got[case]["error"], f"{sid}: -SiteId {case}")


PERMISSIONS_FIXTURE = os.path.join(ROOT, "tests", "fixtures", "permissions-broad.json")
# What Test-BroadPermission says for each permission in the saved response (None: not broad).
BROAD_EXPECTED = {
    "eeeu-grant": "Everyone except external users",
    "everyone-grant": "Everyone",
    "organisation-link": "Organisation link",
    "anyone-link": "Anyone link",
    "existing-access-link": None,
    "specific-people-link": None,
    "owners-group": None,
    "everyone-named-user": None,   # a person called "Everyone ...": their siteUser has a loginName, so the name isn't used
    "everyone-name-only": "Everyone except external users (display name only, no loginName)",
}
BROAD_SCRIPTS = ["copilot-oversharing", "sharing-link-audit"]

BROAD_HARNESS = r"""
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:MGC_SCRIPT, [ref]$null, [ref]$null)
foreach ($name in 'Get-Field', 'Test-BroadPermission', 'Get-GrantedTo') {
    $fn = $ast.Find({ param($a) $a -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $a.Name -eq $name }, $true)
    . ([scriptblock]::Create($fn.Extent.Text))
}
Set-StrictMode -Version Latest
$raw = Get-Content -Raw $env:MGC_FIXTURE
$out = [ordered]@{}
# PSObject is what Invoke-MgGraphRequest -OutputType PSObject gives; a hashtable is its default output.
foreach ($shape in 'psobject', 'hashtable') {
    $page = if ($shape -eq 'hashtable') { $raw | ConvertFrom-Json -AsHashtable } else { $raw | ConvertFrom-Json }
    $out[$shape] = [ordered]@{}
    foreach ($p in @(Get-Field $page 'value')) {
        $out[$shape][(Get-Field $p 'id')] = @{ reason = Test-BroadPermission $p; grantedTo = Get-GrantedTo $p }
    }
}
$out | ConvertTo-Json -Depth 5 -Compress
"""


class BroadPermissions(unittest.TestCase):
    """The tenant test (28 Nov 2026): a file shared directly with Everyone except external users comes back as
    grantedToV2.siteUser with loginName c:0-.f|rolemanager|spo-grid-all-users/<tenant id>, which step 2 missed."""

    def test_fixture_is_fictional(self):
        for path in (PERMISSIONS_FIXTURE, os.path.join(ROOT, "tests", "fixtures", "delta-deep.json")):
            text = read_file(path)
            self.assertNotRegex(text, r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", f"{path}: use placeholders for IDs")
            hosts = set(re.findall(r"https://([^/\"]+)", text)) - {"graph.microsoft.com"}
            self.assertTrue(hosts and all(h.endswith(".example") for h in hosts), hosts)
        self.assertEqual(sorted(p["id"] for p in json.loads(read_file(PERMISSIONS_FIXTURE))["value"]), sorted(BROAD_EXPECTED))

    def test_same_check_in_every_script_that_filters_permissions(self):
        for name in ("Test-BroadPermission", "Get-GrantedTo"):
            texts = {sid: function_text(read(sid), name) for sid in BROAD_SCRIPTS}
            self.assertTrue(all(texts.values()), name)
            self.assertEqual(len(set(texts.values())), 1, f"{name} differs between scripts")
        for sid in BROAD_SCRIPTS:
            code = code_only(read(sid))
            self.assertIn("$reason = Test-BroadPermission $p", code, sid)
            self.assertNotRegex(code, r"Link\.Scope\s+-in|SiteGroup\.DisplayName\s+-match", f"{sid}: use Test-BroadPermission")
        # any other script that keeps anyone or organisation links must use the shared check too
        for s in CURATED["scenarios"]:
            if s["id"] not in BROAD_SCRIPTS:
                self.assertNotRegex(code_only(read(s["id"])), r"'organization'", f"{s['id']}: use Test-BroadPermission")

    @unittest.skipUnless(os.environ.get("MGC_SKIP_PWSH") != "1" and shutil.which("pwsh"), "PowerShell 7 is not installed")
    def test_saved_response(self):
        for sid in BROAD_SCRIPTS:
            env = {**os.environ, "MGC_SCRIPT": script_path(sid), "MGC_FIXTURE": PERMISSIONS_FIXTURE}
            r = subprocess.run([shutil.which("pwsh"), "-NoProfile", "-NonInteractive", "-Command", BROAD_HARNESS],
                               capture_output=True, text=True, timeout=120, env=env)
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            got = json.loads(r.stdout.strip().splitlines()[-1])
            for shape in ("psobject", "hashtable"):
                for pid, want in BROAD_EXPECTED.items():
                    self.assertEqual(got[shape][pid]["reason"], want, f"{sid} ({shape}): {pid}")
                self.assertEqual(got[shape]["eeeu-grant"]["grantedTo"], "Everyone except external users")
                self.assertEqual(got[shape]["existing-access-link"]["grantedTo"], "Ada Example")
                self.assertEqual(got[shape]["anyone-link"]["grantedTo"], "")


DEEP_FIXTURE = os.path.join(ROOT, "tests", "fixtures", "delta-deep.json")
DEEP_HELPERS = ["Get-RetryAfter", "Wait-RetryAfter", "Invoke-GraphRead", "Invoke-GetBatch", "Get-DriveTree",
                "Read-ItemPermission", "Write-ScanLimit"]

# A stand-in for Invoke-MgGraphRequest that serves the saved delta pages and permissions, throttles the first delta GET
# (429, Retry-After 5), the first batch (503, Retry-After 3) and the first read of item "deep" inside a batch (429,
# lowercase retry-after 7), and answers 404 for item "x24". Start-Sleep only records how long it was asked to wait.
DEEP_HARNESS = r"""
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:MGC_SCRIPT, [ref]$null, [ref]$null)
foreach ($name in @('Get-Field', 'Get-GraphCollection', 'Test-BroadPermission', 'Get-GrantedTo') + ($env:MGC_HELPERS -split ',')) {
    $fn = $ast.Find({ param($a) $a -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $a.Name -eq $name }, $true)
    . ([scriptblock]::Create($fn.Extent.Text))
}
Set-StrictMode -Version Latest
$graph = 'https://graph.microsoft.com'
$fx = Get-Content -Raw $env:MGC_FIXTURE | ConvertFrom-Json
$log = @{ slept = [System.Collections.Generic.List[int]]::new(); batches = [System.Collections.Generic.List[object]]::new(); deltaCalls = 0; batchCalls = 0; deepThrottled = $false }
function Start-Sleep { param([int]$Seconds) $log.slept.Add($Seconds) }
function Invoke-MgGraphRequest {
    param($Method, $Uri, $Body, $Headers, $OutputType, [switch]$SkipHttpErrorCheck, $StatusCodeVariable, $ResponseHeadersVariable)
    $code = 200; $answerHeaders = @{}; $out = $null
    if ($Method -eq 'GET' -and $Uri -match '/root/delta') {
        $log.deltaCalls++
        if ($log.deltaCalls -eq 1) { $code = 429; $answerHeaders = @{ 'Retry-After' = @('5') } }
        elseif ($Uri -match 'token=page2') { $out = $fx.pages.page2 } else { $out = $fx.pages.start }
    } elseif ($Method -eq 'POST' -and $Uri -eq "$graph/v1.0/`$batch") {
        $log.batchCalls++
        $log.batches.Add(@($Body.requests | ForEach-Object { [pscustomobject]@{ method = $_.method; url = $_.url; hasBody = $_.ContainsKey('body') } }))
        if ($log.batchCalls -eq 1) { $code = 503; $answerHeaders = @{ 'Retry-After' = @('3') } }
        else {
            $responses = foreach ($req in $Body.requests) {
                $item = ($req.url -split '/')[4]
                if ($item -eq 'deep' -and -not $log.deepThrottled) { $log.deepThrottled = $true; [pscustomobject]@{ id = $req.id; status = 429; headers = [pscustomobject]@{ 'retry-after' = '7' } } }
                elseif ($item -eq 'x24') { [pscustomobject]@{ id = $req.id; status = 404; body = [pscustomobject]@{ error = [pscustomobject]@{ message = 'itemNotFound' } } } }
                else {
                    $perms = if ($fx.permissions.PSObject.Properties[$item]) { @($fx.permissions.$item) } else { @() }
                    [pscustomobject]@{ id = $req.id; status = 200; body = [pscustomobject]@{ value = $perms } }
                }
            }
            $out = [pscustomobject]@{ responses = @($responses) }
        }
    } else { throw "unexpected request: $Method $Uri" }
    if ($StatusCodeVariable) { Set-Variable -Name $StatusCodeVariable -Value $code -Scope 1 }
    if ($ResponseHeadersVariable) { Set-Variable -Name $ResponseHeadersVariable -Value $answerHeaders -Scope 1 }
    $out
}

$tree = Get-DriveTree -DriveId 'd1' -MaxItems 0
$cut = Get-DriveTree -DriveId 'd1' -MaxItems 3
$tally = @{ failed = 0; limits = [System.Collections.Generic.List[string]]::new() }
$shared = @($tree.Items | Where-Object Shared)
$found = @(Read-ItemPermission -DriveId 'd1' -Target $shared -Tally $tally -Batch | ForEach-Object {
    [pscustomobject]@{ item = $_.Target.Name; path = $_.Target.Path; reason = Test-BroadPermission $_.Permission } })
$first = @{ slept = @($log.slept); batches = @($log.batches) }
$log.slept.Clear(); $log.batches.Clear()
$many = @(0..24 | ForEach-Object { [pscustomobject]@{ Id = "x$_"; Name = "x$_"; Path = '/' } })
$null = @(Read-ItemPermission -DriveId 'd1' -Target $many -Tally $tally -Batch)
[ordered]@{
    items = @($tree.Items | ForEach-Object { [ordered]@{ name = $_.Name; path = $_.Path; depth = $_.Depth; shared = $_.Shared } })
    truncated = $tree.Truncated
    cut = [ordered]@{ truncated = $cut.Truncated; names = @($cut.Items | ForEach-Object Name) }
    found = $found
    slept = $first.slept
    batchSizes = @($first.batches | ForEach-Object { $_.Count })
    methods = @(@($first.batches) + @($log.batches) | ForEach-Object { $_ } | ForEach-Object { $_.method } | Sort-Object -Unique)
    bodies = @(@($first.batches) + @($log.batches) | ForEach-Object { $_ } | Where-Object hasBody).Count
    manySizes = @($log.batches | ForEach-Object { $_.Count })
    failed = $tally.failed
} | ConvertTo-Json -Depth 6 -Compress
"""


class DeepScan(unittest.TestCase):
    """-Recurse in copilot-oversharing (step 2) and the full delta walk in sharing-link-audit (steps 3 and 4)."""

    def test_same_helpers_in_both_scripts(self):
        for name in DEEP_HELPERS:
            texts = {sid: function_text(read(sid), name) for sid in BROAD_SCRIPTS}
            self.assertTrue(all(texts.values()), name)
            self.assertEqual(len(set(texts.values())), 1, f"{name} differs between scripts")

    def test_batch_only_sends_gets(self):
        """$batch is a POST, so it is allowed only from Invoke-GetBatch, which builds every request inside as a GET with no body."""
        for s in CURATED["scenarios"]:
            text = read(s["id"])
            batch_fn = function_text(text, "Invoke-GetBatch") or ""
            outside = code_only(text.replace(batch_fn, "")) if batch_fn else code_only(text)
            self.assertNotIn("$batch')", outside, f"{s['id']}: POST /$batch only from Invoke-GetBatch")
            if batch_fn:
                self.assertIn("@{ id = $id; method = 'GET'; url = $pending[$id] }", batch_fn)
                self.assertNotRegex(code_only(batch_fn), r"\bbody\s*=", "no body inside a batch")
                self.assertIn("if ($Path.Count -gt 20)", batch_fn)

    def test_parameters_and_help(self):
        over = read("copilot-oversharing")
        for p in ("[switch]$Recurse", "[switch]$CheckAllItems", "[int]$MaxItems = 5000", "[int]$MaxDepth = -1"):
            self.assertIn(p, over)
        self.assertIn("-Batch:$Recurse", over)   # top level (the default) keeps one GET per item
        audit = read("sharing-link-audit")
        for p in ("[Alias('MaxItems')][int]$MaxItemsPerDrive = 5000", "[int]$MaxDepth = -1", "[switch]$CheckAllItems"):
            self.assertIn(p, audit)
        for sid in BROAD_SCRIPTS:
            head = read(sid).split("#>", 1)[0]
            for words in ("SharePoint Advanced Management", "oversharing assessments", "Microsoft Learn doesn't confirm",
                          "one permissions read per item", "Path column"):
                self.assertIn(words, head, f"{sid}: help should say '{words}'")
            self.assertIn("Write-ScanLimit -Step", read(sid), f"{sid}: say when a limit stopped the scan")

    @unittest.skipUnless(os.environ.get("MGC_SKIP_PWSH") != "1" and shutil.which("pwsh"), "PowerShell 7 is not installed")
    def test_saved_responses(self):
        for sid in BROAD_SCRIPTS:
            env = {**os.environ, "MGC_SCRIPT": script_path(sid), "MGC_FIXTURE": DEEP_FIXTURE, "MGC_HELPERS": ",".join(DEEP_HELPERS)}
            r = subprocess.run([shutil.which("pwsh"), "-NoProfile", "-NonInteractive", "-Command", DEEP_HARNESS],
                               capture_output=True, text=True, timeout=120, env=env)
            self.assertEqual(r.returncode, 0, r.stderr[-3000:])
            got = json.loads(r.stdout.strip().splitlines()[-1])
            # every page read, the root and the deleted item left out, the duplicate kept once, paths built from parent IDs
            self.assertEqual([(i["name"], i["path"], i["depth"], i["shared"]) for i in got["items"]], [
                ("Finance", "/", 0, False), ("budget.xlsx", "/", 0, True), ("HR", "/", 0, False),
                ("Payroll", "/Finance", 1, False), ("salaries.xlsx", "/Finance/Payroll", 2, True),
                ("notes.txt", "/Finance", 1, False), ("policy.docx", "/HR", 1, True)], sid)
            self.assertFalse(got["truncated"], sid)
            self.assertEqual(got["cut"], {"truncated": True, "names": ["Finance", "budget.xlsx"]}, sid)
            self.assertEqual(sorted((f["item"], f["path"], f["reason"]) for f in got["found"] if f["reason"]), [
                ("budget.xlsx", "/", "Organisation link"),
                ("salaries.xlsx", "/Finance/Payroll", "Everyone except external users")], sid)
            self.assertEqual(got["slept"], [5, 3, 7], f"{sid}: waits as Retry-After asks (delta 429, batch 503, request 429)")
            self.assertEqual(got["batchSizes"], [3, 3, 1], sid)   # the throttled batch is sent again, then only the throttled request
            self.assertEqual(got["manySizes"], [20, 5], sid)
            self.assertEqual(got["methods"], ["GET"], sid)
            self.assertEqual(got["bodies"], 0, sid)
            self.assertEqual(got["failed"], 1, f"{sid}: the 404 is counted, not dropped")


def read_file(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


# Sensitivity labels (v1.2.2): which drive items are sent to extractSensitivityLabels, and how its answer is read.
# The file types are the "extracting and displaying" list on Learn's "Enable sensitivity labels for files in SharePoint
# and OneDrive" page (checked 30 Nov 2026), plus PDF and MP4. The runner's list (web/live/runner.js) is held to it too.
LABEL_FIXTURE = os.path.join(ROOT, "tests", "fixtures", "label-items.json")
LABEL_FILE_TYPES = ["doc", "docx", "docm", "dot", "dotx", "dotm",
                    "xls", "xlt", "xla", "xlc", "xlm", "xlw", "xlsx", "xltx", "xlsm", "xltm", "xlam", "xlsb",
                    "ppt", "pot", "pps", "ppa", "pptx", "ppsx", "ppsxm", "potx", "ppam", "pptm", "potm", "ppsm",
                    "pdf", "mp4"]
LABEL_HELPERS = ["Get-FileExtension", "Get-LabelSkipReason", "Get-SensitivityLabelList", "Get-LabelReadProblem",
                 "Get-TenantSensitivityLabel", "ConvertTo-LabelCatalogue", "Get-LabelDisplayName"]
# Label names: the tenant's label list and the name each side shows for an ID (labelNames in web/live/runner.js).
LABEL_LIST_FIXTURE = os.path.join(ROOT, "tests", "fixtures", "label-list.json")
LABEL_NAMES_HARNESS = r"""
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:MGC_SCRIPT, [ref]$null, [ref]$null)
foreach ($name in 'Get-Field', 'ConvertTo-LabelCatalogue', 'Get-LabelDisplayName') {
    $fn = $ast.Find({ param($a) $a -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $a.Name -eq $name }, $true)
    . ([scriptblock]::Create($fn.Extent.Text))
}
Set-StrictMode -Version Latest
$raw = Get-Content -Raw $env:MGC_FIXTURE
$out = [ordered]@{}
foreach ($shape in 'psobject', 'hashtable') {
    $fx = if ($shape -eq 'hashtable') { $raw | ConvertFrom-Json -AsHashtable } else { $raw | ConvertFrom-Json }
    $cat = ConvertTo-LabelCatalogue @(Get-Field $fx 'value')
    $expected = Get-Field $fx 'expected'
    $ids = if ($expected -is [System.Collections.IDictionary]) { @($expected.Keys) } else { @($expected.PSObject.Properties.Name) }
    $out[$shape] = [ordered]@{}
    foreach ($id in $ids) { $out[$shape][$id] = Get-LabelDisplayName $id $cat }
}
$out['noList'] = Get-LabelDisplayName 'a1000000-0000-4000-8000-000000000001' $null
$out | ConvertTo-Json -Depth 4 -Compress -EscapeHandling EscapeNonAscii
"""
LABEL_HARNESS = r"""
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:MGC_SCRIPT, [ref]$null, [ref]$null)
foreach ($name in @('Get-Field') + ($env:MGC_HELPERS -split ',')) {
    $fn = $ast.Find({ param($a) $a -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $a.Name -eq $name }, $true)
    . ([scriptblock]::Create($fn.Extent.Text))
}
Set-StrictMode -Version Latest
$raw = Get-Content -Raw $env:MGC_FIXTURE
$out = [ordered]@{}
foreach ($shape in 'psobject', 'hashtable') {
    $fx = if ($shape -eq 'hashtable') { $raw | ConvertFrom-Json -AsHashtable } else { $raw | ConvertFrom-Json }
    $out[$shape] = [ordered]@{}
    foreach ($x in @(Get-Field $fx 'items')) {
        $item = Get-Field $x 'item'
        $out[$shape][(Get-Field $x 'id')] = @{ reason = Get-LabelSkipReason $item; ext = Get-FileExtension $item }
    }
    $answers = '[{"labels":[{"sensitivityLabelId":"a"}]},{"value":{"labels":[{"sensitivityLabelId":"b"}]}},{"labels":[],"value":{"labels":[{"sensitivityLabelId":"b"}]}},{}]'
    $parsed = if ($shape -eq 'hashtable') { $answers | ConvertFrom-Json -AsHashtable } else { $answers | ConvertFrom-Json }
    $out[$shape]['answers'] = @($parsed | ForEach-Object { , @(@(Get-SensitivityLabelList $_) | ForEach-Object { Get-Field $_ 'sensitivityLabelId' }) })
}
$out['problems'] = @(
    (Get-LabelReadProblem 'Response status code does not indicate success: 415 (Unsupported Media Type).' 'pdf'),
    (Get-LabelReadProblem 'Response status code does not indicate success: 415 (Unsupported Media Type).' 'docx'),
    (Get-LabelReadProblem 'Response status code does not indicate success: 423 (Locked).' 'docx'))
$out | ConvertTo-Json -Depth 6 -Compress -EscapeHandling EscapeNonAscii
"""
LABEL_SCRIPTS = ["label-copilot-readiness", "dlp-incident-triage"]


class LabelFiles(unittest.TestCase):
    def test_every_script_that_reads_labels_uses_the_shared_helpers(self):
        users = sorted(s["id"] for s in CURATED["scenarios"] if "extractSensitivityLabels" in code_only(read(s["id"])))
        self.assertEqual(users, sorted(LABEL_SCRIPTS))
        for name in LABEL_HELPERS:
            texts = {sid: function_text(read(sid), name) for sid in LABEL_SCRIPTS}
            self.assertTrue(all(texts.values()), name)
            self.assertEqual(len(set(texts.values())), 1, f"{name} differs between scripts")
        for sid in LABEL_SCRIPTS:
            code = code_only(read(sid))
            self.assertNotRegex(code, r"Get-Field \(Get-Field \$r 'value'\) 'labels'", f"{sid}: read labels with Get-SensitivityLabelList")
            self.assertIn("$skip = Get-LabelSkipReason", code, sid)
            self.assertLess(code.index("$skip = Get-LabelSkipReason"), code.index("/extractSensitivityLabels"), f"{sid}: check before calling")
        found = re.findall(r"'([a-z0-9]+)'", function_text(read(LABEL_SCRIPTS[0]), "Get-LabelSkipReason").split("$folder =")[0])
        self.assertEqual(found, LABEL_FILE_TYPES)

    def test_label_names_come_from_the_tenant_list(self):
        for sid in LABEL_SCRIPTS:
            code = code_only(read(sid))
            self.assertIn("SensitivityLabel.Read", connect_scopes(read(sid)), sid)
            self.assertNotIn("Get-MgSecurityDataSecurityAndGovernanceSensitivityLabel", code, f"{sid}: read the list with Invoke-MgGraphRequest")
            self.assertIn('Get-GraphCollection -Uri "$graph/v1.0/security/dataSecurityAndGovernance/sensitivityLabels"', code, sid)
            self.assertIn("Get-LabelDisplayName", code.split("function Get-LabelDisplayName")[1].split("Write-Information \"Done")[0], sid)
            self.assertIn("aren't shown, only their IDs. An admin needs to approve SensitivityLabel.Read", code, sid)
        self.assertIn("Get-GraphCollection", read("label-copilot-readiness"))
        self.assertNotIn("Microsoft.Graph.Security", read("label-copilot-readiness").split("<#")[0])   # no module it doesn't use

    @unittest.skipUnless(os.environ.get("MGC_SKIP_PWSH") != "1" and shutil.which("pwsh"), "PowerShell 7 is not installed")
    def test_saved_label_list(self):
        expected = json.loads(read_file(LABEL_LIST_FIXTURE))["expected"]
        for sid in LABEL_SCRIPTS:
            env = {**os.environ, "MGC_SCRIPT": script_path(sid), "MGC_FIXTURE": LABEL_LIST_FIXTURE}
            r = subprocess.run([shutil.which("pwsh"), "-NoProfile", "-NonInteractive", "-Command", LABEL_NAMES_HARNESS],
                               capture_output=True, text=True, timeout=120, env=env)
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            got = json.loads(r.stdout.strip().splitlines()[-1])
            for shape in ("psobject", "hashtable"):
                self.assertEqual(got[shape], expected, f"{sid} ({shape})")
            self.assertEqual(got["noList"], "")

    @unittest.skipUnless(os.environ.get("MGC_SKIP_PWSH") != "1" and shutil.which("pwsh"), "PowerShell 7 is not installed")
    def test_saved_items(self):
        expected = {x["id"]: x for x in json.loads(read_file(LABEL_FIXTURE))["items"]}
        for sid in LABEL_SCRIPTS:
            env = {**os.environ, "MGC_SCRIPT": script_path(sid), "MGC_FIXTURE": LABEL_FIXTURE, "MGC_HELPERS": ",".join(LABEL_HELPERS)}
            r = subprocess.run([shutil.which("pwsh"), "-NoProfile", "-NonInteractive", "-Command", LABEL_HARNESS],
                               capture_output=True, text=True, timeout=120, env=env)
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            got = json.loads(r.stdout.strip().splitlines()[-1])
            for shape in ("psobject", "hashtable"):
                for iid, x in expected.items():
                    self.assertEqual(got[shape][iid]["reason"] or None, x["expected"], f"{sid} ({shape}): {iid}")
                    self.assertEqual(got[shape][iid]["ext"], x["ext"], f"{sid} ({shape}): {iid}")
                self.assertEqual(got[shape]["answers"], [["a"], ["b"], [], []], f"{sid} ({shape})")
            pdf, docx, locked = got["problems"]
            self.assertEqual(pdf[0], "unsupported")
            self.assertIn("may be switched off in this tenant", pdf[1])
            self.assertNotIn("switched off", docx[1])
            self.assertEqual(locked[0], "locked")


class CsvDates(unittest.TestCase):
    def test_every_script_writes_dates_as_utc(self):
        for s in CURATED["scenarios"]:
            text = read(s["id"])
            self.assertIn("$rows | ConvertTo-CsvRow | Export-Csv", text, s["id"])
            self.assertIn("ToString('yyyy-MM-ddTHH:mm:ssZ', [cultureinfo]::InvariantCulture)", function_text(text, "ConvertTo-CsvRow") or "", s["id"])

    def test_downloads_hide_the_progress_line(self):
        for s in CURATED["scenarios"]:
            for line in code_only(read(s["id"])).splitlines():
                if re.search(r"-(OutFile|OutputFilePath)\b", line):
                    text = read(s["id"])
                    i = text.index(line)
                    self.assertIn("$ProgressPreference = 'SilentlyContinue'", text[max(0, i - 300):i], s["id"])
                    self.assertIn("finally { $ProgressPreference = $progress }", text[i:i + 600], s["id"])


@unittest.skipUnless(os.environ.get("MGC_SKIP_PWSH") != "1" and shutil.which("pwsh"), "PowerShell 7 is not installed")
class CsvDatesInPowerShell(unittest.TestCase):
    def test_dates_come_out_as_iso_utc(self):
        harness = r"""
$ErrorActionPreference = 'Stop'
[System.Threading.Thread]::CurrentThread.CurrentCulture = [cultureinfo]'en-GB'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:MGC_SCRIPT, [ref]$null, [ref]$null)
$fn = $ast.Find({ param($a) $a -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $a.Name -eq 'ConvertTo-CsvRow' }, $true)
. ([scriptblock]::Create($fn.Extent.Text))
$utc = [datetime]::SpecifyKind([datetime]'2026-03-24T16:16:00', 'Utc')
$row = [pscustomobject]@{ Name = 'a'; Utc = $utc; Local = $utc.ToLocalTime(); Bare = [datetime]::SpecifyKind($utc, 'Unspecified'); Offset = [datetimeoffset]::new($utc).ToOffset([timespan]::FromHours(2)); Text = '24/03/2026'; Empty = $null }
$row | ConvertTo-CsvRow | ConvertTo-Csv -NoTypeInformation | Select-Object -Last 1
"""
        env = {**os.environ, "MGC_SCRIPT": script_path("copilot-oversharing")}
        r = subprocess.run([shutil.which("pwsh"), "-NoProfile", "-NonInteractive", "-Command", harness],
                           capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        z = '"2026-03-24T16:16:00Z"'
        self.assertEqual(r.stdout.strip().splitlines()[-1], f'"a",{z},{z},{z},{z},"24/03/2026",')


def build_page_state():
    p = os.path.join(ROOT, "data", "graph-map.json")
    if not os.path.exists(p):
        return {}
    with open(p, encoding="utf-8") as f:
        return json.load(f).get("state") or {}


class StepSnippets(unittest.TestCase):
    def test_snippets_are_read_only(self):
        problems = []
        for s in CURATED["scenarios"]:
            for i, st in enumerate(s["steps"], 1):
                if "ps" in st:
                    problems += guard_problems(st["ps"], f"{s['id']} step {i}")
        self.assertEqual(problems, [])

    def test_every_read_step_has_powershell(self):
        """A step gets PowerShell unless it is outside Graph or changes data (psNote says which)."""
        missing = []
        for s in CURATED["scenarios"]:
            for i, st in enumerate(s["steps"], 1):
                if "ps" not in st and not st.get("psNote") and NODES[st["node"]].get("kind") != "gap":
                    missing.append(f"{s['id']} step {i}")
        self.assertEqual(missing, [])


class Embedding(unittest.TestCase):
    def test_build_embeds_scripts(self):
        sc = build_page.load_scripts(SCRIPTS)
        ids = {s["id"] for s in CURATED["scenarios"]}
        self.assertEqual(set(sc), ids)
        for sid, v in sc.items():
            self.assertTrue(v["text"].startswith("#Requires"))
            self.assertIn(v["status"], ("tested", "changed", "untested"), sid)
            self.assertRegex(v["text"].split("#>", 1)[0], r"(?m)^Tested: (not yet\. |\d{4}-\d{2}-\d{2})", sid)

    def test_missing_folder_is_fine(self):
        self.assertEqual(build_page.load_scripts(os.path.join(ROOT, "no-such-folder")), {})


def pwsh_ready():
    exe = shutil.which("pwsh")
    if not exe:
        return None
    r = subprocess.run([exe, "-NoProfile", "-Command", "if (Get-Module -ListAvailable Microsoft.Graph.Authentication) { 'yes' }"],
                       capture_output=True, text=True, timeout=120)
    return exe if "yes" in r.stdout else None


@unittest.skipUnless(os.environ.get("MGC_SKIP_PWSH") != "1" and pwsh_ready(),
                     "PowerShell 7 with Microsoft.Graph.Authentication is not installed")
class SdkChecks(unittest.TestCase):
    def test_cmdlets_parameters_and_analyser(self):
        r = subprocess.run([pwsh_ready(), "-NoProfile", "-File", os.path.join(ROOT, "tests", "check_scripts.ps1"), "-Root", ROOT],
                           capture_output=True, text=True, timeout=1800)
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(out["errors"], [], "\n".join(out["errors"]))
        self.assertGreater(out["checked"], 0)
        if out["analyzer"] != "ran":
            print("\n  note: PSScriptAnalyzer is not installed, so the analyser check was skipped", file=sys.stderr)


if __name__ == "__main__":
    unittest.main()
