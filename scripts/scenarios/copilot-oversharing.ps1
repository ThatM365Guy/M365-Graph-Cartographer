#Requires -Version 7.0
#Requires -Modules Microsoft.Graph.Authentication, Microsoft.Graph.Files, Microsoft.Graph.Sites
<#
.SYNOPSIS
Oversharing check before Copilot rollout (read-only example).

.DESCRIPTION
Purpose: Copilot surfaces whatever a user can already open, so overshared sites become Copilot answers.

Scenario: https://thatm365guy.github.io/M365-Graph-Cartographer/#scenario-copilot-oversharing

Scopes (delegated, read-only): Sites.Read.All, Files.Read.All, Reports.Read.All
Application permissions (only for steps that Microsoft Graph serves app-only): Sites.Read.All (step 1 without -SiteId)
Entra roles: SharePoint Administrator or Global Reader for sites; Reports Reader or AI Administrator for the Copilot report. Global Reader covers the reads in this script; Learn lists the least-privileged role for each call on its API page.
Licence: Microsoft 365 Copilot. SharePoint Advanced Management for its oversharing reports.

What it doesn't do:
- It changes nothing in the tenant. It uses Get-Mg* cmdlets and GET requests only, plus these read-only calls that use POST (allow list in scripts/allowlist.json): search/query (step 3), and $batch (step 2 with -Recurse; every request inside it is a GET).
- It does not apply sensitivity labels (step 4) or change sharing: those changes data, so this script leaves it out.
- It does not export sharing link URLs.
- Step 2 keeps anyone and organisation links (not existingAccess or specific-people links) and grants to Everyone or Everyone except external users, matched by loginName (the display name only when a grant has no loginName). Its CSV says why in the Reason column and who in GrantedTo.
- Step 2 checks only the top-level items in each site's default library unless you add -Recurse, and never other libraries. 0 rows doesn't mean a site isn't overshared.
- It isn't a tenant-wide oversharing review. For that, use SharePoint Advanced Management (its data access governance reports, including the item-level report on content shared with Everyone except external users) and Microsoft Purview's oversharing assessments (data risk assessments in DSPM).
- Step 3 runs only in a delegated session: with application permissions the search API also needs a region. With -SiteId it searches only those sites; without it, it searches everything the signed-in user can open.
- It sends nothing anywhere except Microsoft Graph. The results stay in CSV files under -OutputFolder on this computer; keep them out of source control.

Tested: see scripts/tested.json (the copy you download from the page says whether this exact script has been tested)
This is an example to read before you run it. It is provided as-is, with no warranty. Run it in a test tenant first.

Each step writes one CSV file named after the step (for example 1-users.csv) into a new dated folder under -OutputFolder. A step that fails (missing permission, licence or role) prints a warning and the script goes on to the next step.

.PARAMETER OutputFolder
Folder for the results. The script creates a dated subfolder in it. Default: .\mgc-output.

.PARAMETER UseExistingConnection
Use the current Connect-MgGraph session instead of signing in again. Use it for an app-only session (certificate) when a step is application-only, or when you have already signed in with the scopes above.

.PARAMETER SiteId
One or more sites, separated by commas. Each can be the site's address (contoso.sharepoint.com:/sites/Finance), its full URL (https://contoso.sharepoint.com/sites/Finance) or its site ID in quotes ('contoso.sharepoint.com,<site-collection-id>,<web-id>'). Without quotes PowerShell splits a site ID at its commas: the script joins it back when it can, and otherwise stops and asks for quotes. Without -SiteId the script reads every site, which only works in an app-only session.

.PARAMETER MaxItemsPerSite
Top-level items checked per site in step 2. Default 200. Step 2 looks only at the top level of each site's default library, so 0 rows doesn't mean a site isn't overshared.

.PARAMETER Recurse
Step 2 checks every item in each site's default library, not just the top level. It lists the library with GET /drives/{id}/root/delta (following @odata.nextLink) and reads permissions 20 at a time in a $batch of GET requests, waiting as asked when Graph throttles (429, 503). Top level is the default because a full scan makes one permissions read per item it checks, which is slow on large libraries and can be throttled. The CSV's Path column gives each item's folder. By default it checks only the items that delta returns with the shared facet. Microsoft Learn doesn't confirm that delta sets that facet on work or school drives, or on a file granted directly to Everyone except external users. In a dev-tenant test on 30 Nov 2026, delta did set it for a file shared directly with Everyone except external users. One tenant isn't proof, so add -CheckAllItems when you need to be sure.

