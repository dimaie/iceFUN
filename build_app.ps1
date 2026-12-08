param(
    [Parameter(Mandatory = $true)]
    [string[]]$Source,
    [string]$Name,
    [switch]$Upload,
    [string]$Port = "COM18"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$env:PATH = "$Root\tools\xpack-riscv-none-elf-gcc-15.2.0-1\bin;$env:PATH"

if (-not $Name) {
    $Name = [System.IO.Path]::GetFileNameWithoutExtension($Source[0])
}

if (-not (Test-Path "$Root\build")) {
    New-Item -ItemType Directory -Path "$Root\build" | Out-Null
}

$ElfPath  = "build/$Name.elf"
$IhexPath = "build/$Name.ihex"
$BinPath  = "build/$Name.bin"
$LstPath  = "build/$Name.lst"

Write-Host "=== Compiling $Name for iceFUN RV32I User RAM (0x00002000) ==="
$gccArgs = @(
    "-g", "-march=rv32i", "-mabi=ilp32", "-Os",
    "-ffreestanding", "-nostdlib", "-mno-relax",
    "-Wall", "-Wextra",
    "-Ifw",
    "-T", "fw/examples/hello_ram/link_ram.ld",
    "fw/examples/hello_ram/start_ram.S"
) + $Source + @("-lgcc", "-o", $ElfPath)

& riscv-none-elf-gcc @gccArgs
if ($LASTEXITCODE -ne 0) { throw "Compilation failed" }

riscv-none-elf-size $ElfPath
if ($LASTEXITCODE -ne 0) { throw "riscv-none-elf-size failed" }

riscv-none-elf-objcopy -O ihex $ElfPath $IhexPath
if ($LASTEXITCODE -ne 0) { throw "objcopy -O ihex failed" }

riscv-none-elf-objcopy -O binary $ElfPath $BinPath
if ($LASTEXITCODE -ne 0) { throw "objcopy -O binary failed" }

riscv-none-elf-objdump -d -S $ElfPath | Out-File -FilePath $LstPath -Encoding ascii
if ($LASTEXITCODE -ne 0) { throw "objdump failed" }

$binSize = (Get-Item $BinPath).Length
$maxBytes = 3072
if ($binSize -gt $maxBytes) {
    throw "Binary '$BinPath' is $binSize bytes, which exceeds the $maxBytes-byte (3 KiB) User RAM limit (0x2000..0x2BFF)."
}

Write-Host "Generated:"
Write-Host "  ELF:  $ElfPath"
Write-Host "  IHEX: $IhexPath ($binSize / $maxBytes bytes)"
Write-Host "  BIN:  $BinPath"
Write-Host "  LST:  $LstPath"

if ($Upload) {
    Write-Host "=== Uploading $IhexPath to $Port ==="
    python host/serial_term.py --port $Port --send-hex $IhexPath
    if ($LASTEXITCODE -ne 0) { throw "Upload failed" }
} else {
    Write-Host ""
    Write-Host "Next steps in PuTTY ($Port, 115200 8N1):"
    Write-Host "  1. Type 'load' + Enter (at the 'HEX:' prompt, paste the contents of $IhexPath)"
    Write-Host "  2. Type 'g 2000' + Enter to execute"
}
