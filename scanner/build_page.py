"""
Build the single-file page: web/template.html + graph-map.json -> dist/index.html.

The data is embedded in the page, so it works anywhere (static website,
SharePoint page, Claude artifact, a file opened from disk) with no API calls.

Before embedding, the sub-service structure is checked (see subservice_problems).
The build fails on any problem, so the expanding ring never has a branch with
nothing in it or a node it can't place. The one exception is a workload marked "planned": true, a
service added before its APIs are mapped, whose sub-services may still be empty. Pass --allow-unsorted to build anyway
when the only problem is nodes with no sub-service yet: the page then shows them
under a temporary "Unsorted" sub-service until a person files them.

Usage:
  python scanner/build_page.py --data data/graph-map.json --template web/template.html --out dist/index.html
"""
import argparse
import base64
import datetime
import hashlib
import json
import os
import re
import shutil

MARKER = "/*__GRAPH_DATA__*/null"
# The open service fans its sub-services over 160 degrees and an open sub-service needs room for 8 API bubbles. With
# more than 8 sub-services the open one's share runs out (MGC.check() finds overlaps at 9), so the build stops first.
MAX_SUBSERVICES = 8


class BuildError(ValueError):
    pass


def subservice_problems(graph_map: dict) -> tuple[list, list]:
    """Returns (errors, unsorted). errors are readable strings; unsorted lists the ids of nodes with no
    sub-service at all, which --allow-unsorted tolerates."""
    errors, unsorted = [], []
    subs, planned = {}, set()
    for w in graph_map.get("workloads", []):
        if w.get("planned"):
            planned.add(w["id"])
        seen = set()
        for s in w.get("subservices") or []:
            sid = s.get("id")
            if not sid or not s.get("label"):
                errors.append(f"{w['id']}: every sub-service needs an id and a label")
            if sid in seen:
                errors.append(f"{w['id']}: sub-service id '{sid}' is used twice")
            seen.add(sid)
        if not seen:
            errors.append(f"{w['id']}: workload has no sub-services")
        if len(seen) > MAX_SUBSERVICES:
            errors.append(f"{w['id']}: {len(seen)} sub-services, but the ring fits at most {MAX_SUBSERVICES} "
                          f"(merge some, or change layoutExplore() in web/template.html and rerun MGC.check())")
        subs[w["id"]] = seen
    used = set()
    for n in graph_map.get("nodes", []):
        ss = n.get("subservice")
        if not ss:
            unsorted.append(n["id"])
        elif ss not in subs.get(n.get("workload"), set()):
            errors.append(f"{n['id']}: sub-service '{ss}' is not in its workload '{n.get('workload')}'")
        else:
            used.add((n["workload"], ss))
    for wid, seen in subs.items():
        if wid in planned:   # a planned service shows its sub-services before anything is mapped in them
            continue
        for sid in sorted(seen - {None}):
            if (wid, sid) not in used:
                errors.append(f"{wid}: sub-service '{sid}' has no nodes")
    return errors, unsorted


def placement_problems(graph_map: dict) -> list:
    """The completeness rule: every v1.0 type in an area listed in data/placement.json must be on the map
    (as an entry, a folded variant or a curated node). scan.py records what no rule placed in state.placement."""
    rep = (graph_map.get("state") or {}).get("placement")
    if not rep:
        return []
    errors = list(rep.get("rules") or [])
    if rep.get("missing"):
        errors.append(rep["missing"])
    if rep.get("unplaced"):
        errors.append(f"{len(rep['unplaced'])} v1.0 type(s) in {', '.join(rep['areas'])} not placed: "
                      f"{', '.join(t.rsplit('.', 1)[-1] for t in rep['unplaced'])} (add a rule to data/placement.json)")
    return errors


def validate(graph_map: dict, allow_unsorted: bool = False) -> list:
    """Raises BuildError if the sub-service structure or the placement rule is broken. Returns the unsorted node ids."""
    errors, unsorted = subservice_problems(graph_map)
    errors += placement_problems(graph_map)
    if unsorted and not allow_unsorted:
        errors.append(f"no sub-service: {', '.join(unsorted)} (set node.subservice in curated.json, "
                      f"or build with --allow-unsorted to show them under 'Unsorted')")
    if errors:
        raise BuildError("sub-service or placement check failed:\n  " + "\n  ".join(errors))
    return unsorted