.PARAMETER CheckAllItems
With -Recurse, reads the permissions of every item, not just those with the shared facet. Slower, but it doesn't depend on that facet.

.PARAMETER MaxItems
With -Recurse, the most items listed per site. Default 5000. When the listing stops here the script says so, so a partial result isn't shown as complete.

.PARAMETER MaxDepth
With -Recurse, how many folders below the top level to check (0: the top level only). Default -1: no limit. Deeper items are listed but not checked, and the script says how many.

.PARAMETER SearchText
What to search for in step 3. Default confidential. That word mostly matches sensitivity label names such as "Confidential (Encrypted)"; a content term such as salary or passport usually finds more. With -SiteId the search is limited to those sites (a path: filter for each); without it, it searches everything the signed-in user can open.

.EXAMPLE
./copilot-oversharing.ps1 -SiteId contoso.sharepoint.com:/sites/Finance -SearchText 'salary'

.EXAMPLE
./copilot-oversharing.ps1 -SiteId contoso.sharepoint.com:/sites/Finance -Recurse -CheckAllItems -MaxItems 20000

.EXAMPLE
./copilot-oversharing.ps1 -SiteId 'contoso.sharepoint.com,11111111-2222-3333-4444-555555555555,66666666-7777-8888-9999-000000000000', https://contoso.sharepoint.com/sites/HR

.NOTES
Microsoft Graph PowerShell SDK v2 on PowerShell 7. Install the modules listed in #Requires first, for example:
Install-Module Microsoft.Graph.Authentication, Microsoft.Graph.Files, Microsoft.Graph.Sites -Scope CurrentUser
Written for M365 Graph Cartographer (MGC). Every call matches a step of the scenario on the live site.

.LINK
https://thatm365guy.github.io/M365-Graph-Cartographer/#scenario-copilot-oversharing
#>
[CmdletBinding()]
param(
    [string]$OutputFolder = (Join-Path (Get-Location) 'mgc-output'),
    [switch]$UseExistingConnection,
    [string[]]$SiteId,
    [int]$MaxItemsPerSite = 200,
    [switch]$Recurse,
    [switch]$CheckAllItems,
    [int]$MaxItems = 5000,
    [int]$MaxDepth = -1,
    [string]$SearchText = 'confidential'
)

Set-StrictMode -Version 1.0
$ErrorActionPreference = 'Stop'
if (-not $Recurse -and ($CheckAllItems -or $PSBoundParameters.ContainsKey('MaxItems') -or $PSBoundParameters.ContainsKey('MaxDepth'))) {
    Write-Warning '-CheckAllItems, -MaxItems and -MaxDepth only apply with -Recurse; step 2 checks the top level only.'
}

