#Requires -Version 7.0
#Requires -Modules Microsoft.Graph.Authentication, Microsoft.Graph.Sites
<#
.SYNOPSIS
"Anyone" and organisation-wide sharing link audit (read-only example).

.DESCRIPTION
Purpose: Anyone links work for whoever holds them and organisation-wide links reach every employee, so both are easy oversharing.

Scenario: https://thatm365guy.github.io/M365-Graph-Cartographer/#scenario-sharing-link-audit

Scopes (delegated, read-only): SharePointTenantSettings.Read.All, Sites.Read.All, Files.Read.All, AuditLogsQuery.Read.All
Application permissions (only for steps that Microsoft Graph serves app-only): Sites.Read.All (step 2 without -SiteId), Sites.FullControl.All (Learn: needed to process permissions through delta in step 3)
Entra roles: SharePoint Administrator or Global Reader for tenant settings; Audit Reader (Purview) for the audit search. Global Reader covers the reads in this script; Learn lists the least-privileged role for each call on its API page.
Licence: None stated for the Graph calls; Purview Audit for the audit search.

What it doesn't do:
- It changes nothing in the tenant. It uses Get-Mg* cmdlets and GET requests only, plus these read-only calls that use POST (allow list in scripts/allowlist.json): auditLog/queries (step 5), and $batch (step 4; every request inside it is a GET).
- It does not remove links or change sharing settings.
- Step 4 keeps anyone and organisation links (not existingAccess or specific-people links) and grants to Everyone or Everyone except external users, matched by loginName (the display name only when a grant has no loginName). Its CSV says why in the Reason column and who in GrantedTo.
- It does not export sharing link URLs.
- It isn't a tenant-wide oversharing review. For that, use SharePoint Advanced Management (its data access governance reports, including the item-level report on content shared with Everyone except external users) and Microsoft Purview's oversharing assessments (data risk assessments in DSPM).
- It reads audit records with AuditLogsQuery.Read.All; Learn lists narrower workload permissions.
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

.PARAMETER MaxItemsPerDrive
The most items listed per library in step 3 (alias -MaxItems). Default 5000. Step 3 lists every library in full with GET /drives/{id}/root/delta, following @odata.nextLink and waiting as asked when Graph throttles (429, 503); when the listing stops here the script says so, so a partial result isn't shown as complete.

.PARAMETER MaxDepth
How many folders below the top level of each library to keep in step 3 (0: the top level only). Default -1: no limit. Deeper items are listed but not checked, and the script says how many. The CSVs' Path column gives each item's folder.

.PARAMETER CheckAllItems
Step 4 reads the permissions of every item, not just those that delta returns with the shared facet or a sharing change. Microsoft Learn doesn't confirm that delta sets the shared facet on a file granted directly to Everyone except external users. In a dev-tenant test on 30 Nov 2026, delta did set it for a file shared directly with Everyone except external users. One tenant isn't proof, so use this when you need to be sure. Step 4 makes one permissions read per item (sent 20 at a time in a $batch of GET requests), so this is slow on large libraries.

.PARAMETER Days
How far back to search the audit log. Default 30.

.PARAMETER WaitMinutes
How long to wait for the audit search. Default 30.

.PARAMETER MaxRecords
Upper limit on audit records read. Default 1000.

.EXAMPLE
./sharing-link-audit.ps1 -SiteId contoso.sharepoint.com:/sites/Finance

.EXAMPLE
./sharing-link-audit.ps1 -SiteId 'contoso.sharepoint.com,11111111-2222-3333-4444-555555555555,66666666-7777-8888-9999-000000000000'

.NOTES
Microsoft Graph PowerShell SDK v2 on PowerShell 7. Install the modules listed in #Requires first, for example:
Install-Module Microsoft.Graph.Authentication, Microsoft.Graph.Sites -Scope CurrentUser
Written for M365 Graph Cartographer (MGC). Every call matches a step of the scenario on the live site.

