# C Software Development Guide — iceFUN RV32I SoC

This guide explains how to write, compile, inspect, upload, and run C programs on the **iceFUN RV32I processor**.

---

## 1. Overview & Memory Model

The SoC runs a 32-bit **RV32I** core at **12 MHz** with Harvard-unified 32-bit addressing:

| Region | Address Range | Size | Purpose |
|---|---|---|---|
| **Monitor ROM** | `0x0000_0000` – `0x0000_1FFF` | 8 KiB | Read-only BRAM holding `monitor.c` (`fw/start.S` + `fw/monitor.c`) |
| **User RAM** | `0x0000_2000` – `0x0000_2BFF` | **3 KiB** | Code, `.rodata`, `.data`, and `.bss` for loadable user C programs |
| **Monitor RAM & Stack** | `0x0000_2C00` – `0x0000_2FFF` | 1 KiB | Monitor variables and shared descending stack (`sp` starts at `0x3000`) |
| **MMIO Peripherals** | `0x1000_0000` – `0x1000_0028` | — | UART, LED matrix, buttons, speaker, RGB, timers, `SYS_INFO` |

When you run `g 2000` in the monitor:
1. The monitor calls `0x0000_2000` (`_start_ram` in [start_ram.S](file:///c:/Work/iceFUN/fw/examples/hello_ram/start_ram.S)).
2. `_start_ram` saves `ra` on the shared stack, zeroes `.bss`, and calls your `uint32_t ram_main(void)`.
3. When `ram_main()` returns, the monitor prints the `uint32_t` return value (`a0`) and elapsed clock cycles, then returns to the `rv32>` prompt.

---

## 2. Quick Start (One-Command Build)

Create a C file (for example `fw/examples/my_app.c`) with `#include "soc.h"` and a `ram_main` entry point:

```c
#include <stdint.h>
#include "soc.h"

static void putc_app(char c) {
    while (MMIO_UART_STATUS & UART_TX_BUSY) { }
    MMIO_UART_DATA = (uint8_t)c;
}

static void puts_app(const char *s) {
    while (*s) putc_app(*s++);
}

uint32_t ram_main(void) {
    puts_app("Hello from C!\r\n");
    MMIO_LED_MATRIX = 0xFF00FF00u;
    return 0xCAFE0001u;
}
```

Build it with [build_app.ps1](file:///c:/Work/iceFUN/build_app.ps1):

```powershell
powershell -ExecutionPolicy Bypass -File build_app.ps1 -Source fw/examples/my_app.c
```

This checks the 3,072-byte User RAM limit and outputs:
- `build/my_app.elf` — Linked ELF binary
- `build/my_app.ihex` — Intel HEX ready for `load`
- `build/my_app.bin` — Raw flat binary
- `build/my_app.lst` — Disassembly with interleaved C source

You can also pass multiple `.c` / `.S` source files:
```powershell
powershell -ExecutionPolicy Bypass -File build_app.ps1 -Source app/main.c,app/util.c -Name myapp
```

---

## 3. Manual Compilation Commands

If you prefer calling the bundled xPack RISC-V GCC (`tools/xpack-riscv-none-elf-gcc-15.2.0-1/bin`) directly:

```powershell
$env:PATH = "c:\Work\iceFUN\tools\xpack-riscv-none-elf-gcc-15.2.0-1\bin;$env:PATH"

riscv-none-elf-gcc -march=rv32i -mabi=ilp32 -Os -ffreestanding -nostdlib -mno-relax `
  -Wall -Wextra -Ifw -T fw/examples/hello_ram/link_ram.ld `
  fw/examples/hello_ram/start_ram.S fw/examples/my_app.c -lgcc -o build/my_app.elf

riscv-none-elf-size build/my_app.elf
riscv-none-elf-objcopy -O ihex build/my_app.elf build/my_app.ihex
riscv-none-elf-objdump -d -S build/my_app.elf > build/my_app.lst
```

### Why These Flags Matter
- `-march=rv32i -mabi=ilp32` — Targets the base 32-bit integer ISA (no `M` hardware multiply/divide or `C` compressed instructions).
- `-Os` — Optimizes for code size to fit comfortably inside the 3 KiB User RAM.
- `-ffreestanding -nostdlib` — Bare-metal build without OS `libc`/`crt0`.
- `-mno-relax` — Disables linker relaxation (prevents `gp`-relative assumptions since `gp` is not initialized).
- `-Ifw` — Makes `#include "soc.h"` resolve to [soc.h](file:///c:/Work/iceFUN/fw/soc.h).
- `-lgcc` — Links software helpers (`__mulsi3`, `__divsi3`, `__modsi3`, etc.) so `*`, `/`, and `%` work in C on RV32I.

---

## 4. Using Hardware Peripherals (`fw/soc.h`)

All registers in [soc.h](file:///c:/Work/iceFUN/fw/soc.h) are `volatile uint32_t` macros:

- **UART TX / RX (115200 8N1):**
  ```c
  // Transmit one byte
  while (MMIO_UART_STATUS & UART_TX_BUSY) { }
  MMIO_UART_DATA = (uint8_t)ch;

  // Non-blocking receive (bit 8 is 1 when a byte was popped from the 16-byte RX FIFO)
  uint32_t v = MMIO_UART_DATA;
  if (v & 0x100u) {
      uint8_t rx = (uint8_t)(v & 0xFFu);
  }
  ```
- **4×8 LED Matrix (`0x1000_0010`):**
  ```c
  // [7:0]=col0, [15:8]=col1, [23:16]=col2, [31:24]=col3 (1 = LED ON)
  MMIO_LED_MATRIX = 0x18244281u;
  ```
- **Push Buttons (`0x1000_0014`):**
  ```c
  // Active-high bits [3:0] = {key4, key3, key2, key1}
  uint32_t btns = MMIO_BUTTONS & 0xFu;
  ```
- **Piezo Speaker (`0x1000_0018`):**
  ```c
  // Half-period divider at 12 MHz: div = 6000000 / freq_hz; 0 = muted
  MMIO_SPEAKER = 6000000u / 440u; // 440 Hz (A4)
  ```
- **RGB Drivers (`0x1000_001C`):**
  ```c
  // Bits [2:0] = {blue, green, red}
  MMIO_RGB_LED = 0x04u; // Blue ON
  ```
- **Microsecond & Cycle Timers (`0x1000_0020`, `0x1000_0024`):**
  ```c
  uint32_t t0 = MMIO_TIMER_US;
  while ((uint32_t)(MMIO_TIMER_US - t0) < 50000u) { } // 50 ms delay
  uint32_t cyc = MMIO_TIMER_CYCLES;
  ```

---

## 5. Uploading & Running on the iceFUN Board

### Method A — PuTTY (Interactive)
1. Connect PuTTY to `COM18` (`115200` baud, `8N1`, Flow control: `None`).
2. At `rv32>`, type `load` and press **Enter** (you'll see `HEX:`).
3. Right-click inside PuTTY to paste the entire contents of `build/<name>.ihex`.
   *(Or paste `load :102000...` directly on the prompt line.)*
4. The monitor prints `Loaded <N> bytes [00002000..00002xxx]`.
5. Run your program with `g 2000` (or simply `g`, which defaults to `0x2000`).

### Method B — Command-Line Upload
*(Close PuTTY first so `COM18` is free.)*
```powershell
# Build and upload in one command:
powershell -ExecutionPolicy Bypass -File build_app.ps1 -Source fw/examples/my_app.c -Upload -Port COM18

# Or upload an existing .ihex:
python host/serial_term.py --port COM18 --send-hex build/my_app.ihex
```
Then reconnect with `python host/serial_term.py --port COM18` (or PuTTY) and run `g 2000`.

---

## 6. Inspecting Disassembly & Debugging

- **View generated assembly:** Open `build/<name>.lst` to verify exact instructions, addresses, and size.
- **Inspect RAM in the monitor:**
  - `d 2000 80` — Hex/ASCII dump of the first 128 bytes at `0x2000`
  - `rw 2000` — Read 32-bit word
  - `ww 2000 12345678` — Patch a word in RAM
- **Cycle profiling:** `g 2000` automatically prints `(X cycles)` after `ram_main()` returns.

---

## 7. Modifying & Rebuilding the ROM Monitor

If you edit the monitor itself ([monitor.c](file:///c:/Work/iceFUN/fw/monitor.c) or [start.S](file:///c:/Work/iceFUN/fw/start.S)):
1. Rebuild firmware, run both Verilog testbenches, and regenerate `build/soc.bin`:
   ```powershell
   powershell -ExecutionPolicy Bypass -File build.ps1
   ```
   *(Verify `monitor.bin` stays within the 8,192-byte ROM limit.)*
2. Flash the updated FPGA bitstream over `COM17`:
   ```powershell
   python tools/icefun_flash.py --port COM17 build/soc.bin
   ```

---

## 8. Constraints & Gotchas

- **3 KiB User RAM Limit:** `0x0000_2000`–`0x0000_2BFF` (3,072 bytes) holds all user code, `.rodata`, `.data`, and `.bss`. Keep strings short and avoid large global arrays.
- **No Standard Library (`libc`):** `<stdint.h>`, `<stdbool.h>`, and `<stddef.h>` compiler headers are available, but `printf`, `malloc`, and `string.h` functions are not linked — write small local helpers as in [hello_ram.c](file:///c:/Work/iceFUN/fw/examples/hello_ram/hello_ram.c).
- **Natural Alignment:** `uint32_t` pointers must be 4-byte aligned and `uint16_t` pointers 2-byte aligned (the CPU aligns bus transactions to 32-bit words via `eff_addr[31:2]`).
- **Stack Usage:** User programs share the monitor's stack (`0x2C00`–`0x3000`, ~1 KiB minus monitor variables). Avoid deep recursion or large stack buffers.
- **Returning vs. Resetting:** Returning from `ram_main()` cleanly resumes the monitor prompt; executing `asm volatile("ebreak");` jumps to `0x0000_0000` for a warm restart.
