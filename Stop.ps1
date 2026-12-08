[CmdletBinding()]
param([switch]$HttpOnly)
$ErrorActionPreference = 'Stop'
$runtimeRoot = if ($env:CODEX_DESKTOP_MCP_HOME) { $env:CODEX_DESKTOP_MCP_HOME } else { Join-Path $PSScriptRoot '.local' }
$statePath = Join-Path $runtimeRoot 'processes.json'
if (!(Test-Path -LiteralPath $statePath)) { return }
$state = Get-Content -LiteralPath $statePath -Raw -Encoding utf8 | ConvertFrom-Json -AsHashtable
function Stop-OwnedTree([int]$targetId) {
    $children = Get-CimInstance Win32_Process -Filter "ParentProcessId=$targetId"
    foreach ($child in $children) { Stop-OwnedTree ([int]$child.ProcessId) }
    Stop-Process -Id $targetId -ErrorAction SilentlyContinue
}
$roles = if ($HttpOnly) { @('http') } else { @('tunnel','http') }
foreach ($role in $roles) {
    if (!$state.ContainsKey($role)) { continue }
    $entry = $state[$role]
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$($entry.pid)" -ErrorAction SilentlyContinue
    if ($proc -and $proc.CommandLine -like "*$($entry.marker)*") {
        Stop-OwnedTree ([int]$entry.pid)
        Write-Output "Stopped deployment process: $role PID $($entry.pid)"
    } elseif ($proc) { throw "PID $($entry.pid) no longer belongs to this deployment; not stopped" }
    $state.Remove($role)
}
[IO.File]::WriteAllText($statePath, ($state | ConvertTo-Json -Depth 8), [Text.UTF8Encoding]::new($false))
