@echo off
setlocal
set "PSModulePath=%SystemRoot%\System32\WindowsPowerShell\v1.0\Modules"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -Command ^
  "$ErrorActionPreference='Stop';" ^
  "$packages=Get-AppxPackage -Name 'OpenAI.CodexPrimaryRuntime*' | Where-Object { $_.PublisherId -eq '3k8sg7r9htsxt' -and $_.InstallLocation } | Sort-Object { [version]$_.Version } -Descending;" ^
  "foreach ($pkg in $packages) {" ^
  "  $node=Join-Path $pkg.InstallLocation 'dependencies\node\bin\node.exe';" ^
  "  if (!(Test-Path -LiteralPath $node -PathType Leaf)) { continue };" ^
  "  $version=(Get-Item -LiteralPath $node).VersionInfo;" ^
  "  if ($version.ProductName -ne 'Node.js' -or $version.FileMajorPart -ne 24) { continue };" ^
  "  if ((Get-AuthenticodeSignature -LiteralPath $node).Status -ne 'Valid') { continue };" ^
  "  Write-Output $node; exit 0" ^
  "}; throw 'No signed Node.js 24 found in installed Codex runtimes.'"
exit /b %errorlevel%
