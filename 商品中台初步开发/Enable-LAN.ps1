$ErrorActionPreference = 'Stop'
$runtime = & (Join-Path $PSScriptRoot 'Find-Node.cmd')
if ($LASTEXITCODE -ne 0 -or !$runtime) { throw 'Node.js 24 is required.' }
# Run manually as administrator. Normal startup does not change network policy.
if (Get-NetFirewallRule -Name 'Huichun-LAN-18710' -ErrorAction SilentlyContinue) {
    Set-NetFirewallRule -Name 'Huichun-LAN-18710' -Program $runtime
    return
}
New-NetFirewallRule -Name 'Huichun-LAN-18710' -DisplayName 'Huichun LAN HTTPS 18710' -Direction Inbound -Action Allow -Protocol TCP -LocalAddress '192.0.2.10' -LocalPort 18710 -RemoteAddress '192.0.2.0/24' -InterfaceAlias '以太网 2' -Program $runtime -Profile Any -EdgeTraversalPolicy Block -ErrorAction Stop