function Resolve-SiteId {
    # Turns each -SiteId value into an identifier for GET /sites/{id}, before anything is sent. It accepts
    # a site address (contoso.sharepoint.com:/sites/Finance), a full URL (https://contoso.sharepoint.com/sites/Finance)
    # or a site ID (contoso.sharepoint.com,<guid>,<guid>). PowerShell splits an unquoted site ID at its commas,
    # so a hostname followed by two GUIDs is joined back into one ID; anything else that looks split stops the script.
    param([string[]]$SiteId)
    $guid = '^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$'
    $hostName = '^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$'
    $quote = "Put a site ID in quotes, for example -SiteId 'contoso.sharepoint.com,<site-collection-id>,<web-id>', or use the site's address (contoso.sharepoint.com:/sites/Finance) or URL."
    $parts = [System.Collections.Generic.List[string]]::new()
    foreach ($v in $SiteId) {
        if ("$v" -match '[:/]') { $parts.Add("$v".Trim()) }   # an address or URL is never split
        else { foreach ($x in "$v" -split ',') { if ($x.Trim()) { $parts.Add($x.Trim()) } } }
    }
    $i = 0
    while ($i -lt $parts.Count) {
        $p = $parts[$i]
        if ($p -match '^https?://') {
            # A full URL: keep the site's own path and drop a page, list or library copied from the address bar.
            $u = [uri]$p
            $keep = [System.Collections.Generic.List[string]]::new()
            foreach ($seg in [uri]::UnescapeDataString($u.AbsolutePath).Split('/')) {
                if (-not $seg) { continue }
                if ($seg -match '^(SitePages|Pages|Lists|Shared Documents|Forms|_layouts)$' -or $seg -match '\.aspx$') { break }
                $keep.Add($seg)
            }
            if ($keep.Count) { '{0}:/{1}' -f $u.Host, ($keep -join '/') } else { $u.Host }
            $i++
        } elseif ($p -match '^([A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+):(/.*)?$') {
            $p.TrimEnd('/')   # hostname:/sites/path
            $i++
        } elseif ($p -match $guid) {
            throw "-SiteId: '$p' is part of a site ID without the hostname in front of it. $quote"
        } elseif ($p -match $hostName) {
            $n1 = if ($i + 1 -lt $parts.Count) { $parts[$i + 1] } else { '' }
            $n2 = if ($i + 2 -lt $parts.Count) { $parts[$i + 2] } else { '' }
            if ($n1 -match $guid -and $n2 -match $guid) { '{0},{1},{2}' -f $p, $n1, $n2; $i += 3 }
            elseif ($n1 -match $guid) { throw "-SiteId: '$p' is followed by one GUID, not two, so it can't be joined into a site ID. $quote" }
            else { $p; $i++ }   # a hostname on its own is the root site
        } else {
            throw "-SiteId: '$p' is not a site address, URL or site ID. $quote"
        }
    }
}
if ($SiteId) { $SiteId = @(Resolve-SiteId -SiteId $SiteId) }

