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
- It changes nothing in the tenant. It uses Get-Mg* cmdlets and GET requests only, plus these read-only calls that use POST (allow list in scripts/allowlist.json): search/query (step 3).
- It does not apply sensitivity labels (step 4) or change sharing: those changes data, so this script leaves it out.
- It does not export sharing link URLs.
- Step 2 keeps anyone and organisation links (not existingAccess or specific-people links) and grants to Everyone or Everyone except external users, matched by loginName (the display name only when a grant has no loginName). Its CSV says why in the Reason column and who in GrantedTo.
- Step 2 checks only the top-level items in each site's default library, not subfolders or other libraries. 0 rows doesn't mean a site isn't overshared.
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

.PARAMETER SearchText
What to search for in step 3. Default confidential. That word mostly matches sensitivity label names such as "Confidential (Encrypted)"; a content term such as salary or passport usually finds more. With -SiteId the search is limited to those sites (a path: filter for each); without it, it searches everything the signed-in user can open.

.EXAMPLE
./copilot-oversharing.ps1 -SiteId contoso.sharepoint.com:/sites/Finance -SearchText 'salary'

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
    [string]$SearchText = 'confidential'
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

# Step 2: GET /drives/{id}/items/{id}/permissions (links and grants on each site's top-level items)
$null = Invoke-ReadStep '2-broad-permissions' {
    foreach ($s in $sites) {
        try { $drive = Get-MgSiteDefaultDrive -SiteId $s.Id } catch { Write-Verbose "$($s.WebUrl): no default library"; continue }
        foreach ($item in Get-MgDriveItemChild -DriveId $drive.Id -DriveItemId 'root' -Top $MaxItemsPerSite) {
            # Raw JSON, so Test-BroadPermission sees loginName on every identity (siteUser, user, group, siteGroup).
            foreach ($p in Get-GraphCollection -Uri "$graph/v1.0/drives/$($drive.Id)/items/$($item.Id)/permissions") {
                $reason = Test-BroadPermission $p
                if ($reason) {
                    $link = Get-Field $p 'link'
                    [pscustomobject]@{ Site = $s.Name; Item = $item.Name; Reason = $reason; GrantedTo = Get-GrantedTo $p; LinkScope = Get-Field $link 'scope'; LinkType = Get-Field $link 'type'
                        Roles = (@(Get-Field $p 'roles') -join ';'); Expires = Get-Field $p 'expirationDateTime' }
                }
            }
        }
    }
} -Note 'checked top-level items in the default library only'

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
