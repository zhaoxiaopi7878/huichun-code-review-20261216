$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$runtime = (Get-Command node -ErrorAction SilentlyContinue).Source
if (!$runtime) {
    $runtime = & (Join-Path $PSScriptRoot 'Find-Node.cmd')
}
if (!$runtime) { throw 'Node.js 24 is required.' }
$env:PORT = '8710'
Remove-Item Env:TEST_DB -ErrorAction SilentlyContinue
$address = 'http://127.0.0.1:8710/'
try {
    $current = Invoke-WebRequest -UseBasicParsing -Uri ($address+'app.js') -TimeoutSec 2
    if ($current.StatusCode -eq 200 -and $current.Content -match 'openEditor') {
        Write-Host "Running at $address"
        return
    }
} catch {}
& $runtime server.mjs
