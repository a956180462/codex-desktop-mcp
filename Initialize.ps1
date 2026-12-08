[CmdletBinding()]
param([int]$Port = 18880, [string]$OriginHostname = 'codex-origin.example.com', [switch]$RefreshDesktop)
$ErrorActionPreference = 'Stop'
$runtimeRoot = if ($env:CODEX_DESKTOP_MCP_HOME) { $env:CODEX_DESKTOP_MCP_HOME } else { Join-Path $PSScriptRoot '.local' }
foreach ($part in @('', 'state', 'logs', 'credentials')) {
    New-Item -ItemType Directory -Path (Join-Path $runtimeRoot $part) -ErrorAction SilentlyContinue | Out-Null
}
$pythonExe = Join-Path $runtimeRoot 'venv/Scripts/python.exe'
if (!(Test-Path -LiteralPath $pythonExe)) {
    & python -m venv (Join-Path $runtimeRoot 'venv')
    if ($LASTEXITCODE) { throw 'venv creation failed' }
}
& $pythonExe -m pip install --disable-pip-version-check --cache-dir (Join-Path $runtimeRoot 'pip-cache') -r (Join-Path $PSScriptRoot 'requirements.txt')
if ($LASTEXITCODE) { throw 'dependency installation failed' }
$desktopPath = Join-Path $runtimeRoot 'desktop.json'
if ($RefreshDesktop -or !(Test-Path -LiteralPath $desktopPath)) {
    if (!$env:CODEX_APP_TOOLS_PIPE_PATH -or !$env:CODEX_THREAD_ID) {
        throw 'Run Initialize.ps1 from a Codex desktop task so the native pipe and caller chat are available.'
    }
    $desktop = @{pipe_path=$env:CODEX_APP_TOOLS_PIPE_PATH;caller_thread_id=$env:CODEX_THREAD_ID}
    if ($env:CODEX_APP_TOOLS_CALLER_HOST_ID) { $desktop.caller_host_id = $env:CODEX_APP_TOOLS_CALLER_HOST_ID }
    if ($env:CODEX_APP_TOOLS_TOKEN) { $desktop.token = $env:CODEX_APP_TOOLS_TOKEN }
    [IO.File]::WriteAllText($desktopPath, ($desktop | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
}
$deploymentPath = Join-Path $runtimeRoot 'deployment.json'
if (!(Test-Path -LiteralPath $deploymentPath)) {
    $deployment = @{port=$Port;origin_hostname=$OriginHostname;cloudflared='cloudflared.exe'}
    [IO.File]::WriteAllText($deploymentPath, ($deployment | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
}
Write-Output "Initialized: $runtimeRoot"
Write-Output 'Execution stays in the running desktop. Existing deployment settings are preserved.'