TESTED_LINE_RX = re.compile(r"^Tested:.*$", re.M)
TESTED_FIELDS = {"tested", "sha256", "environment"}
TESTED_ENVIRONMENTS = {"dev tenant"}   # never a tenant name, tenant ID, domain or user
SCRIPT_NAME_RX = re.compile(r"^[a-z0-9][a-z0-9-]*\.ps1$")
# What the page and the downloaded script say for each status (see script_status).
STATUS_LINE = {
    "tested": "Ran end to end in a dev tenant with the read permissions listed. Results may differ in your tenant.",
    "changed": "Tested {date}, but the script has changed since. Read it before you run it.",
    "untested": "Written from Microsoft Learn but not yet run end to end. Read it before you run it.",
}


def script_hash(path: str) -> str:
    """SHA-256 of a scenario script as recorded in scripts/tested.json. Line endings are made LF first, so a Windows
    checkout (CRLF) and the Actions runner (LF) give the same hash for the same script."""
    with open(path, "rb") as f:
        data = f.read()
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def load_tested(path: str, folder: str | None = None) -> dict:
    """scripts/tested.json: {"<scenario-id>.ps1": {"tested": "YYYY-MM-DD", "sha256": "<64 hex>", "environment": "dev tenant"}}.
    The owner adds an entry with tools/record-test.py after running a script in their dev tenant. Any other field, or a
    value that isn't exactly that shape, fails the build, so a tenant name, ID, domain or user can never be recorded.
    A missing file means nothing has been tested."""
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            rec = json.load(f)
    except (OSError, ValueError) as e:
        raise BuildError(f"cannot read {path}: {e}")
    if not isinstance(rec, dict):
        raise BuildError(f"{path} must be an object of script name -> test record")
    errors = []
    for name, v in rec.items():
        if not SCRIPT_NAME_RX.match(name):
            errors.append(f"'{name}' is not a script file name (<scenario-id>.ps1)")
        elif folder and not os.path.exists(os.path.join(folder, name)):
            errors.append(f"'{name}' is not in {folder}")
        if not isinstance(v, dict):
            errors.append(f"{name}: must be an object with tested, sha256 and environment")
            continue
        if set(v) != TESTED_FIELDS:
            extra, missing = sorted(set(v) - TESTED_FIELDS), sorted(TESTED_FIELDS - set(v))
            errors.append(f"{name}: " + "; ".join(([f"field(s) not allowed: {', '.join(extra)}"] if extra else []) +
                                                 ([f"missing: {', '.join(missing)}"] if missing else [])))
            continue
        t = v["tested"]
        try:
            ok = isinstance(t, str) and bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", t)) and bool(datetime.date.fromisoformat(t))
        except ValueError:
            ok = False
        if not ok:
            errors.append(f"{name}: tested '{t}' is not a date (YYYY-MM-DD)")
        if not (isinstance(v["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", v["sha256"])):
            errors.append(f"{name}: sha256 must be 64 lower-case hex characters")
        if v["environment"] not in TESTED_ENVIRONMENTS:
            errors.append(f"{name}: environment must be one of {', '.join(sorted(TESTED_ENVIRONMENTS))} "
                          f"(never a tenant name, tenant ID, domain or user)")
    if errors:
        raise BuildError(f"{path} check failed:\n  " + "\n  ".join(errors))
    return rec


def script_status(name: str, digest: str, tested: dict) -> dict:
    """tested: the entry's hash matches the script; changed: there is an entry but the script has changed since;
    untested: no entry."""
    rec = tested.get(name)
    if not rec:
        return {"status": "untested", "line": STATUS_LINE["untested"]}
    date = release_date(rec["tested"])
    st = "tested" if rec["sha256"] == digest else "changed"
    return {"status": st, "tested": rec["tested"], "testedText": date, "line": STATUS_LINE[st].format(date=date)}


def status_comment(st: dict) -> str:
    """The script header's Tested: line in the downloaded copy, so the status travels with the file."""
    if st["status"] == "tested":
        return f"Tested: {st['tested']}. {st['line']}"
    if st["status"] == "changed":
        return f"Tested: {st['tested']}, but the script has changed since. Read it before you run it."
    return f"Tested: not yet. {st['line']}"


def load_scripts(folder: str, tested_path: str | None = None) -> dict:
    """The read-only scenario scripts (scripts/scenarios/<scenario-id>.ps1), embedded so the page can offer them as
    downloads without fetching anything. Each gets a test status from scripts/tested.json (next to the folder unless
    tested_path is given) and its header's Tested: line is replaced with that status in the embedded copy.
    A missing folder gives {} (the Azure Function package has no scripts), and the page then shows no download links."""
    out = {}
    if not os.path.isdir(folder):
        return out
    tested = load_tested(tested_path or os.path.join(os.path.dirname(os.path.abspath(folder)), "tested.json"), folder)
    for name in sorted(os.listdir(folder)):
        if name.endswith(".ps1"):
            path = os.path.join(folder, name)
            with open(path, encoding="utf-8") as f:
                text = f.read()
            st = script_status(name, script_hash(path), tested)
            head, sep, rest = text.partition("#>")
            if TESTED_LINE_RX.search(head):
                text = TESTED_LINE_RX.sub(lambda m: status_comment(st), head, count=1) + sep + rest
            out[name[:-4]] = {"text": text, **st}
    return out


VERSION_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "version.json")
SEMVER_RX = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")