$Scopes = @('Sites.Read.All', 'Files.Read.All', 'Reports.Read.All')
if (-not $UseExistingConnection) { Connect-MgGraph -Scopes $Scopes -NoWelcome }
$context = Get-MgContext
if (-not $context) { throw 'Not connected to Microsoft Graph. Run Connect-MgGraph first or drop -UseExistingConnection.' }
$appOnly = "$($context.AuthType)" -eq 'AppOnly'
$runFolder = Join-Path $OutputFolder ('copilot-oversharing-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
$null = New-Item -ItemType Directory -Path $runFolder -Force
$graph = 'https://graph.microsoft.com'

function Get-Field {
    # Reads a property that may be missing (JSON from Invoke-MgGraphRequest, or AdditionalProperties).
    param($Object, [string]$Name)
    if ($null -eq $Object) { return $null }
    if ($Object -is [System.Collections.IDictionary]) { if ($Object.Contains($Name)) { return $Object[$Name] } else { return $null } }
    $p = $Object.PSObject.Properties[$Name]
    if ($p) { return $p.Value }
    $extra = $Object.PSObject.Properties['AdditionalProperties']
    if ($extra -and $extra.Value -is [System.Collections.IDictionary] -and $extra.Value.Contains($Name)) { return $extra.Value[$Name] }
    return $null
}

function Get-GraphCollection {
    # Follows @odata.nextLink through a GET collection. GET only.
    param([Parameter(Mandatory)][string]$Uri, [hashtable]$Headers = @{}, [int]$MaxItems = 0)
    $next = $Uri
    $count = 0
    while ($next) {
        $page = Invoke-MgGraphRequest -Method GET -Uri $next -Headers $Headers -OutputType PSObject
        foreach ($item in @(Get-Field $page 'value')) {
            if ($null -eq $item) { continue }
            $item
            $count++
            if ($MaxItems -gt 0 -and $count -ge $MaxItems) { return }
        }
        $next = Get-Field $page '@odata.nextLink'
    }
}

function ConvertTo-CsvRow {
    # Copies a row for the CSV with every date as ISO 8601 UTC (2026-03-24T16:16:00Z), whatever this PC's regional format.
    param([Parameter(ValueFromPipeline)]$Row)
    process {
        $out = [ordered]@{}
        foreach ($p in $Row.PSObject.Properties) {
            $v = $p.Value
            if ($v -is [datetime]) {
                # Graph sends UTC; a date with no time zone is taken as UTC too.
                if ($v.Kind -eq [System.DateTimeKind]::Unspecified) { $v = [datetime]::SpecifyKind($v, [System.DateTimeKind]::Utc) }
                $v = $v.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ', [cultureinfo]::InvariantCulture)
            } elseif ($v -is [datetimeoffset]) {
                $v = $v.UtcDateTime.ToString('yyyy-MM-ddTHH:mm:ssZ', [cultureinfo]::InvariantCulture)
            }
            $out[$p.Name] = $v
        }
        [pscustomobject]$out
    }
}

function Invoke-ReadStep {
    # Runs one read-only step, writes its rows to <runFolder>\<Name>.csv and returns them. -Note says what the count covers.
    param([Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][scriptblock]$Body, [string]$Note)
    try {
        $rows = @(& $Body)
    } catch {
        Write-Warning "${Name}: $($_.Exception.Message)"
        return
    }
    $path = Join-Path $runFolder "$Name.csv"
    if ($rows.Count) { $rows | ConvertTo-CsvRow | Export-Csv -Path $path -NoTypeInformation -Encoding utf8 }
    $line = '{0,-44} {1,7} rows' -f $Name, $rows.Count
    if ($Note) { $line += "  ($Note)" }
    Write-Information $line -InformationAction Continue
    return $rows
}

function Write-Skip {
    param([string]$Text)
    Write-Information "Skipped: $Text" -InformationAction Continue
}

function Get-UtcStamp {
    param([int]$DaysAgo = 0)
    (Get-Date).ToUniversalTime().AddDays(-$DaysAgo).ToString('yyyy-MM-ddTHH:mm:ssZ')
}

function Get-NamedSite {
    # GET /sites/{id} for each -SiteId. Invoke-MgGraphRequest keeps hostname:/sites/path intact (Get-MgSite -SiteId rejects it as malformed).
    param([string[]]$SiteId)
    foreach ($s in $SiteId) {
        try { Invoke-MgGraphRequest -Method GET -Uri "$graph/v1.0/sites/$s" -OutputType PSObject }
        catch { Write-Warning "Site '$s': $($_.Exception.Message)" }
    }
}

function Test-BroadPermission {
    # Says why a permission (raw JSON from GET .../permissions) opens an item to the whole organisation or to anyone, or returns nothing.
    # Links count when their scope is anonymous or organization (existingAccess and users links don't widen access).
    # Grants count when an identity's loginName is Everyone except external users (spo-grid-all-users) or Everyone (c:0(.s|true).
    # Display names are a fallback, used only when no identity in the grant has a loginName (Graph often sends a user with
    # no loginName next to a siteUser with one, so a person called "Everyone ..." isn't flagged).
    param($Permission)
    $reasons = [System.Collections.Generic.List[string]]::new()
    switch ("$(Get-Field (Get-Field $Permission 'link') 'scope')") {
        'anonymous' { $reasons.Add('Anyone link') }
        'organization' { $reasons.Add('Organisation link') }
    }
    foreach ($set in @(Get-Field $Permission 'grantedToV2') + @(Get-Field $Permission 'grantedToIdentitiesV2')) {
        if ($null -eq $set) { continue }
        $identities = @(foreach ($kind in @('siteUser', 'user', 'group', 'siteGroup')) { Get-Field $set $kind })
        $logins = @($identities | ForEach-Object { "$(Get-Field $_ 'loginName')" } | Where-Object { $_ })
        $found = if ($logins.Count) {
            foreach ($login in $logins) {
                if ($login -match 'spo-grid-all-users') { 'Everyone except external users' }
                elseif ($login -eq 'c:0(.s|true') { 'Everyone' }
            }
        } else {
            foreach ($name in @($identities | ForEach-Object { "$(Get-Field $_ 'displayName')" })) {
                if ($name -like 'Everyone*') { "$name (display name only, no loginName)" }
            }
        }
        foreach ($why in @($found)) { if ($why -and -not $reasons.Contains($why)) { $reasons.Add($why) } }
    }
    if ($reasons.Count) { $reasons -join '; ' }
}

function Get-GrantedTo {
    # The names a permission is granted to (grantedToV2 and grantedToIdentitiesV2), for the CSV.
    param($Permission)
    $names = [System.Collections.Generic.List[string]]::new()
    foreach ($set in @(Get-Field $Permission 'grantedToV2') + @(Get-Field $Permission 'grantedToIdentitiesV2')) {
        if ($null -eq $set) { continue }
        foreach ($kind in @('siteUser', 'user', 'group', 'siteGroup')) {
            $n = "$(Get-Field (Get-Field $set $kind) 'displayName')"
            if ($n -and -not $names.Contains($n)) { $names.Add($n) }
        }
    }
    $names -join ';'
}

function Get-RetryAfter {
    # Reads the Retry-After header (seconds) from response headers, a dictionary or an object, whatever the name's case.
    param($Headers)
    if ($null -eq $Headers) { return $null }
    if ($Headers -is [System.Collections.IDictionary]) {
        foreach ($k in @($Headers.Keys)) { if ("$k" -eq 'Retry-After') { return "$(@($Headers[$k])[0])" } }
    } else {
        foreach ($p in $Headers.PSObject.Properties) { if ($p.Name -eq 'Retry-After') { return "$(@($p.Value)[0])" } }
    }
    return $null
}

function Wait-RetryAfter {
    # Pauses for Retry-After seconds (Graph sends it with 429 and 503), or backs off 2, 4, 8 ... seconds (at most 60) without it.
    param($Seconds, [int]$Attempt = 1)
    $wait = 0
    if (-not [int]::TryParse("$Seconds", [ref]$wait) -or $wait -lt 1) { $wait = [int][Math]::Min(60, [Math]::Pow(2, $Attempt)) }
    Write-Information "Microsoft Graph is throttling requests; waiting $wait seconds as it asks." -InformationAction Continue
    Start-Sleep -Seconds $wait
}

function Invoke-GraphRead {
    # One GET, sent again after Retry-After on 429 and 503 (at most 6 tries). Any other error stops with Graph's message.
    param([Parameter(Mandatory)][string]$Uri, [hashtable]$Headers = @{})
    for ($attempt = 1; $attempt -le 6; $attempt++) {
        $code = 0; $answerHeaders = $null
        $r = Invoke-MgGraphRequest -Method GET -Uri $Uri -Headers $Headers -OutputType PSObject -SkipHttpErrorCheck -StatusCodeVariable 'code' -ResponseHeadersVariable 'answerHeaders'
        if ([int]$code -notin @(429, 503)) { break }
        if ($attempt -lt 6) { Wait-RetryAfter (Get-RetryAfter $answerHeaders) $attempt }
    }
    if ([int]$code -ge 400) { throw "GET $Uri returned $([int]$code): $(Get-Field (Get-Field $r 'error') 'message')" }
    $r
}

function Invoke-GetBatch {
    # Sends up to 20 GET requests as one POST /$batch. Read-only: every request inside is a GET with no body.
    # Requests that Graph throttles (429, 503) are sent again after their Retry-After, at most 6 tries.
    # Returns a hashtable: the request's index ("0", "1" ...) -> its response (id, status, headers, body).
    param([Parameter(Mandatory)][string[]]$Path)
    if ($Path.Count -gt 20) { throw 'A batch holds at most 20 requests.' }
    $pending = [ordered]@{}
    for ($i = 0; $i -lt $Path.Count; $i++) { $pending["$i"] = $Path[$i] }
    $done = @{}
    for ($attempt = 1; $pending.Count -and $attempt -le 6; $attempt++) {
        $requests = @(foreach ($id in @($pending.Keys)) { @{ id = $id; method = 'GET'; url = $pending[$id] } })
        $code = 0; $answerHeaders = $null
        $r = Invoke-MgGraphRequest -Method POST -Uri ($graph + '/v1.0/$batch') -Body @{ requests = $requests } -OutputType PSObject -SkipHttpErrorCheck -StatusCodeVariable 'code' -ResponseHeadersVariable 'answerHeaders'  # read-only, uses POST
        if ([int]$code -in @(429, 503)) {
            if ($attempt -lt 6) { Wait-RetryAfter (Get-RetryAfter $answerHeaders) $attempt }
            continue
        }
        if ([int]$code -ge 400) { throw "POST /`$batch returned $([int]$code): $(Get-Field (Get-Field $r 'error') 'message')" }
        $retryAfter = $null
        foreach ($answer in @(Get-Field $r 'responses')) {
            $id = "$(Get-Field $answer 'id')"
            if (-not $pending.Contains($id)) { continue }
            if ([int](Get-Field $answer 'status') -in @(429, 503) -and $attempt -lt 6) { $retryAfter = Get-RetryAfter (Get-Field $answer 'headers'); continue }
            $done[$id] = $answer
            $pending.Remove($id)
        }
        if ($pending.Count -and $attempt -lt 6) { Wait-RetryAfter $retryAfter $attempt }
    }
    $done
}

function Get-DriveTree {
    # Lists a library with GET /drives/{id}/root/delta, following @odata.nextLink, and stops after -MaxItems items (0: no limit).
    # Delta doesn't return parentReference.path (Learn), so each item's folder path and depth are built from its parents' IDs.
    # Returns Items (Id, Name, Path, Depth, Shared, Item) and Truncated (true when -MaxItems stopped the listing).
    param([Parameter(Mandatory)][string]$DriveId, [int]$MaxItems = 0, [hashtable]$Headers = @{})
    $byId = [ordered]@{}
    $truncated = $false
    $next = "$graph/v1.0/drives/$DriveId/root/delta"
    while ($next -and -not $truncated) {
        $page = Invoke-GraphRead -Uri $next -Headers $Headers
        foreach ($item in @(Get-Field $page 'value')) {
            if ($null -eq $item) { continue }
            $id = "$(Get-Field $item 'id')"
            if ($MaxItems -gt 0 -and -not $byId.Contains($id) -and $byId.Count -ge $MaxItems) { $truncated = $true; break }
            $byId[$id] = $item   # Learn: an item can appear more than once; the last one is its current state
        }
        $next = Get-Field $page '@odata.nextLink'
    }
    $items = foreach ($id in @($byId.Keys)) {
        $item = $byId[$id]
        if ((Get-Field $item 'root') -or (Get-Field $item 'deleted')) { continue }
        $folders = [System.Collections.Generic.List[string]]::new()
        $complete = $true
        $parent = "$(Get-Field (Get-Field $item 'parentReference') 'id')"
        while ($parent) {
            if (-not $byId.Contains($parent)) { $complete = $false; break }   # the parent wasn't listed (a -MaxItems stop)
            $folder = $byId[$parent]
            if (Get-Field $folder 'root') { break }
            $folders.Insert(0, "$(Get-Field $folder 'name')")
            if ($folders.Count -gt 400) { $complete = $false; break }   # a loop in the data, not a real folder tree
            $parent = "$(Get-Field (Get-Field $folder 'parentReference') 'id')"
        }
        $names = if ($item -is [System.Collections.IDictionary]) { @($item.Keys) } else { @($item.PSObject.Properties.Name) }
        [pscustomobject]@{
            Id = $id
            Name = "$(Get-Field $item 'name')"
            Path = if ($complete) { '/' + ($folders -join '/') } else { '(folder not listed)/' + ($folders -join '/') }
            Depth = $folders.Count
            Shared = [bool](Get-Field $item 'shared') -or [bool](@($names) -match 'sharedChanged')
            Item = $item
        }
    }
    [pscustomobject]@{ Items = @($items); Truncated = $truncated }
}

function Read-ItemPermission {
    # Reads each item's permissions and returns one object per permission (Target, Permission). With -Batch the reads go
    # 20 at a time in a GET-only $batch; without it, one GET per item. A read that fails adds 1 to $Tally.failed.
    param([Parameter(Mandatory)][string]$DriveId, [object[]]$Target, [Parameter(Mandatory)][hashtable]$Tally, [switch]$Batch)
    $Target = @($Target | Where-Object { $null -ne $_ })
    if (-not $Batch) {
        foreach ($t in $Target) {
            try {
                foreach ($p in Get-GraphCollection -Uri "$graph/v1.0/drives/$DriveId/items/$($t.Id)/permissions") { [pscustomobject]@{ Target = $t; Permission = $p } }
            } catch { $Tally.failed++; Write-Verbose "$($t.Name): $($_.Exception.Message)" }
        }
        return
    }
    for ($i = 0; $i -lt $Target.Count; $i += 20) {
        $chunk = @($Target[$i..([Math]::Min($i + 20, $Target.Count) - 1)])
        $answers = Invoke-GetBatch -Path @($chunk | ForEach-Object { "/drives/$DriveId/items/$($_.Id)/permissions" })
        for ($k = 0; $k -lt $chunk.Count; $k++) {
            $answer = $answers["$k"]
            if ($null -eq $answer -or [int](Get-Field $answer 'status') -ge 400) { $Tally.failed++; continue }
            $body = Get-Field $answer 'body'
            $perms = @(Get-Field $body 'value')
            $more = Get-Field $body '@odata.nextLink'
            if ($more) { $perms += @(Get-GraphCollection -Uri $more) }
            foreach ($p in $perms) { if ($null -ne $p) { [pscustomobject]@{ Target = $chunk[$k]; Permission = $p } } }
        }
    }
}

function Write-ScanLimit {
    # Says when a step's result is partial (a limit, a failed read or a library that couldn't be listed), so it isn't read as complete.
    param([string]$Step, [hashtable]$Tally)
    foreach ($l in $Tally.limits) { Write-Warning "$Step is partial. $l" }
    if ($Tally.failed) { Write-Warning "$Step is partial. $($Tally.failed) permission reads failed." }
}

function Get-TargetSite {
    param([string[]]$SiteId)
    if ($SiteId) {
        Get-NamedSite -SiteId $SiteId
    } elseif ($appOnly) {
        Get-GraphCollection -Uri "$graph/v1.0/sites/getAllSites"
    } else {
        Write-Skip 'GET /sites/getAllSites is application-only (Sites.Read.All). Pass -SiteId, or connect app-only and add -UseExistingConnection.'
    }
}

# Step 1: GET /sites/getAllSites (or the sites named with -SiteId)
$sites = @(Invoke-ReadStep '1-sites' { Get-TargetSite -SiteId $SiteId | Select-Object @{n = 'Id'; e = { Get-Field $_ 'id' } }, @{n = 'Name'; e = { Get-Field $_ 'displayName' } }, @{n = 'WebUrl'; e = { Get-Field $_ 'webUrl' } } })

# Step 2: GET /drives/{id}/items/{id}/permissions (links and grants on each site's top-level items, or on every item with -Recurse)
$scan = @{ failed = 0; listed = 0; checked = 0; limits = [System.Collections.Generic.List[string]]::new() }
$stepNote = if (-not $Recurse) { 'checked top-level items in the default library only' }
    elseif ($CheckAllItems) { 'deep scan: every item in the default library' }
    else { 'deep scan: default-library items with the shared facet' }
$null = Invoke-ReadStep '2-broad-permissions' {
    foreach ($s in $sites) {
        try { $drive = Get-MgSiteDefaultDrive -SiteId $s.Id } catch { Write-Verbose "$($s.WebUrl): no default library"; continue }
        try {
            if ($Recurse) {
                # GET /drives/{id}/root/delta lists every item; the permission reads then go 20 at a time in a GET-only $batch.
                $tree = Get-DriveTree -DriveId $drive.Id -MaxItems $MaxItems
                if ($tree.Truncated) { $scan.limits.Add("$($s.Name): the listing stopped at -MaxItems $MaxItems, so later items weren't checked.") }
                $targets = @($tree.Items | Where-Object { $MaxDepth -lt 0 -or $_.Depth -le $MaxDepth })
                $deeper = $tree.Items.Count - $targets.Count
                if ($deeper) { $scan.limits.Add("$($s.Name): $deeper items deeper than -MaxDepth $MaxDepth weren't checked.") }
                if (-not $CheckAllItems) { $targets = @($targets | Where-Object Shared) }
                $scan.listed += $tree.Items.Count
            } else {
                $targets = @(Get-MgDriveItemChild -DriveId $drive.Id -DriveItemId 'root' -Top $MaxItemsPerSite | ForEach-Object { [pscustomobject]@{ Id = $_.Id; Name = $_.Name; Path = '/' } })
                if ($targets.Count -ge $MaxItemsPerSite) { $scan.limits.Add("$($s.Name): stopped at -MaxItemsPerSite $MaxItemsPerSite top-level items; there may be more.") }
            }
        } catch { $scan.limits.Add("$($s.Name): the library couldn't be listed ($($_.Exception.Message))."); continue }
        $scan.checked += $targets.Count
        # Raw JSON, so Test-BroadPermission sees loginName on every identity (siteUser, user, group, siteGroup).
        foreach ($r in Read-ItemPermission -DriveId $drive.Id -Target $targets -Tally $scan -Batch:$Recurse) {
            $p = $r.Permission
            $reason = Test-BroadPermission $p
            if ($reason) {
                $link = Get-Field $p 'link'
                [pscustomobject]@{ Site = $s.Name; Path = $r.Target.Path; Item = $r.Target.Name; Reason = $reason; GrantedTo = Get-GrantedTo $p; LinkScope = Get-Field $link 'scope'; LinkType = Get-Field $link 'type'
                        Roles = (@(Get-Field $p 'roles') -join ';'); Expires = Get-Field $p 'expirationDateTime' }
            }
        }
    }
} -Note $stepNote
if ($Recurse) { Write-Information ('Step 2 deep scan: {0} items listed, {1} checked.' -f $scan.listed, $scan.checked) -InformationAction Continue }
Write-ScanLimit -Step 'Step 2' -Tally $scan

# Step 3: POST /search/query (entityTypes: driveItem) (read-only, uses POST)
if ($appOnly) { Write-Skip 'Step 3 runs in a delegated session only (app-only search needs a region).' }
elseif ($SiteId -and -not $sites.Count) { Write-Skip 'Step 3: none of the -SiteId sites could be read, so there is nothing to search.' }
else {
    $query = $SearchText
    $searched = 'searched everything you can open'
    if ($SiteId) {
        # path: keeps the search to the sites given with -SiteId.
        $query = '({0}) AND ({1})' -f $SearchText, ((@($sites) | ForEach-Object { 'path:"{0}"' -f $_.WebUrl }) -join ' OR ')
        $searched = 'searched the -SiteId sites only'
    }
    $null = Invoke-ReadStep '3-search-hits' -Note $searched {
        $body = @{ requests = @(@{ entityTypes = @('driveItem'); query = @{ queryString = $query }; from = 0; size = 200 }) }
        $r = Invoke-MgGraphRequest -Method POST -Uri "$graph/v1.0/search/query" -Body $body -OutputType PSObject  # read-only, uses POST
        $seen = @{}
        foreach ($resp in @(Get-Field $r 'value')) { foreach ($c in @(Get-Field $resp 'hitsContainers')) { foreach ($h in @(Get-Field $c 'hits')) {
            $res = Get-Field $h 'resource'
            $url = "$(Get-Field $res 'webUrl')"
            if ($url -and $seen.ContainsKey($url)) { continue }   # search can return the same file twice
            $seen[$url] = $true
            # The site is the start of the file's address: host/sites/name (or /teams/, /personal/), else the root site.
            $site = ''
            if ([uri]::TryCreate($url, [System.UriKind]::Absolute, [ref]$null)) {
                $u = [uri]$url
                $seg = @($u.AbsolutePath.Split('/', [System.StringSplitOptions]::RemoveEmptyEntries))
                $site = $u.GetLeftPart([System.UriPartial]::Authority)
                if ($seg.Count -ge 2 -and $seg[0] -in @('sites', 'teams', 'personal')) { $site += '/{0}/{1}' -f $seg[0], $seg[1] }
            }
            # Search marks the matched words with <c0>...</c0> and cuts with <ddd/>.
            $summary = "$(Get-Field $h 'summary')" -replace '</?c0>|<ddd/>', ''
            [pscustomobject]@{ Name = Get-Field $res 'name'; Site = $site; WebUrl = $url; LastModified = Get-Field $res 'lastModifiedDateTime'; Summary = $summary }
        } } }
    }
}

# Step 4: applying a sensitivity label changes data, so it is not in this script.

# Step 5: GET /copilot/reports/getMicrosoft365CopilotUsageUserDetail(period='D28') (CSV straight from Microsoft)
$progress = $ProgressPreference
try {
    $ProgressPreference = 'SilentlyContinue'   # no progress line left behind by the download
    Invoke-MgGraphRequest -Method GET -Uri "$graph/v1.0/copilot/reports/getMicrosoft365CopilotUsageUserDetail(period='D28')" -OutputFilePath (Join-Path $runFolder '5-copilot-usage-user-detail.csv')
    Write-Information '5-copilot-usage-user-detail.csv written' -InformationAction Continue
} catch { Write-Warning "5-copilot-usage-user-detail: $($_.Exception.Message)" } finally { $ProgressPreference = $progress }

Write-Information "Done. Results: $runFolder" -InformationAction Continue
