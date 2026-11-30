# Changelog

What changed in each release of M365 Graph Cartographer. Versions follow [semantic versioning](https://semver.org/); the number lives in `data/version.json`.

## 1.2.3 (30 November 2026)

### New

- **Label names, step 4.** A new **Label** column shows each file's label by name, as "Parent / Label" for a sublabel, beside the **Label ID** column. Export CSV keeps both. The names come from the tenant's label list, read once per run (`GET /security/dataSecurityAndGovernance/sensitivityLabels`, delegated SensitivityLabel.Read, which always needs admin consent). An ID that isn't in the list shows as "Unknown label (<id>)". If the list can't be read, the step still runs: it shows the IDs, "Name not read" in the Label column, and one line saying an admin needs to approve SensitivityLabel.Read. The step's own permission prompt still asks only for Files.Read.All.
- **Label names in the scripts.** `label-copilot-readiness.ps1` (step 1 now reads the list with `Invoke-MgGraphRequest`, so it no longer needs the Microsoft.Graph.Security module) and `dlp-incident-triage.ps1` (which adds SensitivityLabel.Read to its scopes) show the same names, following `@odata.nextLink`. Their CSV files have a Label column beside the label ID.

### Changed

- **Labels, step 4.** Skipped files and folders now stay in the order they were ticked in step 3, among the files that were read, instead of all coming at the end. The table shows the first 200 rows, so before, most skipped rows only appeared in Export CSV.

## 1.2.2 (30 November 2026)

Fixes from a tenant run of step 4 (sensitivity labels) of the Copilot oversharing check.

### Fixed

- **Labels that were read didn't show.** `extractSensitivityLabels` answers `{"labels": [...]}` at the top level, not inside the `value` wrapper Learn's example shows, so files whose labels were read never reached the table or the counts. The Run page, the label readiness script and the DLP triage script now read `labels`, and `value.labels` only when `labels` is missing. The sample data now has the real shape, so sample mode would have caught it.
- **Files that can't carry a label are no longer sent.** Step 4 sends only Word, Excel and PowerPoint files (the types Learn lists for extracting and displaying a label in SharePoint and OneDrive), PDF and MP4. Folders and other file types appear as rows that say "Skipped: folder" or "Skipped: this file type can't carry a sensitivity label", with a new **Skipped** count, and no request is sent for them. The label readiness and DLP triage scripts check the same list first.
- **A 415 on a PDF or MP4** says that label support for that file type may be switched off in the tenant.
- **A failed read isn't "no label".** Rows with a problem leave Label IDs blank.
- **Step 3** has **Tick only files that can carry a label**.
- **Problem counts.** Step 2 said "1 problem(s)" when two sites had failed with the same message. Every item that fails now counts.
- **A site with no default library** says "No default document library", not that it may have been deleted.
- The gotcha notes on the three steps that read labels, and the Sensitivity label entry, say all this.
- **Copilot usage, step 5.** In a tenant run the v1.0 report answered with a redirect to a download address, which the Run page never follows, so the step read nothing and showed a generic error. The Run page now reads the beta report, which Learn documents as JSON from Microsoft Graph itself, and shows each user's last activity overall and in Copilot Chat, Teams, Word and Outlook. If the answer is still a redirect, the step says so plainly and points to the script and the admin centre. The script still reads the v1.0 report. An empty report now says that only users with a Microsoft 365 Copilot licence are in it.

### Changed

- **Run page:** Previous step and Next step now sit beside "Step n of m" at the top of each step. A copy stays at the bottom when the step has results, so you don't have to scroll back up past a long table. When Next takes you to the last step, keyboard focus moves to Previous instead of being lost.

## 1.2.1 (30 November 2026)

The Run page for the Copilot oversharing check now works the same way as the tested script.

### Fixed

- **Broad permissions, step 2.** The Run page used to look only at sharing links on each library's root. It now reads the files and folders at the top of each site's main library, up to 200 per site, as the script does by default. It flags a permission as broad when it is an anyone or organisation link, or a grant to Everyone or Everyone except external users, matched by login name (the display name only when there's none), using the same rule as the script. The table shows only the broad permissions, with a **Reason** and who they're granted to; the counts cover everything read. A site with any broad permission is ticked for step 3.
- **Search results, step 3.** A file that turns up twice is shown once, the highlight markup search adds (`<c0>`, `<ddd/>`) is taken out, and a **Summary** column shows the cleaned text. The **Site** column now comes from each file's address.
- **CSV export** writes dates as ISO 8601 in UTC (`2026-03-24T16:16:00Z`).
- **Sample data** has a new Legal site with no sharing links and one file shared directly with Everyone except external users, so sample mode shows the new rule ticking it. Search samples include a duplicate and highlight markup.

## 1.2.0 (30 November 2026)

Fixes from the first run of a scenario script in a dev tenant (the Copilot oversharing check), and an optional deep scan for it. The scripts are marked "Changed since last test" until they are run again.

### New

- **Deep scan for the Copilot oversharing check.** Step 2 still checks the top level of each site's default library by default, because a full scan makes one permissions read per item. `-Recurse` lists the whole library with delta and checks the items it marks as shared, or every item with `-CheckAllItems`. The reads go 20 at a time in a batch of GET requests, and the script waits as asked when Microsoft Graph throttles it. `-MaxItems` (5,000 per site) and `-MaxDepth` limit the scan, and the script says when either one stopped it. A new **Path** column gives each item's folder. Microsoft Learn doesn't confirm that delta marks a file shared directly with Everyone except external users. It did in a dev-tenant test on 30 Nov 2026, but one tenant isn't proof, so the help still suggests `-CheckAllItems` when you need to be sure. For tenant-wide reviews, it points to SharePoint Advanced Management and Purview's oversharing assessments.
- **The sharing link audit** already walks every library. It gains the same guardrails: `-MaxDepth`, `-CheckAllItems`, `-MaxItems` (another name for `-MaxItemsPerDrive`), batched permission reads, waiting when throttled, the Path column, and a warning when a limit or a failed read leaves the result partial.

### Fixed

- **Site lookup.** `-SiteId contoso.sharepoint.com:/sites/Finance` failed with "Provided identifier is malformed", because `Get-MgSite -SiteId` doesn't accept that form. The five scripts with `-SiteId` (Copilot oversharing, guest and external access, label readiness for Copilot, ROT clean-up, sharing link audit) now read each site with a plain GET to `/sites/{id}`. `-SiteId` also takes the site's full URL (`https://contoso.sharepoint.com/sites/Finance`, even with a page or library on the end) and a site ID. A site ID typed without quotes reaches the script split at its commas; the script joins it back, or stops before signing in and asks for quotes. The PowerShell shown on the guest access and ROT clean-up steps changed the same way.
- **Files shared with Everyone except external users were missed.** Copilot oversharing step 2 only looked at site groups and links, but Graph returns a direct grant to Everyone except external users as a site user whose login name contains `spo-grid-all-users`. Step 2, and step 4 of the sharing link audit, now flag anyone and organisation links (not existing-access or specific-people links) and grants to Everyone or Everyone except external users, matched by login name (the display name only when a grant has none). Their CSV files gain **Reason** and **GrantedTo** columns (GrantedTo replaces GrantedToGroup in the oversharing CSV), and the sharing link audit's step 4 file is now `4-broad-access.csv`.
- **Copilot oversharing, step 2** says next to its row count that it checked only the top-level items in each site's default library, so 0 rows isn't read as "no oversharing". The guest access and label readiness steps that check the same top level say so too.
- **Copilot oversharing, step 3 (search)** is limited to the `-SiteId` sites with a `path:` filter, and says when it searched everything you can open instead. Duplicate hits are removed, the highlight markup (`<c0>`, `<ddd/>`) is stripped from the summary, and a Site column is added. The help notes that "confidential" mostly matches sensitivity label names; a content word such as salary or passport finds more.
- **Dates in every script's CSV files** are ISO 8601 in UTC (`2026-03-24T16:16:00Z`), not the computer's regional format.
- **Report downloads** (Copilot usage, Microsoft 365 active users, SharePoint site usage) no longer leave a progress line behind.
- **Footer.** "88 explained in depth" sat beside Coverage's 156 without a unit. It now reads "88 APIs (156 v1.0 types) explained in depth".

## 1.1.0 (28 November 2026)

Ready to share: link previews, a phone screen, honest script status, plainer wording and a way to report problems. Links and addresses from earlier versions still work.

### New

- **Link previews.** Sharing the address on LinkedIn, Teams or Slack now shows a preview card: the start ring with its real service counts, the title and the number of scenarios. The page title and description say what the map is. The image (`social-preview.png`) sits next to the page; the page itself never loads it.
- **A phone screen.** Below 1,000 pixels wide the page no longer just says it needs a desktop. It shows what the map is, a still of the start ring, and a button to copy the link to open on a computer (and Share, where your phone offers it). A link to an API or a scenario keeps its address and says what you opened. The map isn't built at that width.
- **Script test status.** Each scenario script now says whether it has been run end to end in a dev tenant: "Tested" with the date, "Changed since last test" if the script has changed since, or "Not yet tested in a tenant". The status shows beside Download script, on each scenario in the list, and in the header of the script you download. No script has been tested yet.
- **Report something wrong.** Every API and every scenario step has a "Something wrong here?" link that opens an issue form with the item filled in. Summarised APIs also have "Suggest notes for this API". There is a form to suggest a scenario, and Discussions for questions and ideas. About lists all three under "Help improve it".

### Changed

- **Plain names for the two kinds of entry.** "Curated" is now **Explained in depth** (hand-written notes checked against Microsoft Learn) and "Generated" is **Summarised** (path, permissions and schema from the Graph schema and Microsoft's catalogue), in the badges, the filter, Coverage and the footer. A summarised API's panel says what isn't written up yet.
- **Coverage** opens with two cards: on the map, and explained in depth. When every beta-only type is on the map it now says so plainly.
- **Legacy badge.** On Sensitivity label (and eDiscovery case, and Not in Graph: Purview) the badge said "Legacy API", as if the API itself were legacy. It now says "Legacy path in beta": the entry lists an older beta path not to build on. On Subject rights request, whose old path is in v1.0, it says "Has a legacy path". The key matches.
- The README explains how to use the map in three steps, that it is free and community-built, and how to contribute.

## 1.0.1 (28 November 2026)

Security review of the live runner (Preview). No bypass of the read-only guard, token leak or script injection was found; these are the hardening and wording fixes that came out of it.

### Fixed

- **Cut-off results are flagged.** When Microsoft Graph has more results than a step reads, or a later page fails, the step, the status line and the Run all summary now say that not everything was read.
- **Sign out is thorough.** It cancels requests still in flight, drops the sign-in library's memory and says so if the clear can't be confirmed. If the app turns out to have a permission that isn't read-only, MGC now also forgets the token and signs you out.
- **Whose app ID.** The sign-in form says to use only an app (client) ID from your own organisation's admin, and the permission step asks you to check the app name Microsoft shows.
- **Plainer claims.** The explainer no longer says MGC "can't change anything": it says what it can't change, and that reading a file's labels can refresh the label details SharePoint keeps. The diagram says "read request", not "GET request", and the explainer mentions the refresh token and the sign-in library's session storage.
- **Guard.** The audit log search, which creates a search, is no longer allowed from the page (the scripts still use it). The runner sends the address exactly as the guard parsed it, and permission names are checked again before Microsoft is asked for them.
- **CSV export.** Cells that start with a line feed, or with spaces before `=`, `+`, `-` or `@`, are now neutralised too.
- A sign-in that finishes after the tenant or app ID was changed is no longer used.
- **The map starts when browser storage is blocked.** In a sandboxed frame, or with site data turned off, the page failed to start. It now starts, and the runner simply doesn't remember the tenant and app ID.
- **Read-only permissions with "Management" in the name** (such as RecordsManagement.Read.All) were treated as able to change data. The guard now looks for whole words.
- **Quotes in your search words are kept** in the sensitive-files step, so a phrase search stays a phrase search.
- **A step with nothing to read is not a failure.** If nothing is ticked in the step before, the step is marked skipped and says why, before any permission is asked for. A step that fails no longer leaves its last results on screen, and Run all doesn't run later steps on them.
- If the sign-in library can't start, the form says so once and waits for you to change a value.
- The app registration how-to lists the permissions of the scenario you are running. The sign-in return page is titled for M365 Graph Cartographer, and the Run page explains when the site address differs only in capital letters.

## 1.0.0 (28 November 2026)

The first stable release. The map covers every Microsoft Graph v1.0 entity type, with 30 scenarios, a read-only script for each one, and the live read-only runner piloted on one scenario. Links and addresses from earlier versions still work.

### Changed

- The version number moves to 1.0.0. Nothing else changes from 0.11.0.
- The live runner on *Oversharing check before Copilot rollout* has been tested end to end in a tenant. It stays marked Preview while it covers one scenario.

## 0.11.0 (28 November 2026)

Preview: live read-only runner.

### New

- **Run this scenario (Preview), on one scenario:** *Oversharing check before Copilot rollout* gets a "Run this scenario" button. It opens a page of its own that runs the scenario's read-only steps against your own tenant and shows the results there: headline counts, a table, the raw JSON and Export CSV. Each step's results carry forward to the next with ticks, so you choose what goes on.
- **Sample data:** try every screen without a tenant or an app registration. The responses are made up, for a fictional organisation.
- **Read-only by design:** a guard checks every request before it is sent. Only reads to Microsoft Graph get through. Requests that could change data, such as applying a label, are never sent, and the run log shows each one as blocked.
- **Your own app registration, delegated permissions only:** you sign in as yourself, so MGC sees only what you can already see. Each step asks for its one read-only permission when it runs, and says why first. If the app has any permission that could change data, MGC stops and sends nothing.
- **Nothing is kept:** the access token and the results stay in the tab's memory. The page has no server, sends no analytics and involves no AI model.
- **Explained before you start:** a short explainer with two data-flow diagrams, a glossary, and a run log of every request. [How the live runner works](https://github.com/ThatM365Guy/M365-Graph-Cartographer/blob/main/docs/live-runner.md) is also linked from About.

### Changed

- The page now carries a Content Security Policy. It can only connect to Microsoft sign-in and Microsoft Graph, and it does so only when you sign in to the live runner.

## 0.10.0 (28 November 2026)

The first numbered release. It brings together everything on the live site so far and gives the page a proper header.

### New

- **Title and version:** the header now reads "M365 Graph Cartographer" with the version beside it. The version links here.
- **About:** an "i" button next to the version opens a short About popup: what the map is, who made it, and links to LinkedIn, the GitHub repository, the issue tracker and this changelog.
- **Icons:** each service bubble on the start ring has a simple outline icon above its API count, and Microsoft Graph at the centre has a network icon. They are generic symbols drawn for this map, not Microsoft logos.
- **Mark and tab icon:** a globe resting on a sextant's arc sits beside the title, in the About popup and in the browser tab.

### Already on the map

- Every Microsoft Graph v1.0 entity type (1,264) on the map: 16 services, 76 sub-services, 88 hand-written entries and generated entries for the rest, with permissions from Microsoft's catalogue marked "generated, not checked".
- Beta-only APIs, hidden until you switch them on under Filter.
- 30 scenarios in four groups (Classic, AI, Purview, Cost and hygiene), each with its HTTP calls, Microsoft Graph PowerShell and a read-only script to download.
- "Open in Graph Explorer" on every entry with a GET path, and permission names linked to graphpermissions.merill.net.
- A Coverage view, and a weekly scan of the Graph schema that flags what changed.