def load_version(path: str = VERSION_FILE) -> dict:
    """The app version, kept in one file (data/version.json): {"version": "0.10.0", "released": "2026-11-28"}.
    It goes into the header, the About popup and the footer through the {{version}} and {{released}} markers."""
    try:
        with open(path, encoding="utf-8") as f:
            app = json.load(f)
    except (OSError, ValueError) as e:
        raise BuildError(f"cannot read the app version from {path}: {e}")
    v, rel = str(app.get("version", "")), str(app.get("released", ""))
    if not SEMVER_RX.match(v):
        raise BuildError(f"{path}: version '{v}' is not semantic versioning (for example 0.10.0)")
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", rel):
        raise BuildError(f"{path}: released '{rel}' is not a date (YYYY-MM-DD)")
    # Optional: the 90-second tour video. Empty means the phone screen shows only the still of the ring. The page
    # links to it in a new tab and never embeds it, so the Content Security Policy needs no frame source for it.
    tour = str(app.get("tourVideoUrl") or "")
    if tour and not re.fullmatch(r"https://[^\s\"'<>]+", tour):
        raise BuildError(f"{path}: tourVideoUrl '{tour}' must be empty or an https:// address")
    return {"version": v, "released": rel, "tourVideoUrl": tour}


def release_date(iso: str) -> str:
    """2026-11-28 -> 28 Nov 2026, the way the page writes dates."""
    y, m, d = (int(x) for x in iso.split("-"))
    return f"{d} {'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()[m - 1]} {y}"


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ---------------- Phase 8: live read-only runner ----------------
# The runner's code (web/live), MSAL (vendor/msal-browser, pinned), the shared read-only allow list
# (scripts/allowlist.json) and the sample responses (data/samples/<scenario-id>/step-<n>.json) are built into the
# page, so it still makes no network calls until someone chooses to sign in. See docs/live-runner.md.
LIVE_MARKER = "/*__LIVE_CODE__*/"
MSAL_MARKER = "/*__MSAL__*/"
CSP_MARKER = "{{csp}}"
LIVE_FILES = ("guard.js", "runner.js", "ui.js")
MSAL_VERSION = "5.29.1"
# Pages that may sign in: each must be registered as a single-page application redirect URI (<page>auth.html) in the
# person's own app registration. Anywhere else (a file, an artifact, another host) the Run page offers sample data only.
LIVE_ORIGINS = ["https://thatm365guy.github.io/M365-Graph-Cartographer/", "http://localhost:8765/"]
AUTH_PAGE = "auth.html"
CSP_CONNECT = "https://login.microsoftonline.com https://graph.microsoft.com"

SCOPE_RX = re.compile(r"^[A-Za-z][A-Za-z0-9-]*(\.[A-Za-z0-9-]+)*\.Read(\.All)?$")
# whole words between dots or hyphens, as in web/live/guard.js (RecordsManagement.Read.All is read-only)
WRITE_WORDS = re.compile(r"(^|[.-])(ReadWrite|Write|Send|Manage|FullControl|Create|Delete|Update)([.-]|$)", re.I)
PLACEHOLDER_RX = re.compile(r"\{([A-Za-z0-9_.]+)\}")
LIVE_KEYS = {"says", "scopes", "whyScope", "caveat", "input", "from", "calls", "columns", "counts", "carry", "skip", "notes",
             "derive", "unique", "show", "skipWhen", "lookup"}
# The rules a live block can apply to its rows (live.derive); the same names as RULES in web/live/runner.js.
DERIVE_RULES = {"broadPermission", "grantedTo", "stripHighlights", "siteOf", "fileExtension", "labelSkipReason", "sensitivityLabels",
                "labelNames"}
