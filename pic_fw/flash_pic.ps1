param(
    [string]$HexPath = (Join-Path $PSScriptRoot "build\icefun_pic.hex")
)

$ErrorActionPreference = "Stop"

$IpeCmd = "C:\Program Files\Microchip\MPLABX\v6.35\mplab_platform\mplab_ipe\ipecmd.exe"
if (-not (Test-Path $HexPath)) {
    throw "HEX file not found: $HexPath. Run build_pic.ps1 first."
}
$AbsHex = (Resolve-Path $HexPath).Path

Write-Host "Flashing PIC16LF1459 via PICkit 5 (board must be powered by USB, no -W)..."
& $IpeCmd -P16LF1459 -TPPK5 "-F$AbsHex" -M -OL
if ($LASTEXITCODE -ne 0) {
    throw "ipecmd failed with exit code $LASTEXITCODE"
}

Write-Host "Flash completed successfully."
