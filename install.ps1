# PR Subtitle Assistant - installer (Junction -> panel/)
# Creates a directory junction in the user CEP extensions folder pointing directly
# to <root>\panel and enables CEP debug mode. Edits to panel\ apply immediately.
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$src = Join-Path $root "panel"
$extDir = Join-Path $env:APPDATA "Adobe\CEP\extensions"
$dst = Join-Path $extDir "com.dsh.prsubtitle"

if (-not (Test-Path (Join-Path $src "CSXS\manifest.xml"))) {
    Write-Host "[Error] Missing panel\CSXS\manifest.xml under $root" -ForegroundColor Red
    exit 1
}
if (-not (Test-Path $extDir)) { New-Item -ItemType Directory -Path $extDir -Force | Out-Null }

if (Test-Path $dst) {
    $item = Get-Item $dst -Force
    try {
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            [System.IO.Directory]::Delete($dst, $false)
        } else {
            Remove-Item -LiteralPath $dst -Recurse -Force
        }
    } catch {
        Write-Host "[Error] Close Premiere Pro before reinstalling: $($_.Exception.Message)" -ForegroundColor Red
        exit 1
    }
}

New-Item -ItemType Junction -Path $dst -Target $src | Out-Null
Write-Host "Extension linked (Junction): $dst"
Write-Host "                         -> $src"

foreach ($v in 9..28) {
    $key = "HKCU:\Software\Adobe\CSXS.$v"
    if (-not (Test-Path $key)) { New-Item -Path $key -Force | Out-Null }
    Set-ItemProperty -Path $key -Name PlayerDebugMode -Value "1" -Type String
}
Write-Host "CEP PlayerDebugMode enabled (CSXS.9 - CSXS.28)."
Write-Host ""
Write-Host "Done. Restart Premiere Pro (or reopen the panel), then: Window > Extensions > PR Subtitle Assistant"