LOOKUP_KEYS = {"method", "url", "rows", "as", "pages", "what", "scopes", "optional", "missing", "failNote"}
CALL_KEYS = {"method", "url", "body", "rows", "as", "batch", "pages", "pageBy", "format", "what", "keepEmpty", "perItemErrors", "notes"}
CARRY_KEYS = {"name", "key", "label", "keep", "tick", "max", "help", "tickOnly"}


def _where_ok(w) -> bool:
    """A `where`: {field, is} or {field, exists}, or a non-empty list of them (all must hold)."""
    if isinstance(w, list):
        return bool(w) and all(_where_ok(x) for x in w)
    return isinstance(w, dict) and "field" in w and set(w) <= {"field", "is", "exists"}


def notes_ok(notes) -> bool:
    """`notes` maps an HTTP status to plain text, or to a list of {when, text} tried in order ({text} alone is the fallback)."""
    if not isinstance(notes, dict):
        return False
    for k, v in notes.items():
        if not re.fullmatch(r"\d{3}", str(k)):
            return False
        if isinstance(v, str):
            continue
        if not (isinstance(v, list) and v and all(isinstance(x, dict) and isinstance(x.get("text"), str) and set(x) <= {"when", "text"}
                                                  and ("when" not in x or _where_ok(x["when"])) for x in v)):
            return False
    return True


def load_allowlist(root: str = ROOT) -> dict:
    with open(os.path.join(root, "scripts", "allowlist.json"), encoding="utf-8") as f:
        return json.load(f)


def post_patterns(allow: dict) -> list:
    """The POST calls on the read-only allow list as regexes over the path after /v1.0 or /beta ({x} = one segment).
    The same rule as postRules() in web/live/guard.js."""
    out = []
    for v in (allow.get("uris") or {}).values():
        if v.get("runner") is False:   # for the scenario scripts only: the page never sends it
            continue
        m = re.match(r"^\s*([A-Z]+)\s+(/\S*)\s*$", str(v.get("call", "")))
        if m and m.group(1) == "POST":
            parts = ["[^/]+" if re.fullmatch(r"\{[^}]+\}", s) else re.escape(s) for s in m.group(2).split("/")]
            out.append(re.compile("^" + "/".join(parts) + "$"))
    return out


def _strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, list):
        for x in v:
            yield from _strings(x)
    elif isinstance(v, dict):
        for x in v.values():
            yield from _strings(x)


