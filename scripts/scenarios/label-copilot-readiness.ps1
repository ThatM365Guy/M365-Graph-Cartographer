#Requires -Version 7.0
#Requires -Modules Microsoft.Graph.Authentication, Microsoft.Graph.Files, Microsoft.Graph.Groups, Microsoft.Graph.Sites
<#
.SYNOPSIS
Sensitivity label coverage as a Copilot readiness gate (read-only example).

.DESCRIPTION
Purpose: Copilot respects sensitivity labels, so unlabelled sensitive content is the gap to close before a wide roll-out.

Scenario: https://thatm365guy.github.io/M365-Graph-Cartographer/#scenario-label-copilot-readiness

Scopes (delegated, read-only): SensitivityLabel.Read, Group.Read.All, Sites.Read.All, Files.Read.All
Application permissions (only for steps that Microsoft Graph serves app-only): Sites.Read.All (step 3 without -SiteId)
Entra roles: Groups Administrator or Global Reader for group labels. Global Reader covers the reads in this script; Learn lists the least-privileged role for each call on its API page.
Licence: Entra ID P1 for group labels; Purview licensing for the labels themselves.

What it doesn't do:
- It changes nothing in the tenant. It uses Get-Mg* cmdlets and GET requests only, plus these read-only calls that use POST (allow list in scripts/allowlist.json): extractSensitivityLabels (step 4). Learn notes it can refresh the label metadata stored for a file; it doesn't change the file or its label..
- It does not apply or change labels.
- It doesn't give labelled-versus-unlabelled totals for the tenant: those are in Purview content explorer or the SharePoint Advanced Management sensitivity label report (step 5, outside Graph).
- Step 4 reads at most -MaxFilesPerSite top-level items per site. It sends only files whose type can carry a sensitivity label (Word, Excel and PowerPoint files, PDF and MP4); folders and other file types are listed as skipped, with no request. Double key encrypted files return 423 Locked and are listed as locked; a PDF or MP4 that returns 415 may mean label support for that type is switched off in the tenant.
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

.PARAMETER MaxFilesPerSite
Top-level items (files and folders) read per site in step 4. Default 100.

.EXAMPLE
./label-copilot-readiness.ps1 -SiteId contoso.sharepoint.com:/sites/Finance

.EXAMPLE
./label-copilot-readiness.ps1 -SiteId 'contoso.sharepoint.com,11111111-2222-3333-4444-555555555555,66666666-7777-8888-9999-000000000000'

.NOTES
Microsoft Graph PowerShell SDK v2 on PowerShell 7. Install the modules listed in #Requires first, for example:
Install-Module Microsoft.Graph.Authentication, Microsoft.Graph.Files, Microsoft.Graph.Groups, Microsoft.Graph.Sites -Scope CurrentUser
Written for M365 Graph Cartographer (MGC). Every call matches a step of the scenario on the live site.