.LINK
https://thatm365guy.github.io/M365-Graph-Cartographer/#scenario-sharing-link-audit
#>
[CmdletBinding()]
param(
    [string]$OutputFolder = (Join-Path (Get-Location) 'mgc-output'),
    [switch]$UseExistingConnection,
    [string[]]$SiteId,
    [Alias('MaxItems')][int]$MaxItemsPerDrive = 5000,
    [int]$MaxDepth = -1,
    [switch]$CheckAllItems,
    [int]$Days = 30,
    [int]$WaitMinutes = 30,
    [int]$MaxRecords = 1000
)

Set-StrictMode -Version 1.0
$ErrorActionPreference = 'Stop'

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

$Scopes = @('SharePointTenantSettings.Read.All', 'Sites.Read.All', 'Files.Read.All', 'AuditLogsQuery.Read.All')
if (-not $UseExistingConnection) { Connect-MgGraph -Scopes $Scopes -NoWelcome }
$context = Get-MgContext
if (-not $context) { throw 'Not connected to Microsoft Graph. Run Connect-MgGraph first or drop -UseExistingConnection.' }
$appOnly = "$($context.AuthType)" -eq 'AppOnly'
$runFolder = Join-Path $OutputFolder ('sharing-link-audit-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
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

function Get-AuditRecord {
    # Creates an audit log search (read-only, uses POST), waits for it, then reads the records with GET.
    param([Parameter(Mandatory)][hashtable]$Body, [int]$WaitMinutes = 30, [int]$MaxRecords = 1000)
    $query = Invoke-MgGraphRequest -Method POST -Uri "$graph/v1.0/security/auditLog/queries" -Body $Body -OutputType PSObject  # read-only, uses POST
    $id = Get-Field $query 'id'
    $deadline = (Get-Date).AddMinutes($WaitMinutes)
    do {
        Start-Sleep -Seconds 30
        $status = Get-Field (Invoke-MgGraphRequest -Method GET -Uri "$graph/v1.0/security/auditLog/queries/$id" -OutputType PSObject) 'status'
        Write-Information "Audit search $id is $status" -InformationAction Continue
    } while ($status -in @('notStarted', 'running') -and (Get-Date) -lt $deadline)
    if ($status -ne 'succeeded') { throw "Audit search $id ended as '$status' (or did not finish within $WaitMinutes minutes). Read it later with GET /security/auditLog/queries/$id/records." }
    Get-GraphCollection -Uri "$graph/v1.0/security/auditLog/queries/$id/records" -MaxItems $MaxRecords |
        Select-Object @{n = 'createdDateTime'; e = { Get-Field $_ 'createdDateTime' } }, @{n = 'userPrincipalName'; e = { Get-Field $_ 'userPrincipalName' } },
            @{n = 'operation'; e = { Get-Field $_ 'operation' } }, @{n = 'auditLogRecordType'; e = { Get-Field $_ 'auditLogRecordType' } },
            @{n = 'service'; e = { Get-Field $_ 'service' } }, @{n = 'objectId'; e = { Get-Field $_ 'objectId' } }, @{n = 'clientIp'; e = { Get-Field $_ 'clientIp' } }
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

# Step 1: GET /admin/sharepoint/settings
$null = Invoke-ReadStep '1-tenant-sharing' {
    Get-MgAdminSharepointSetting | Select-Object SharingCapability, SharingDomainRestrictionMode,
        @{n = 'AllowedDomains'; e = { ($_.SharingAllowedDomainList) -join ';' } }, @{n = 'BlockedDomains'; e = { ($_.SharingBlockedDomainList) -join ';' } }
}

# Step 2: GET /sites/getAllSites (or the sites named with -SiteId)
$sites = @(Invoke-ReadStep '2-sites' { Get-TargetSite -SiteId $SiteId | Select-Object @{n = 'Id'; e = { Get-Field $_ 'id' } }, @{n = 'Name'; e = { Get-Field $_ 'displayName' } }, @{n = 'WebUrl'; e = { Get-Field $_ 'webUrl' } } })

# Step 3: GET /drives/{id}/root/delta with Prefer: deltashowremovedasdeleted, deltatraversepermissiongaps, deltashowsharingchanges
$prefer = @{ Prefer = 'deltashowremovedasdeleted, deltatraversepermissiongaps, deltashowsharingchanges' }
$scan = @{ failed = 0; listed = 0; limits = [System.Collections.Generic.List[string]]::new() }
$stepNote = if ($CheckAllItems) { 'every item in every library' } else { 'items with the shared facet or a sharing change' }
$flagged = @(Invoke-ReadStep '3-shared-items' {
    foreach ($s in $sites) {
        foreach ($d in Get-MgSiteDrive -SiteId $s.Id -All) {
            try { $tree = Get-DriveTree -DriveId $d.Id -MaxItems $MaxItemsPerDrive -Headers $prefer }
            catch { $scan.limits.Add("$($s.Name) / $($d.Name): the library couldn't be listed ($($_.Exception.Message))."); continue }
            if ($tree.Truncated) { $scan.limits.Add("$($s.Name) / $($d.Name): the listing stopped at -MaxItemsPerDrive $MaxItemsPerDrive, so later items weren't checked.") }
            $scan.listed += $tree.Items.Count
            $keep = @($tree.Items | Where-Object { $MaxDepth -lt 0 -or $_.Depth -le $MaxDepth })
            $deeper = $tree.Items.Count - $keep.Count
            if ($deeper) { $scan.limits.Add("$($s.Name) / $($d.Name): $deeper items deeper than -MaxDepth $MaxDepth weren't checked.") }
            if (-not $CheckAllItems) { $keep = @($keep | Where-Object Shared) }
            $keep | Select-Object @{n = 'Site'; e = { $s.Name } }, @{n = 'DriveId'; e = { $d.Id } }, @{n = 'ItemId'; e = { $_.Id } }, Name, Path,
                @{n = 'LastModified'; e = { Get-Field $_.Item 'lastModifiedDateTime' } }
        }
    }
} -Note $stepNote)
Write-Information ('Step 3: {0} items listed, {1} kept for step 4.' -f $scan.listed, $flagged.Count) -InformationAction Continue

# Step 4: GET /drives/{id}/items/{id}/permissions (keep anyone and organisation links, and grants to Everyone or Everyone except external users)
$null = Invoke-ReadStep '4-broad-access' {
    foreach ($group in @($flagged | Group-Object DriveId)) {
        $targets = @($group.Group | ForEach-Object { [pscustomobject]@{ Id = $_.ItemId; Name = $_.Name; Path = $_.Path; Site = $_.Site } })
        # 20 reads at a time in a GET-only $batch. Raw JSON, so Test-BroadPermission sees loginName on every identity.
        foreach ($r in Read-ItemPermission -DriveId $group.Name -Target $targets -Tally $scan -Batch) {
            $p = $r.Permission
            $reason = Test-BroadPermission $p
            if ($reason) {
                $link = Get-Field $p 'link'
                [pscustomobject]@{ Site = $r.Target.Site; Path = $r.Target.Path; Item = $r.Target.Name; Reason = $reason; GrantedTo = Get-GrantedTo $p; LinkScope = Get-Field $link 'scope'; LinkType = Get-Field $link 'type'
                    Roles = (@(Get-Field $p 'roles') -join ';'); ExpirationDateTime = Get-Field $p 'expirationDateTime'; HasPassword = Get-Field $p 'hasPassword' }
            }
        }
    }
}
Write-ScanLimit -Step 'Steps 3 and 4' -Tally $scan

# Step 5: POST /security/auditLog/queries (read-only, uses POST), filtered by operation name
$null = Invoke-ReadStep '5-link-audit-records' {
    Get-AuditRecord -WaitMinutes $WaitMinutes -MaxRecords $MaxRecords -Body @{
        displayName = "MGC sharing links $(Get-Date -Format 'yyyy-MM-dd HH:mm')"
        filterStartDateTime = Get-UtcStamp -DaysAgo $Days; filterEndDateTime = Get-UtcStamp
        operationFilters = @('AnonymousLinkCreated', 'AnonymousLinkUsed', 'CompanyLinkCreated')
    }
}

Write-Information "Done. Results: $runFolder" -InformationAction Continue