def live_problems(graph_map: dict, allow: dict) -> list:
    """Schema check for the `live` blocks on scenario steps and the liveScenarios list. Fails on a malformed block,
    a request that isn't GET or an allowed read-only POST, or a scope that doesn't end .Read or .Read.All."""
    errors = []
    scen = {s.get("id"): s for s in graph_map.get("scenarios", [])}
    posts = post_patterns(allow)
    listed = graph_map.get("liveScenarios", [])
    if not isinstance(listed, list) or not all(isinstance(x, str) for x in listed):
        return ["liveScenarios must be a list of scenario ids"]
    for sid in listed:
        if sid not in scen:
            errors.append(f"liveScenarios: '{sid}' is not a scenario")
        elif not any(isinstance(st.get("live"), dict) and st["live"].get("calls") for st in scen[sid].get("steps", [])):
            errors.append(f"liveScenarios: '{sid}' has no step with a live block that makes a call")
    for s in graph_map.get("scenarios", []):
        carries = set()
        for i, st in enumerate(s.get("steps", []), 1):
            lv = st.get("live")
            if lv is None:
                continue
            where = f"{s.get('id')} step {i} live"
            if not isinstance(lv, dict):
                errors.append(f"{where}: must be an object")
                continue
            errors += [f"{where}: unknown field '{k}'" for k in sorted(set(lv) - LIVE_KEYS)]
            if not isinstance(lv.get("says"), str) or not lv["says"].strip():
                errors.append(f"{where}: 'says' (one plain sentence on what the step does and doesn't do) is required")
            for k in ("whyScope", "caveat"):
                if k in lv and not isinstance(lv[k], str):
                    errors.append(f"{where}: '{k}' must be text")
            calls = lv.get("calls") or []
            if not isinstance(calls, list):
                errors.append(f"{where}: 'calls' must be a list")
                calls = []
            if not calls and not lv.get("skip"):
                errors.append(f"{where}: needs 'calls', or 'skip' for a step that only changes data")
            scopes = lv.get("scopes")
            if calls:
                if not isinstance(scopes, list) or not scopes:
                    errors.append(f"{where}: 'scopes' must list the delegated permissions the calls need")
                else:
                    errors += [f"{where}: scope '{x}' is not read-only (only names ending .Read or .Read.All)"
                               for x in scopes if not isinstance(x, str) or not SCOPE_RX.fullmatch(x) or WRITE_WORDS.search(x)]
            names = {"input"}
            frm = lv.get("from")
            if frm is not None:
                if not isinstance(frm, dict) or set(frm) != {"carry", "as"} or not all(isinstance(x, str) for x in frm.values()):
                    errors.append(f"{where}: 'from' must be {{\"carry\": <name>, \"as\": <name>}}")
                else:
                    if frm["carry"] not in carries:
                        errors.append(f"{where}: carries '{frm['carry']}' but no earlier step carries it forward")
                    names.add(frm["as"])
            derive = lv.get("derive", [])
            if not isinstance(derive, list):
                errors.append(f"{where}: 'derive' must be a list")
                derive = []
            before, bad = set(), set()
            for d in derive:
                frm_ok = isinstance(d, dict) and (isinstance(d.get("from"), str)
                                                  or (isinstance(d.get("from"), list) and d["from"] and all(isinstance(x, str) for x in d["from"])))
                ok = (isinstance(d, dict) and {"as", "rule", "from"} <= set(d) <= {"as", "rule", "from", "before"} and frm_ok
                      and all(isinstance(d[k], str) for k in ("as", "rule")) and d.get("before", True) is True)
                if not ok:
                    errors.append(f"{where}: each 'derive' entry is {{as, rule, from}}, with before: true for one that runs before the calls")
                    bad.add(id(d))
                elif d["rule"] not in DERIVE_RULES:
                    errors.append(f"{where}: derive rule '{d['rule']}' is not one the runner has ({', '.join(sorted(DERIVE_RULES))})")
                    bad.add(id(d))
                elif d.get("before"):
                    if any(f.split(".")[0].split("[")[0] not in names for f in ([d["from"]] if isinstance(d["from"], str) else d["from"])):
                        errors.append(f"{where}: derive '{d['as']}' runs before the calls, so it can only read what the step has then")
                    elif not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", d["as"]) or d["as"] in names:
                        errors.append(f"{where}: derive 'as' must be a new name, not '{d['as']}'")
                    else:
                        names.add(d["as"])
                        before.add(d["as"])
            if "skipWhen" in lv and lv["skipWhen"] not in before:
                errors.append(f"{where}: 'skipWhen' names a field from a derive entry with before: true")
            lk = lv.get("lookup")
            if lk is not None:
                lk_ok = (isinstance(lk, dict) and {"method", "url", "as", "scopes", "missing", "failNote"} <= set(lk) <= LOOKUP_KEYS
                         and lk["method"] == "GET" and isinstance(lk["url"], str) and re.fullmatch(r"/(v1\.0|beta)/[^\s{}]+", lk["url"])
                         and isinstance(lk["as"], str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", lk["as"]) and lk["as"] not in names
                         and isinstance(lk["scopes"], list) and lk["scopes"] and all(isinstance(x, str) for x in lk["scopes"])
                         and isinstance(lk["missing"], str) and isinstance(lk["failNote"], str)
                         and (("pages" not in lk) or (isinstance(lk["pages"], int) and 1 <= lk["pages"] <= 20))
                         and isinstance(lk.get("optional", False), bool))
                if not lk_ok:
                    errors.append(f"{where}: 'lookup' is {{method: GET, url, as, scopes, missing, failNote}} (and may have rows, pages, what, optional), "
                                  "with an address under /v1.0/ or /beta/ and no placeholders")
                elif not isinstance(scopes, list) or not set(lk["scopes"]) <= set(scopes):
                    errors.append(f"{where}: the lookup's scopes must also be in the step's 'scopes', so the how-to and the guard see them")
                else:
                    names.add(lk["as"])
            for j, c in enumerate(calls, 1):
                cw = f"{where} call {j}"
                if not isinstance(c, dict):
                    errors.append(f"{cw}: must be an object")
                    continue
                errors += [f"{cw}: unknown field '{k}'" for k in sorted(set(c) - CALL_KEYS)]
                method, url = c.get("method"), c.get("url")
                if not isinstance(url, str) or not re.fullmatch(r"/(v1\.0|beta)/\S+", url):   # fullmatch: no trailing newline
                    errors.append(f"{cw}: 'url' must start with /v1.0/ or /beta/")
                    url = ""
                path = re.sub(r"^/(v1\.0|beta)", "", url.split("?", 1)[0])
                if method == "GET":
                    if "body" in c:
                        errors.append(f"{cw}: a GET has no body")
                elif method == "POST":
                    if c.get("batch"):
                        errors.append(f"{cw}: only GET calls can be batched")
                    if not any(p.match(PLACEHOLDER_RX.sub("x", path)) for p in posts):
                        errors.append(f"{cw}: POST {path} is not on the read-only allow list (scripts/allowlist.json)")
                else:
                    errors.append(f"{cw}: method '{method}' is not allowed (GET, or POST on the read-only allow list)")
                if not isinstance(c.get("as"), str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", c.get("as") or ""):
                    errors.append(f"{cw}: 'as' (the name each result is known by) is required")
                for txt in [url, *(_strings(c.get("body")))]:
                    for ph in PLACEHOLDER_RX.findall(txt):
                        if ph.split(".")[0] not in names:
                            errors.append(f"{cw}: placeholder {{{ph}}} names nothing this step has")
                        if ph == "input" and not isinstance(lv.get("input"), dict):
                            errors.append(f"{cw}: uses {{input}} but the step has no 'input'")
                if "pages" in c and not (isinstance(c["pages"], int) and 1 <= c["pages"] <= 20):
                    errors.append(f"{cw}: 'pages' must be a whole number from 1 to 20")
                if c.get("pageBy") not in (None, "search"):
                    errors.append(f"{cw}: 'pageBy' can only be 'search'")
                if c.get("format") not in (None, "csv"):
                    errors.append(f"{cw}: 'format' can only be 'csv'")
                if "notes" in c and not notes_ok(c["notes"]):
                    errors.append(f"{cw}: 'notes' maps an HTTP status (such as 404) to plain text, or to a list of {{when, text}}")
                names.add(c.get("as"))
            for d in derive:
                if id(d) in bad or d.get("before"):
                    continue
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", d["as"]) or d["as"] in names:
                    errors.append(f"{where}: derive 'as' must be a new name, not '{d['as']}'")
                else:
                    names.add(d["as"])
            if "unique" in lv and not (isinstance(lv["unique"], str) and lv["unique"]):
                errors.append(f"{where}: 'unique' is the path of the value that makes a row unique")
            show = lv.get("show")
            if show is not None and not (isinstance(show, dict) and show and set(show) <= {"where", "empty"}
                                         and ("where" not in show or _where_ok(show["where"])) and isinstance(show.get("empty", ""), str)):
                errors.append(f"{where}: 'show' is {{where, empty}}: the rows the table and export show, and what to say when none match")
            if calls:
                cols = lv.get("columns")
                if not isinstance(cols, list) or not cols or not all(isinstance(x, dict) and x.get("label") and x.get("from") for x in cols):
                    errors.append(f"{where}: 'columns' must list {{label, from}} field mappings")
                if not isinstance(lv.get("counts", []), list) or not all(isinstance(x, dict) and x.get("label") for x in lv.get("counts", [])):
                    errors.append(f"{where}: 'counts' must list {{label}} headline counts")
            skip = lv.get("skip") or []
            if not isinstance(skip, list):
                errors.append(f"{where}: 'skip' must be a list")
                skip = []
            for k in skip:
                if not (isinstance(k, dict) and k.get("what") and k.get("why")):
                    errors.append(f"{where}: each 'skip' entry needs 'what' and 'why'")
            if not notes_ok(lv.get("notes") or {}):
                errors.append(f"{where}: 'notes' maps an HTTP status (such as 403) to plain text, or to a list of {{when, text}}")
            cr = lv.get("carry")
            if cr is not None:
                if not isinstance(cr, dict) or not {"name", "key", "keep"} <= set(cr) or set(cr) - CARRY_KEYS or not isinstance(cr["name"], str):
                    errors.append(f"{where}: 'carry' needs name, key and keep (and may have label, tick, max, help, tickOnly)")
                else:
                    carries.add(cr["name"])
                    only = cr.get("tickOnly")
                    if only is not None and not (isinstance(only, dict) and set(only) == {"label", "rule"} and isinstance(only["label"], str)
                                                 and only["label"].strip() and only["rule"] in DERIVE_RULES):
                        errors.append(f"{where}: carry 'tickOnly' is {{label, rule}}, with a rule the runner has")
    return errors


def load_samples(graph_map: dict, root: str = ROOT) -> dict:
    """{scenario-id: {step index: [rules]}} for every live step of every scenario on liveScenarios."""
    out = {}
    scen = {s["id"]: s for s in graph_map.get("scenarios", [])}
    for sid in graph_map.get("liveScenarios", []):
        steps = {}
        for i, st in enumerate(scen.get(sid, {}).get("steps", [])):
            if not (st.get("live") or {}).get("calls"):
                continue
            p = os.path.join(root, "data", "samples", sid, f"step-{i + 1}.json")
            try:
                with open(p, encoding="utf-8") as f:
                    steps[str(i)] = json.load(f)["responses"]
            except (OSError, ValueError, KeyError) as e:
                raise BuildError(f"{sid} step {i + 1} has a live block but no usable sample file {p}: {e}")
        out[sid] = steps
    return out


def load_live(root: str = ROOT) -> dict:
    """The runner's code, the pinned MSAL bundle and redirect bridge, and the allow list."""
    code = []
    for name in LIVE_FILES:
        with open(os.path.join(root, "web", "live", name), encoding="utf-8") as f:
            code.append(f"/* ---- web/live/{name} ---- */\n" + f.read())
    vend = os.path.join(root, "vendor", "msal-browser", MSAL_VERSION)
    with open(os.path.join(vend, "msal-browser.min.js"), encoding="utf-8") as f:
        msal = f.read()
    with open(os.path.join(vend, "msal-redirect-bridge.min.js"), encoding="utf-8") as f:
        bridge = f.read()
    for name, text in [*zip(LIVE_FILES, code), ("msal-browser.min.js", msal), ("msal-redirect-bridge.min.js", bridge)]:
        if re.search(r"</script|<!--", text, re.I):
            raise BuildError(f"{name} contains '</script' or '<!--', which would break the inline <script>")
    return {"code": "\n".join(code), "msal": msal, "bridge": bridge, "allow": load_allowlist(root)}


def csp_hash(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode("ascii") + "'"


def page_csp(html: str) -> str:
    """The Content Security Policy for the page: inline scripts and the <style> block by hash (no 'unsafe-inline';
    the page has no style="" attributes), data: images for the favicon, and connections only to Microsoft sign-in and
    Microsoft Graph. frame-src covers MSAL's silent sign-in frame, which returns to auth.html on the same site."""
    scripts = [csp_hash(m) for m in re.findall(r"<script>(.*?)</script>", html, re.S)]
    styles = [csp_hash(m) for m in re.findall(r"<style>(.*?)</style>", html, re.S)]
    return ("default-src 'none'; "
            f"script-src {' '.join(scripts)}; style-src {' '.join(styles)}; img-src 'self' data:; "
            f"connect-src {CSP_CONNECT}; frame-src 'self' https://login.microsoftonline.com; "
            "base-uri 'none'; form-action 'none'; object-src 'none'")


def render_auth(bridge: str) -> str:
    """auth.html: the redirect page MSAL's pop-up returns to. It runs only MSAL's redirect bridge, which hands the
    sign-in response to the MGC tab and closes the pop-up."""
    run = ("msalRedirectBridge.broadcastResponseToMainFrame().catch(function(){document.getElementById('m').textContent="
           "'This page only finishes a sign-in started from M365 Graph Cartographer. You can close it.';});")
    csp = (f"default-src 'none'; script-src {csp_hash(bridge)} {csp_hash(run)}; "
           "base-uri 'none'; form-action 'none'; object-src 'none'")
    return ('<!DOCTYPE html>\n<html lang="en-GB">\n<head>\n<meta charset="utf-8">\n'
            f'<meta http-equiv="Content-Security-Policy" content="{csp}">\n'
            '<meta name="referrer" content="no-referrer">\n<title>M365 Graph Cartographer: finishing sign-in</title>\n</head>\n<body>\n'
            '<p id="m">Finishing sign-in for M365 Graph Cartographer. This window closes by itself.</p>\n'
            f"<script>{bridge}</script>\n<script>{run}</script>\n</body>\n</html>\n")


# ---------------- link previews ----------------
# social-preview.png is the one file served next to index.html and auth.html. The page never loads it: only the
# og:image tag names it, for link previews on LinkedIn, Teams, Slack and the like. tools/build_preview.py makes it
# (and its source, assets/social-preview.svg) from the start ring once per release; the build only copies it.
PREVIEW_NAME = "social-preview.png"
PREVIEW_SRC = os.path.join(ROOT, "assets", PREVIEW_NAME)


def head_values(graph_map: dict) -> dict:
    """Counts the page head and the phone screen quote, so their text never goes stale."""
    return {"scenarios": len(graph_map.get("scenarios", [])), "services": len(graph_map.get("workloads", []))}


def render(template: str, graph_map: dict, allow_unsorted: bool = False, scripts: dict | None = None,
           app: dict | None = None, live: dict | None = None) -> str:
    if "nodes" in graph_map:
        validate(graph_map, allow_unsorted)
    app = app or load_version()
    # before the data goes in, so text in the data can never be taken for a marker
    template = template.replace("{{version}}", app["version"]).replace("{{released}}", release_date(app["released"]))
    for k, v in head_values(graph_map).items():   # the link-preview tags and the phone screen quote the data's own counts
        template = template.replace("{{" + k + "}}", str(v))
    data = {k: v for k, v in graph_map.items() if k != "state"}
    data["site"] = {"tourVideoUrl": app.get("tourVideoUrl", "")}
    if scripts:
        data["scripts"] = scripts
    has_live = LIVE_MARKER in template
    if has_live:
        live = live or load_live()
        errs = live_problems(graph_map, live["allow"])
        if errs:
            raise BuildError("live runner check failed:\n  " + "\n  ".join(errs))
        data["live"] = {"allow": {"uris": live["allow"].get("uris", {})}, "samples": load_samples(graph_map),
                        "origins": LIVE_ORIGINS, "authPage": AUTH_PAGE, "msal": MSAL_VERSION}
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    # keep the JSON from closing the <script> element early
    payload = payload.replace("</", "<\\/").replace("<!--", "<\\!--")
    if MARKER not in template:
        raise ValueError(f"template is missing the data marker {MARKER}")
    if has_live:
        template = template.replace(LIVE_MARKER, live["code"], 1)
        if MSAL_MARKER not in template:
            raise ValueError(f"template is missing the MSAL marker {MSAL_MARKER}")
        template = template.replace(MSAL_MARKER, live["msal"], 1)
    html = template.replace(MARKER, payload, 1)
    if CSP_MARKER in html:
        if re.search(r"<[a-z][^>]*\sstyle\s*=", html, re.I):
            raise BuildError("the page has a style=\"\" attribute, which its Content Security Policy blocks "
                             "(use a class, or set el.style from script)")
        html = html.replace(CSP_MARKER, page_csp(html), 1)   # the marker sits in <head>, outside every script
    return html


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data/graph-map.json")
    ap.add_argument("--template", default="web/template.html")
    ap.add_argument("--out", default="dist/index.html")
    ap.add_argument("--scripts", default="scripts/scenarios", help="folder of scenario scripts to embed (missing is fine)")
    ap.add_argument("--tested", default=None, help="the script test record (default: tested.json next to the scripts folder)")
    ap.add_argument("--preview", default=PREVIEW_SRC, help="the link-preview image to copy next to the page (missing is fine)")
    ap.add_argument("--allow-unsorted", action="store_true",
                    help="build even if some nodes have no sub-service (shown under 'Unsorted')")
    ap.add_argument("--version-file", default=VERSION_FILE, help="the app version (default data/version.json)")
    a = ap.parse_args(argv)
    with open(a.template, encoding="utf-8") as f:
        template = f.read()
    with open(a.data, encoding="utf-8") as f:
        graph_map = json.load(f)
    try:
        live = load_live() if LIVE_MARKER in template else None
        html = render(template, graph_map, a.allow_unsorted, load_scripts(a.scripts, a.tested), load_version(a.version_file), live)
    except BuildError as e:
        raise SystemExit(f"build_page: {e}")
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(html)
    out_dir = os.path.dirname(os.path.abspath(a.out))
    if a.preview and os.path.exists(a.preview) and os.path.abspath(a.preview) != os.path.join(out_dir, PREVIEW_NAME):
        shutil.copyfile(a.preview, os.path.join(out_dir, PREVIEW_NAME))
    if live:   # the pop-up sign-in returns to this page, next to index.html
        with open(os.path.join(os.path.dirname(os.path.abspath(a.out)), AUTH_PAGE), "w", encoding="utf-8") as f:
            f.write(render_auth(live["bridge"]))
    unsorted = subservice_problems(graph_map)[1]
    print(f"wrote {a.out} ({len(html) // 1024} KB, v{load_version(a.version_file)['version']})" + (f"; unsorted: {', '.join(unsorted)}" if unsorted else ""))


if __name__ == "__main__":
    main()