.LINK
https://thatm365guy.github.io/M365-Graph-Cartographer/#scenario-label-copilot-readiness
#>
[CmdletBinding()]
param(
    [string]$OutputFolder = (Join-Path (Get-Location) 'mgc-output'),
    [switch]$UseExistingConnection,
    [string[]]$SiteId,
    [int]$MaxFilesPerSite = 100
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

$Scopes = @('SensitivityLabel.Read', 'Group.Read.All', 'Sites.Read.All', 'Files.Read.All')
if (-not $UseExistingConnection) { Connect-MgGraph -Scopes $Scopes -NoWelcome }
$context = Get-MgContext
if (-not $context) { throw 'Not connected to Microsoft Graph. Run Connect-MgGraph first or drop -UseExistingConnection.' }
$appOnly = "$($context.AuthType)" -eq 'AppOnly'
$runFolder = Join-Path $OutputFolder ('label-copilot-readiness-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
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

function Get-FileExtension {
    # The extension of a drive item's name, lower case, or '' when it has none. Search can return a name without
    # the extension, so the last segment of webUrl is the fallback. As fileExtension in web/live/runner.js.
    param($Item)
    $name = "$(Get-Field $Item 'name')".Trim()
    if ($name -match '\.([A-Za-z0-9]+)$') { return $Matches[1].ToLowerInvariant() }
    $last = (("$(Get-Field $Item 'webUrl')" -split '[?#]')[0] -split '/')[-1]
    try { $last = [uri]::UnescapeDataString($last) } catch { Write-Verbose "Kept '$last' as it is." }
    if ($last.Trim() -match '\.([A-Za-z0-9]+)$') { return $Matches[1].ToLowerInvariant() }
    return ''
}

function Get-LabelSkipReason {
    # '' when the item is a file whose type can carry a sensitivity label, otherwise why it isn't sent to
    # extractSensitivityLabels. As labelSkipReason in web/live/runner.js. The types SharePoint and OneDrive extract
    # and display a label from (Learn, "Enable sensitivity labels for files in SharePoint and OneDrive", Supported
    # file types, checked 30 Nov 2026), plus PDF and MP4, which a SharePoint admin switches on separately.
    param($Item)
    $labelFileTypes = @('doc', 'docx', 'docm', 'dot', 'dotx', 'dotm',
        'xls', 'xlt', 'xla', 'xlc', 'xlm', 'xlw', 'xlsx', 'xltx', 'xlsm', 'xltm', 'xlam', 'xlsb',
        'ppt', 'pot', 'pps', 'ppa', 'pptx', 'ppsx', 'ppsxm', 'potx', 'ppam', 'pptm', 'potm', 'ppsm',
        'pdf', 'mp4')
    $folder = 'Skipped: folder'
    $type = "Skipped: this file type can$([char]0x2019)t carry a sensitivity label"
    if ($null -eq $Item) { return $type }
    if ($null -ne (Get-Field $Item 'folder')) { return $folder }
    $odataType = "$(Get-Field $Item '@odata.type')"
    if ($odataType -and $odataType -notmatch 'driveItem$') { return $type }
    $ext = Get-FileExtension $Item
    if (-not $ext) { if ($null -ne (Get-Field $Item 'file')) { return $type } else { return $folder } }
    if ($labelFileTypes -contains $ext) { return '' }
    return $type
}

function Get-SensitivityLabelList {
    # The labels in an extractSensitivityLabels answer. Microsoft Graph answers {labels: [...]} at the top level,
    # although Learn's example wraps it in value, so labels comes first and value.labels only when labels is missing.
    param($Response)
    if ($null -eq $Response) { return }
    # not Get-Field: a function's output unrolls an empty list to nothing, which would look like a missing one
    $labels = $null
    if ($Response -is [System.Collections.IDictionary]) { if ($Response.Contains('labels')) { $labels = $Response['labels'] } }
    elseif ($Response.PSObject.Properties['labels']) { $labels = $Response.PSObject.Properties['labels'].Value }
    if ($null -eq $labels) { $labels = Get-Field (Get-Field $Response 'value') 'labels' }
    foreach ($l in @($labels)) { if ($null -ne $l) { $l } }
}

function Get-LabelReadProblem {
    # Plain words for a failed extractSensitivityLabels call, from the error and the file's extension.
    param([string]$Message, [string]$Extension)
    if ($Message -match '\b423\b|Locked') { return @('locked', 'The file is locked, so its labels could not be read (for example, it uses double key encryption).') }
    if ($Message -match '\b415\b|UnsupportedMediaType') {
        if ($Extension -in 'pdf', 'mp4') { return @('unsupported', 'Microsoft Graph can''t read labels on this file type. Label support for PDF and MP4 files is switched on separately, so it may be switched off in this tenant (Set-SPOTenant -EnableSensitivityLabelforPDF or -EnableSensitivityLabelForVideoFiles).') }
        return @('unsupported', 'Microsoft Graph can''t read labels on this file type.')
    }
    if ($Message -match '\b404\b|itemNotFound') { return @('error', 'Microsoft Graph could not find it, or it is a folder.') }
    return @('error', $Message)
}

function Get-TenantSensitivityLabel {
    # GET /security/dataSecurityAndGovernance/sensitivityLabels (SensitivityLabel.Read, which always needs admin
    # consent), following @odata.nextLink through Get-GraphCollection. Invoke-MgGraphRequest only, so no extra module.
    Get-GraphCollection -Uri "$graph/v1.0/security/dataSecurityAndGovernance/sensitivityLabels"
}

function ConvertTo-LabelCatalogue {
    # Label ID (lower case) -> @{ Name; Parent }. Learn documents displayName and name, and no parent property: a
    # sublabel is listed in its parent's sublabels. A label found inside a parent keeps that parent even if it is also
    # listed at the top level. As labelNames in web/live/runner.js.
    param($Labels)
    $catalogue = @{}
    $walk = {
        param($Items, [string]$Parent)
        foreach ($l in @($Items)) {
            if ($null -eq $l) { continue }
            $id = "$(Get-Field $l 'id')".ToLowerInvariant()
            if (-not $id) { continue }
            $name = "$(Get-Field $l 'displayName')"
            if (-not $name) { $name = "$(Get-Field $l 'name')" }
            if (-not $name) { $name = $id }
            $keep = if ($Parent) { $Parent } elseif ($catalogue.ContainsKey($id)) { $catalogue[$id].Parent } else { '' }
            $catalogue[$id] = @{ Name = $name; Parent = $keep }
            $subs = Get-Field $l 'sublabels'
            if ($null -ne $subs) { & $walk $subs $name }
        }
    }
    & $walk $Labels ''
    return $catalogue
}

function Get-LabelDisplayName {
    # "Parent / Label" for a label ID, the label's own name for a top-level label, or "Unknown label (<id>)" when the
    # tenant's label list doesn't have it. '' when there is no list (it couldn't be read).
    param([string]$Id, $Catalogue)
    if ($null -eq $Catalogue -or -not $Id) { return '' }
    $key = $Id.ToLowerInvariant()
    if (-not $Catalogue.ContainsKey($key)) { return "Unknown label ($Id)" }
    $hit = $Catalogue[$key]
    if ($hit.Parent) { return "$($hit.Parent) / $($hit.Name)" }
    return $hit.Name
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

# Step 1: GET /security/dataSecurityAndGovernance/sensitivityLabels (SensitivityLabel.Read, admin consent; follows @odata.nextLink)
# Kept in memory for this run: step 4 joins each file's label IDs to these names.
$labelCatalogue = $null
$null = Invoke-ReadStep '1-labels' {
    $script:labelCatalogue = ConvertTo-LabelCatalogue @(Get-TenantSensitivityLabel)
    foreach ($id in $script:labelCatalogue.Keys | Sort-Object) {
        [pscustomobject]@{ Id = $id; Label = Get-LabelDisplayName $id $script:labelCatalogue; Name = $script:labelCatalogue[$id].Name; Parent = $script:labelCatalogue[$id].Parent }
    }
}
if ($null -eq $labelCatalogue) { Write-Warning "Label names aren't shown, only their IDs. An admin needs to approve SensitivityLabel.Read for the app registration (it always needs admin consent)." }

# Step 2: GET /groups/{id}?$select=assignedLabels (Microsoft 365 groups and their team sites)
$null = Invoke-ReadStep '2-group-container-labels' {
    Get-MgGroup -Filter "groupTypes/any(c:c eq 'Unified')" -All -Property id,displayName,assignedLabels |
        Select-Object Id, DisplayName, @{n = 'Label'; e = { ($_.AssignedLabels.DisplayName) -join ';' } }, @{n = 'Labelled'; e = { [bool]@($_.AssignedLabels).Count } }
}

# Step 3: GET /sites/getAllSites (or the sites named with -SiteId)
$sites = @(Invoke-ReadStep '3-sites' { Get-TargetSite -SiteId $SiteId | Select-Object @{n = 'Id'; e = { Get-Field $_ 'id' } }, @{n = 'Name'; e = { Get-Field $_ 'displayName' } }, @{n = 'WebUrl'; e = { Get-Field $_ 'webUrl' } } })

# Step 4: POST /drives/{id}/items/{id}/extractSensitivityLabels (read-only, uses POST)
$null = Invoke-ReadStep '4-file-labels' {
    foreach ($s in $sites) {
        try { $drive = Get-MgSiteDefaultDrive -SiteId $s.Id } catch { Write-Verbose "$($s.WebUrl): no default library"; continue }
        foreach ($item in Get-MgDriveItemChild -DriveId $drive.Id -DriveItemId 'root' -Top $MaxFilesPerSite) {
            # only files whose type can carry a label are sent: anything else answers 415, and a folder 404
            $skip = Get-LabelSkipReason $item
            if ($skip) { [pscustomobject]@{ Site = $s.Name; File = $item.Name; Label = ''; LabelId = ''; State = 'skipped'; Note = $skip }; continue }
            try {
                $r = Invoke-MgGraphRequest -Method POST -Uri "$graph/v1.0/drives/$($drive.Id)/items/$($item.Id)/extractSensitivityLabels" -OutputType PSObject  # read-only, uses POST
                $found = @(Get-SensitivityLabelList $r)
                $ids = @($found | ForEach-Object { "$(Get-Field $_ 'sensitivityLabelId')" })
                [pscustomobject]@{ Site = $s.Name; File = $item.Name; Label = (($ids | ForEach-Object { Get-LabelDisplayName $_ $labelCatalogue }) -join ';'); LabelId = $ids -join ';'; State = if ($found.Count) { 'labelled' } else { 'no label' }; Note = '' }
            } catch {
                # a failed read leaves Labels blank: it isn't "no label"
                $state, $note = Get-LabelReadProblem "$($_.Exception.Message)" (Get-FileExtension $item)
                [pscustomobject]@{ Site = $s.Name; File = $item.Name; Label = ''; LabelId = ''; State = $state; Note = $note }
            }
        }
    }
} -Note 'top-level items in the default library only; folders and file types that cannot carry a label are skipped'

# Step 5: outside Graph
Write-Skip 'Step 5: labelled-versus-unlabelled totals are in Purview content explorer or the SharePoint Advanced Management sensitivity label report, not Graph.'

Write-Information "Done. Results: $runFolder" -InformationAction Continue
