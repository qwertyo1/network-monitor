param(
    [string]$HostName = "",
    [string]$RemoteDir = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path

# Load optional local defaults from .deploy.local (gitignored)
$localCfg = @{}
$localCfgPath = Join-Path $RepoRoot ".deploy.local"
if (Test-Path $localCfgPath) {
    foreach ($rawLine in Get-Content $localCfgPath -Encoding UTF8) {
        $line = $rawLine.Trim()
        if (-not $line -or $line.StartsWith("#") -or -not $line.Contains("=")) { continue }
        $parts = $line.Split("=", 2)
        $localCfg[$parts[0].Trim()] = $parts[1].Trim()
    }
}

if (-not $HostName) {
    if ($env:NETMON_DEPLOY_HOST) { $HostName = $env:NETMON_DEPLOY_HOST }
    elseif ($localCfg["DEPLOY_HOST"]) { $HostName = $localCfg["DEPLOY_HOST"] }
}
if (-not $RemoteDir) {
    if ($env:NETMON_DEPLOY_DIR) { $RemoteDir = $env:NETMON_DEPLOY_DIR }
    elseif ($localCfg["DEPLOY_DIR"]) { $RemoteDir = $localCfg["DEPLOY_DIR"] }
    else { $RemoteDir = "network-monitor" }
}

if (-not $HostName) {
    Write-Error @"
Missing target host. Provide -HostName <user@host> or create a gitignored .deploy.local file:
  DEPLOY_HOST=pi@raspberrypi
  DEPLOY_DIR=network-monitor
"@
    exit 1
}

$SshOpts = @("-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=accept-new")

Write-Host "==> Preparing remote directories on $HostName..."
& ssh @SshOpts $HostName "mkdir -p $RemoteDir/netmon $RemoteDir/systemd $RemoteDir/tests $RemoteDir/data ~/.config/systemd/user"

Write-Host "==> Copying project files (never overwriting .env or data/)..."
& scp @SshOpts "$RepoRoot\requirements.txt" "$RepoRoot\.env.example" "$RepoRoot\README.md" "${HostName}:$RemoteDir/"
& scp @SshOpts "$RepoRoot\netmon\*.py" "${HostName}:$RemoteDir/netmon/"
& scp @SshOpts "$RepoRoot\tests\*.py" "${HostName}:$RemoteDir/tests/"
& scp @SshOpts "$RepoRoot\systemd\network-monitor.service" "${HostName}:$RemoteDir/systemd/"

Write-Host "==> Normalizing line endings and installing systemd user unit..."
$remoteCmd = @"
sed -i 's/\r$//' $RemoteDir/systemd/network-monitor.service $RemoteDir/.env.example
cp $RemoteDir/systemd/network-monitor.service ~/.config/systemd/user/network-monitor.service
systemctl --user daemon-reload
systemctl --user enable network-monitor.service
if [ -f "$RemoteDir/.env" ]; then
    systemctl --user restart network-monitor.service
    systemctl --user status network-monitor.service --no-pager -n 10
else
    echo "NOTE: $RemoteDir/.env not found yet; create it before starting the service."
fi
"@
$remoteCmd = $remoteCmd -replace "`r`n", "`n"
& ssh @SshOpts $HostName $remoteCmd

Write-Host "==> Deploy complete."
