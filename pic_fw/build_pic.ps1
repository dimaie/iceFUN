param(
    [switch]$Clean
)

$ErrorActionPreference = "Stop"

$Root = $PSScriptRoot
$BuildDir = Join-Path $Root "build"
$Xc8 = "C:\Program Files\Microchip\xc8\v3.10\bin\xc8-cc.exe"
$Dfp = "C:\Program Files\Microchip\MPLABX\v6.35\packs\Microchip\PIC12-16F1xxx_DFP\1.9.258\xc8"

if ($Clean -and (Test-Path $BuildDir)) {
    Remove-Item -Recurse -Force $BuildDir
}
New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null

$ElfOut = Join-Path $BuildDir "icefun_pic.elf"
$MapOut = Join-Path $BuildDir "icefun_pic.map"

$Args = @(
    "-mcpu=16LF1459",
    "-mdfp=$Dfp",
    "-O2",
    "-Wall",
    "-Wl,-Map=$MapOut",
    "-o", $ElfOut,
    (Join-Path $Root "main.c"),
    (Join-Path $Root "usb_cdc.c"),
    (Join-Path $Root "spi_flash.c")
)

Write-Host "Building PIC16LF1459 firmware..."
& $Xc8 @Args
if ($LASTEXITCODE -ne 0) {
    throw "XC8 build failed with exit code $LASTEXITCODE"
}

Write-Host "Build succeeded: $(Join-Path $BuildDir 'icefun_pic.hex')"
