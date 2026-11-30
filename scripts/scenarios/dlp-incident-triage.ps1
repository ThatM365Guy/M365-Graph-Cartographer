#Requires -Version 7.0
#Requires -Modules Microsoft.Graph.Authentication, Microsoft.Graph.Files, Microsoft.Graph.Mail, Microsoft.Graph.Security
<#
.SYNOPSIS
DLP incident triage (read-only example).

.DESCRIPTION
Purpose: A DLP alert is only the start; triage needs the matching activity, the content, its label and what was detected.

Scenario: https://thatm365guy.github.io/M365-Graph-Cartographer/#scenario-dlp-incident-triage

Scopes (delegated, read-only): SecurityAlert.Read.All, AuditLogsQuery.Read.All, Files.Read.All, SensitivityLabel.Read, Mail.ReadBasic, ExchangeMessageTrace.Read.All
Application permissions (only for steps that Microsoft Graph serves app-only): none
Entra roles: Security Reader for alerts; Audit Reader (Purview) for the audit search. Global Reader covers the reads in this script; Learn lists the least-privileged role for each call on its API page.
Licence: DLP alert investigation: Microsoft 365 or Office 365 E5/A5, E5 Compliance, or E5 Information Protection and Governance. Audit (Standard) covers 180 days.

What it doesn't do:
- It changes nothing in the tenant. It uses Get-Mg* cmdlets and GET requests only, plus these read-only calls that use POST (allow list in scripts/allowlist.json): auditLog/queries (step 2) and extractSensitivityLabels (step 7).
- It reads audit records with AuditLogsQuery.Read.All, which covers SharePoint, Exchange and endpoint records; Learn lists narrower workload permissions.
- Steps 4, 5 and 7 run only with -DriveId/-ItemId or -MessageId; step 6 only with -SenderAddress (message trace covers at most 10 days per query).
- Step 8 reads the beta sensitive types list, which Learn doesn't document; it may fail.
- It does not resolve or close alerts.
- With delegated access Graph returns another user's mailbox data only if you can open that mailbox; otherwise run it app-only (application permission Mail.ReadBasic.All) with -UseExistingConnection.
- It sends nothing anywhere except Microsoft Graph. The results stay in CSV files under -OutputFolder on this computer; keep them out of source control.

Tested: see scripts/tested.json (the copy you download from the page says whether this exact script has been tested)
This is an example to read before you run it. It is provided as-is, with no warranty. Run it in a test tenant first.

Each step writes one CSV file named after the step (for example 1-users.csv) into a new dated folder under -OutputFolder. A step that fails (missing permission, licence or role) prints a warning and the script goes on to the next step.

.PARAMETER OutputFolder
Folder for the results. The script creates a dated subfolder in it. Default: .\mgc-output.

.PARAMETER UseExistingConnection
Use the current Connect-MgGraph session instead of signing in again. Use it for an app-only session (certificate) when a step is application-only, or when you have already signed in with the scopes above.

.PARAMETER Days
How far back to look. Default 7 (message trace uses at most 10).

.PARAMETER WaitMinutes
How long to wait for the audit search. Default 30.

.PARAMETER MaxRecords
Upper limit on audit records read. Default 1000.

.PARAMETER DriveId
With -ItemId: the file in an alert (steps 4 and 7).

.PARAMETER ItemId
See -DriveId.

.PARAMETER UserPrincipalName
With -MessageId: the mailbox holding the message (step 5).

.PARAMETER MessageId
See -UserPrincipalName.

.PARAMETER SenderAddress
Sender to trace (step 6).

.EXAMPLE
./dlp-incident-triage.ps1 -Days 7 -SenderAddress someone@contoso.com

.NOTES
Microsoft Graph PowerShell SDK v2 on PowerShell 7. Install the modules listed in #Requires first, for example:
Install-Module Microsoft.Graph.Authentication, Microsoft.Graph.Files, Microsoft.Graph.Mail, Microsoft.Graph.Security -Scope CurrentUser
Written for M365 Graph Cartographer (MGC). Every call matches a step of the scenario on the live site.

.LINK
https://thatm365guy.github.io/M365-Graph-Cartographer/#scenario-dlp-incident-triage
#>
[CmdletBinding()]
param(
    [string]$OutputFolder = (Join-Path (Get-Location) 'mgc-output'),
    [switch]$UseExistingConnection,
    [int]$Days = 7,
    [int]$WaitMinutes = 30,
    [int]$MaxRecords = 1000,
    [string]$DriveId,
    [string]$ItemId,
    [string]$UserPrincipalName,
    [string]$MessageId,
    [string]$SenderAddress
)

Set-StrictMode -Version 1.0
$ErrorActionPreference = 'Stop'

