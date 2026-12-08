param(
    [switch]$Clean,
    [switch]$Sim,
    [switch]$Synth,
    [switch]$Flash,
    [string]$Port = "COM17"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$env:PATH = "$Root\tools\oss-cad-suite\bin;$Root\tools\oss-cad-suite\lib;$Root\tools\xpack-riscv-none-elf-gcc-15.2.0-1\bin;$env:PATH"

if ($Clean) {
    Write-Host "=== Cleaning build/ ==="
    if (Test-Path "$Root\build") {
        Remove-Item "$Root\build\*" -Force -Recurse
    }
    if (-not $Sim -and -not $Synth -and -not $Flash) { exit 0 }
}

if (-not (Test-Path "$Root\build")) {
    New-Item -ItemType Directory -Path "$Root\build" | Out-Null
}

$RunAll = (-not $Sim -and -not $Synth -and -not $Flash)

# Always build firmware first
Write-Host "=== Building Monitor Firmware & RAM Example ==="
riscv-none-elf-gcc -g -march=rv32i -mabi=ilp32 -Os -ffreestanding -nostdlib -mno-relax -Wall -Wextra -T fw/linker.ld fw/start.S fw/monitor.c -lgcc -o build/monitor.elf
if ($LASTEXITCODE -ne 0) { throw "monitor.elf compile failed" }
riscv-none-elf-size build/monitor.elf
riscv-none-elf-objcopy -O binary build/monitor.elf build/monitor.bin
if ($LASTEXITCODE -ne 0) { throw "monitor.bin objcopy failed" }
python tools/bin2hex.py build/monitor.bin build/monitor.hex --words 2048
if ($LASTEXITCODE -ne 0) { throw "monitor.hex conversion failed" }

riscv-none-elf-gcc -g -march=rv32i -mabi=ilp32 -Os -ffreestanding -nostdlib -mno-relax -Wall -Wextra -T fw/examples/hello_ram/link_ram.ld fw/examples/hello_ram/start_ram.S fw/examples/hello_ram/hello_ram.c -lgcc -o build/hello_ram.elf
if ($LASTEXITCODE -ne 0) { throw "hello_ram.elf compile failed" }
riscv-none-elf-objcopy -O ihex build/hello_ram.elf build/hello_ram.ihex
if ($LASTEXITCODE -ne 0) { throw "hello_ram.ihex objcopy failed" }

if ($RunAll -or $Sim) {
    Write-Host "=== Running RV32I ISA Self-Test Simulation ==="
    riscv-none-elf-gcc -march=rv32i -mabi=ilp32 -nostdlib -mno-relax -T fw/tests/link_test.ld fw/tests/isa_test.S -o build/isa_test.elf
    if ($LASTEXITCODE -ne 0) { throw "isa_test compile failed" }
    riscv-none-elf-objcopy -O binary build/isa_test.elf build/isa_test.bin
    python tools/bin2hex.py build/isa_test.bin build/isa_test.hex --words 2048
    if ($LASTEXITCODE -ne 0) { throw "isa_test bin2hex failed" }

    iverilog -g2012 -o build/tb_rv32i.vvp rtl/rv32i_cpu.v rtl/uart.v rtl/led_matrix.v rtl/bram_rom.v rtl/bram_ram.v rtl/debug_core.v rtl/debug_transport_uart.v rtl/icefun_rv32i_top.v sim/tb_rv32i.v
    if ($LASTEXITCODE -ne 0) { throw "iverilog tb_rv32i failed" }
    vvp build/tb_rv32i.vvp
    if ($LASTEXITCODE -ne 0) { throw "vvp tb_rv32i failed" }

    Write-Host "=== Running Full SoC Monitor Simulation ==="
    iverilog -g2012 -o build/tb_soc.vvp rtl/rv32i_cpu.v rtl/uart.v rtl/led_matrix.v rtl/bram_rom.v rtl/bram_ram.v rtl/debug_core.v rtl/debug_transport_uart.v rtl/icefun_rv32i_top.v sim/tb_soc.v
    if ($LASTEXITCODE -ne 0) { throw "iverilog tb_soc failed" }
    vvp build/tb_soc.vvp
    if ($LASTEXITCODE -ne 0) { throw "vvp tb_soc failed" }

    Write-Host "=== Running Hardware Debug Core Simulation ==="
    iverilog -g2012 -o build/tb_debug.vvp rtl/rv32i_cpu.v rtl/uart.v rtl/led_matrix.v rtl/bram_rom.v rtl/bram_ram.v rtl/debug_core.v rtl/debug_transport_uart.v rtl/icefun_rv32i_top.v sim/tb_debug.v
    if ($LASTEXITCODE -ne 0) { throw "iverilog tb_debug failed" }
    vvp build/tb_debug.vvp
    if ($LASTEXITCODE -ne 0) { throw "vvp tb_debug failed" }
}

if ($RunAll -or $Synth) {
    Write-Host "=== Synthesizing & Routing for iceFUN (iCE40-HX8K CB132) ==="
    yosys -p "synth_ice40 -top icefun_rv32i_top -json build/soc.json" rtl/rv32i_cpu.v rtl/uart.v rtl/led_matrix.v rtl/bram_rom.v rtl/bram_ram.v rtl/debug_core.v rtl/debug_transport_uart.v rtl/icefun_rv32i_top.v
    if ($LASTEXITCODE -ne 0) { throw "yosys synthesis failed" }

    nextpnr-ice40 --hx8k --package cb132 --json build/soc.json --pcf constraints/iceFUN.pcf --asc build/soc.asc --freq 12 --opt-timing
    if ($LASTEXITCODE -ne 0) { throw "nextpnr-ice40 failed" }

    icepack build/soc.asc build/soc.bin
    if ($LASTEXITCODE -ne 0) { throw "icepack failed" }

    icetime -d hx8k -P cb132 -mtr build/soc.rpt build/soc.asc
    if ($LASTEXITCODE -ne 0) { throw "icetime failed" }
    Write-Host "Bitstream generated: build/soc.bin"
}

if ($Flash) {
    Write-Host "=== Flashing iceFUN on $Port ==="
    python tools/icefun_flash.py --port $Port build/soc.bin
    if ($LASTEXITCODE -ne 0) { throw "Flashing failed" }
}
