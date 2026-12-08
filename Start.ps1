[CmdletBinding()]
param([switch]$WithTunnel)
$ErrorActionPreference = 'Stop'
$runtimeRoot = if ($env:CODEX_DESKTOP_MCP_HOME) { $env:CODEX_DESKTOP_MCP_HOME } else { Join-Path $PSScriptRoot '.local' }
$pythonExe = Join-Path $runtimeRoot 'venv/Scripts/python.exe'
$settings = Get-Content -LiteralPath (Join-Path $runtimeRoot 'deployment.json') -Raw -Encoding utf8 | ConvertFrom-Json
$statePath = Join-Path $runtimeRoot 'processes.json'
$state = if (Test-Path -LiteralPath $statePath) { Get-Content -LiteralPath $statePath -Raw -Encoding utf8 | ConvertFrom-Json -AsHashtable } else { @{} }
$launcher = Join-Path $PSScriptRoot 'run.py'
$roles = @('http','tunnel')
foreach ($role in $roles) {
    if ($role -eq 'tunnel' -and !$WithTunnel) { continue }
    if ($state.ContainsKey($role)) {
        $existing = Get-CimInstance Win32_Process -Filter "ProcessId=$($state[$role].pid)" -ErrorAction SilentlyContinue
        if ($existing -and $existing.CommandLine -like "*$($state[$role].marker)*") {
            Write-Output "Already running: $role PID $($existing.ProcessId)"
            continue
        }
    }
    if ($role -eq 'http') {
        if (Get-NetTCPConnection -LocalPort $settings.port -State Listen -ErrorAction SilentlyContinue) { throw "Port $($settings.port) is owned by another listener" }
    }
    if ($role -eq 'tunnel') {
        $configPath = Join-Path $runtimeRoot 'cloudflared.yml'
        if (!(Test-Path -LiteralPath $configPath)) { throw 'Cloudflare configuration is not provisioned yet' }
        $file = $settings.cloudflared
        $arguments = @('tunnel','--config',('"' + $configPath + '"'),'run')
        $marker = $configPath
    } else {
        $file = $pythonExe
        $arguments = @(('"' + $launcher + '"'),$role)
        $marker = "$launcher`" $role"
    }
    $proc = Start-Process -FilePath $file -ArgumentList $arguments -WorkingDirectory $runtimeRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $runtimeRoot "logs/$role.stdout.log") -RedirectStandardError (Join-Path $runtimeRoot "logs/$role.stderr.log")
    $state[$role] = @{pid=$proc.Id; marker=$marker; started_at=(Get-Date -Format o)}
    [IO.File]::WriteAllText($statePath, ($state | ConvertTo-Json -Depth 8), [Text.UTF8Encoding]::new($false))
    Start-Sleep -Milliseconds 800
    if ($proc.HasExited) { throw "$role exited; see $runtimeRoot/logs/$role.stderr.log" }
    Write-Output "Started: $role PID $($proc.Id)"
}
Write-Output "MCP endpoint: http://127.0.0.1:$($settings.port)/mcp"