$Scopes = @('SecurityAlert.Read.All', 'AuditLogsQuery.Read.All', 'Files.Read.All', 'SensitivityLabel.Read', 'Mail.ReadBasic', 'ExchangeMessageTrace.Read.All')
if (-not $UseExistingConnection) { Connect-MgGraph -Scopes $Scopes -NoWelcome }
$context = Get-MgContext
if (-not $context) { throw 'Not connected to Microsoft Graph. Run Connect-MgGraph first or drop -UseExistingConnection.' }
$appOnly = "$($context.AuthType)" -eq 'AppOnly'
$runFolder = Join-Path $OutputFolder ('dlp-incident-triage-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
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

function ConvertTo-ODataLiteral {
    # Doubles single quotes, so a value such as o'brien@contoso.com can sit inside '...' in an OData $filter.
    param([string]$Value)
    $Value.Replace("'", "''")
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

# Step 1: GET /security/alerts_v2?$filter=serviceSource eq 'dataLossPrevention'
$null = Invoke-ReadStep '1-dlp-alerts' {
    Get-MgSecurityAlertV2 -Filter "serviceSource eq 'dataLossPrevention' and createdDateTime ge $(Get-UtcStamp -DaysAgo $Days)" -All |
        Select-Object Id, Title, Severity, Status, CreatedDateTime, IncidentId, AlertWebUrl
}

# Steps 2 and 3: POST /security/auditLog/queries (read-only, uses POST), then GET /security/auditLog/queries/{id}/records
$null = Invoke-ReadStep '3-dlp-audit-records' {
    Get-AuditRecord -WaitMinutes $WaitMinutes -MaxRecords $MaxRecords -Body @{
        displayName = "MGC DLP matches $(Get-Date -Format 'yyyy-MM-dd HH:mm')"
        filterStartDateTime = Get-UtcStamp -DaysAgo $Days; filterEndDateTime = Get-UtcStamp
        recordTypeFilters = @('ComplianceDLPSharePoint', 'ComplianceDLPExchange', 'DLPEndpoint')
    }
}

# Step 4: GET /drives/{id}/items/{id}
if ($DriveId -and $ItemId) {
    $null = Invoke-ReadStep '4-file' { Get-MgDriveItem -DriveId $DriveId -DriveItemId $ItemId | Select-Object Id, Name, WebUrl, Size, LastModifiedDateTime, @{n = 'ModifiedBy'; e = { $_.LastModifiedBy.User.DisplayName } } }
} else { Write-Skip 'Steps 4 and 7 need -DriveId and -ItemId.' }

# Step 5: GET /users/{id}/messages/{id}
if ($UserPrincipalName -and $MessageId) {
    $null = Invoke-ReadStep '5-message' { Get-MgUserMessage -UserId $UserPrincipalName -MessageId $MessageId -Property id,subject,receivedDateTime,from,hasAttachments | Select-Object Id, Subject, ReceivedDateTime, @{n = 'From'; e = { $_.From.EmailAddress.Address } }, HasAttachments }
} else { Write-Skip 'Step 5 needs -UserPrincipalName and -MessageId.' }

# Step 6: GET /admin/exchange/tracing/messageTraces (both receivedDateTime bounds, at most 10 days)
if ($SenderAddress) {
    $null = Invoke-ReadStep '6-message-trace' {
        $filter = "receivedDateTime ge $(Get-UtcStamp -DaysAgo ([math]::Min($Days, 10))) and receivedDateTime le $(Get-UtcStamp) and senderAddress eq '$(ConvertTo-ODataLiteral $SenderAddress)'"
        Get-GraphCollection -Uri "$graph/v1.0/admin/exchange/tracing/messageTraces?`$filter=$([uri]::EscapeDataString($filter))" |
            Select-Object @{n = 'receivedDateTime'; e = { Get-Field $_ 'receivedDateTime' } }, @{n = 'senderAddress'; e = { Get-Field $_ 'senderAddress' } },
                @{n = 'recipientAddress'; e = { Get-Field $_ 'recipientAddress' } }, @{n = 'subject'; e = { Get-Field $_ 'subject' } }, @{n = 'status'; e = { Get-Field $_ 'status' } }
    }
} else { Write-Skip 'Step 6 needs -SenderAddress.' }

# Step 7: POST /drives/{id}/items/{id}/extractSensitivityLabels (read-only, uses POST)
if ($DriveId -and $ItemId) {
    $null = Invoke-ReadStep '7-file-labels' {
        # only a file whose type can carry a label is sent: anything else answers 415, and a folder 404
        $item = Get-MgDriveItem -DriveId $DriveId -DriveItemId $ItemId -Property 'id,name,webUrl,file,folder'
        $skip = Get-LabelSkipReason $item
        if ($skip) { Write-Skip "Step 7: $($item.Name). $skip"; return }
        try {
            $r = Invoke-MgGraphRequest -Method POST -Uri "$graph/v1.0/drives/$DriveId/items/$ItemId/extractSensitivityLabels" -OutputType PSObject  # read-only, uses POST
        } catch {
            $state, $note = Get-LabelReadProblem "$($_.Exception.Message)" (Get-FileExtension $item)
            Write-Warning "Step 7: $($item.Name): $state. $note"
            return
        }
        $found = @(Get-SensitivityLabelList $r)
        # label names: the tenant's label list (SensitivityLabel.Read, admin consent), read once; without it, IDs only
        $catalogue = $null
        if ($found.Count) {
            try { $catalogue = ConvertTo-LabelCatalogue @(Get-TenantSensitivityLabel) }
            catch { Write-Warning "Step 7: Label names aren't shown, only their IDs. An admin needs to approve SensitivityLabel.Read for the app registration (it always needs admin consent). ($($_.Exception.Message))" }
        }
        if (-not $found.Count) { [pscustomobject]@{ label = ''; sensitivityLabelId = ''; assignmentMethod = ''; state = 'no label' } }
        foreach ($l in $found) {
            $id = "$(Get-Field $l 'sensitivityLabelId')"
            [pscustomobject]@{ label = Get-LabelDisplayName $id $catalogue; sensitivityLabelId = $id; assignmentMethod = Get-Field $l 'assignmentMethod'; state = 'labelled' }
        }
    }
}

# Step 8: GET /beta/dataClassification/sensitiveTypes (not documented on Learn; may fail)
$null = Invoke-ReadStep '8-sensitive-types-beta' {
    Get-GraphCollection -Uri "$graph/beta/dataClassification/sensitiveTypes" |
        Select-Object @{n = 'id'; e = { Get-Field $_ 'id' } }, @{n = 'name'; e = { Get-Field $_ 'name' } }, @{n = 'publisherName'; e = { Get-Field $_ 'publisherName' } }
}

Write-Information "Done. Results: $runFolder" -InformationAction Continue
