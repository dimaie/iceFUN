#include "soc.h"

/* --------------------------------------------------------------------------
 * Low-level UART & Telnet-aware input
 * -------------------------------------------------------------------------- */
static void uart_putc(char c) {
    while (MMIO_UART_STATUS & UART_TX_BUSY) {
    }
    MMIO_UART_DATA = (uint8_t)c;
}

static void uart_puts(const char *s) {
    while (*s) {
        uart_putc(*s++);
    }
}

static uint8_t uart_getc_raw(void) {
    uint32_t v;
    do {
        v = MMIO_UART_DATA;
    } while ((v & 0x100u) == 0u);
    return (uint8_t)(v & 0xFFu);
}

static uint8_t uart_getc(void) {
    for (;;) {
        uint8_t b = uart_getc_raw();
        if (b != 0xFFu) {
            return b;
        }
        /* Filter Telnet IAC (0xFF) sequences cleanly */
        uint8_t cmd = uart_getc_raw();
        if (cmd == 0xFFu) {
            return 0xFFu;
        }
        if (cmd >= 251u && cmd <= 254u) {
            (void)uart_getc_raw(); /* WILL/WONT/DO/DONT option */
        } else if (cmd == 250u) {
            /* Subnegotiation: skip until IAC SE (255, 240) */
            for (;;) {
                if (uart_getc_raw() == 0xFFu && uart_getc_raw() == 240u) {
                    break;
                }
            }
        }
    }
}

static void delay_us(uint32_t us) {
    uint32_t start = MMIO_TIMER_US;
    while ((uint32_t)(MMIO_TIMER_US - start) < us) {
    }
}

/* --------------------------------------------------------------------------
 * Formatting & Parsing Helpers
 * -------------------------------------------------------------------------- */
static void put_hex_n(uint32_t val, int digits) {
    for (int i = digits - 1; i >= 0; i--) {
        uint32_t nib = (val >> (i * 4)) & 0xFu;
        uart_putc((char)(nib < 10u ? ('0' + nib) : ('A' + nib - 10u)));
    }
}

static void put_hex32(uint32_t val) { put_hex_n(val, 8); }
static void put_hex16(uint16_t val) { put_hex_n(val, 4); }
static void put_hex8(uint8_t val)   { put_hex_n(val, 2); }

static void put_dec(uint32_t val) {
    char buf[11];
    int n = 0;
    if (val == 0u) {
        uart_putc('0');
        return;
    }
    while (val > 0u) {
        buf[n++] = (char)('0' + (val % 10u));
        val /= 10u;
    }
    while (n > 0) {
        uart_putc(buf[--n]);
    }
}

static int hex_val(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static int parse_hex(const char *s, uint32_t *out) {
    if (!s || !*s) return 0;
    if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) s += 2;
    if (!*s) return 0;
    uint32_t v = 0;
    while (*s) {
        int d = hex_val(*s++);
        if (d < 0) return 0;
        v = (v << 4) | (uint32_t)d;
    }
    *out = v;
    return 1;
}

static int parse_u32(const char *s, uint32_t *out) {
    if (!s || !*s) return 0;
    if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) {
        return parse_hex(s + 2, out);
    }
    uint32_t v = 0;
    while (*s) {
        char c = *s++;
        if (c < '0' || c > '9') return 0;
        v = v * 10u + (uint32_t)(c - '0');
    }
    *out = v;
    return 1;
}

static int str_eq(const char *a, const char *b) {
    while (*a && *b) {
        if (*a != *b) return 0;
        a++;
        b++;
    }
    return *a == *b;
}

static uint8_t last_was_cr = 0;

static int read_line(char *buf, int maxlen) {
    int len = 0;
    for (;;) {
        uint8_t c = uart_getc();
        if (c == '\n' && last_was_cr) {
            last_was_cr = 0;
            continue;
        }
        last_was_cr = (c == '\r');

        if (c == '\r' || c == '\n') {
            uart_puts("\r\n");
            buf[len] = '\0';
            return len;
        }
        if (c == 0x03u) { /* Ctrl-C */
            uart_puts("^C\r\n");
            buf[0] = '\0';
            return -1;
        }
        if (c == '\b' || c == 0x7Fu) {
            if (len > 0) {
                len--;
                uart_puts("\b \b");
            }
            continue;
        }
        if (c >= 0x20u && c <= 0x7Eu && len < maxlen - 1) {
            buf[len++] = (char)c;
            uart_putc((char)c);
        }
    }
}

static int split_args(char *line, char *argv[], int max_args) {
    int argc = 0;
    char *p = line;
    while (*p && argc < max_args) {
        while (*p == ' ' || *p == '\t') p++;
        if (!*p) break;
        argv[argc++] = p;
        while (*p && *p != ' ' && *p != '\t') p++;
        if (*p) *p++ = '\0';
    }
    return argc;
}

/* --------------------------------------------------------------------------
 * Commands
 * -------------------------------------------------------------------------- */
static void cmd_help(void) {
    uart_puts(
        "iceFUN RV32I Monitor Commands:\r\n"
        "  help | ?                 Show this help\r\n"
        "  info                     Show SoC ID, memory map, uptime\r\n"
        "  d <addr> [len]           Hex/ASCII dump (addr hex, len dec/0x)\r\n"
        "  rw|rh|rb <addr>          Read 32/16/8-bit from hex addr\r\n"
        "  ww|wh|wb <addr> <val>    Write 32/16/8-bit hex value\r\n"
        "  fill <addr> <len> <byte> Fill memory range\r\n"
        "  load                     Upload Intel HEX into RAM\r\n"
        "  g [addr]                 Execute code at hex addr (def 2000)\r\n"
        "  led <hex32>              Set 4x8 LED matrix\r\n"
        "  btn                      Read push buttons (key1..key4)\r\n"
        "  beep <hz> <ms>           Play piezo tone\r\n"
        "  rgb <0..7>               Set RGB LED bits {B,G,R}\r\n"
        "  demo                     Run RAM + LED + RGB quick test\r\n"
        "  reset                    Warm restart monitor\r\n"
    );
}

static void cmd_info(void) {
    uint32_t id = MMIO_SYS_INFO;
    uart_puts("SoC ID: ");
    uart_putc((char)((id >> 24) & 0xFF));
    uart_putc((char)((id >> 16) & 0xFF));
    uart_putc((char)((id >> 8) & 0xFF));
    uart_putc((char)(id & 0xFF));
    uart_puts(" (0x"); put_hex32(id); uart_puts(") @ 12 MHz\r\n");
    uart_puts("ROM: 00000000..00001FFF (8 KiB)\r\n");
    uart_puts("RAM: 00002000..00002BFF (3 KiB user), 2C00..2FFF (mon)\r\n");
    uart_puts("Uptime: "); put_dec(MMIO_TIMER_US / 1000u); uart_puts(" ms, Cycles: ");
    put_dec(MMIO_TIMER_CYCLES); uart_puts("\r\n");
}

static void cmd_dump(uint32_t addr, uint32_t len) {
    if (len == 0u) len = 64u;
    if (len > 4096u) len = 4096u;
    for (uint32_t off = 0; off < len; off += 16u) {
        uint32_t row_addr = addr + off;
        put_hex32(row_addr);
        uart_puts(": ");
        for (uint32_t i = 0; i < 16u; i++) {
            if (off + i < len) {
                uint8_t b = *(volatile uint8_t *)(row_addr + i);
                put_hex8(b);
            } else {
                uart_puts("  ");
            }
            uart_putc(' ');
        }
        uart_putc('|');
        for (uint32_t i = 0; i < 16u && (off + i < len); i++) {
            uint8_t b = *(volatile uint8_t *)(row_addr + i);
            uart_putc((b >= 0x20u && b <= 0x7Eu) ? (char)b : '.');
        }
        uart_puts("|\r\n");
    }
}

static int read_ihex_line(char *buf, int maxlen) {
    int len = 0;
    for (;;) {
        uint8_t c = uart_getc();
        if (c == '\n' && last_was_cr) {
            last_was_cr = 0;
            continue;
        }
        last_was_cr = (c == '\r');

        if (c == '\r' || c == '\n') {
            buf[len] = '\0';
            return len;
        }
        if (c == 0x03u) { /* Ctrl-C */
            buf[0] = '\0';
            return -1;
        }
        if (c >= 0x20u && c <= 0x7Eu && len < maxlen - 1) {
            buf[len++] = (char)c;
        }
    }
}

static int parse_hex_byte(const char *p, uint8_t *out) {
    int hi = hex_val(p[0]);
    int lo = hex_val(p[1]);
    if (hi < 0 || lo < 0) return 0;
    *out = (uint8_t)((hi << 4) | lo);
    return 1;
}

static void cmd_load(const char *first_line) {
    char line[128];
    uint32_t upper_addr = 0;
    uint32_t total_bytes = 0;
    uint32_t min_addr = 0xFFFFFFFFu;
    uint32_t max_addr = 0u;
    uint32_t errors = 0;
    int aborted = 0;

    /* Clear any stale RX overrun before streaming */
    (void)MMIO_UART_STATUS;
    if (!first_line) {
        uart_puts("HEX:\r\n");
    }

    for (;;) {
        const char *rec = first_line;
        if (first_line) {
            first_line = 0;
        } else {
            int r = read_ihex_line(line, sizeof(line));
            if (r <= 0) {
                aborted = 1;
                break;
            }
            rec = line;
        }

        if (rec[0] != ':') {
            errors++;
            continue;
        }
        int slen = 0;
        while (rec[slen]) slen++;
        if (slen < 11 || ((slen - 1) & 1) != 0) {
            errors++;
            continue;
        }

        uint8_t count, ah, al, rtype;
        if (!parse_hex_byte(&rec[1], &count) ||
            !parse_hex_byte(&rec[3], &ah) ||
            !parse_hex_byte(&rec[5], &al) ||
            !parse_hex_byte(&rec[7], &rtype)) {
            errors++;
            continue;
        }
        if (slen != 11 + (int)count * 2) {
            errors++;
            continue;
        }

        uint8_t sum = (uint8_t)(count + ah + al + rtype);
        uint8_t data[64];
        if (count > sizeof(data)) {
            errors++;
            continue;
        }
        int ok = 1;
        for (uint8_t i = 0; i < count; i++) {
            if (!parse_hex_byte(&rec[9 + i * 2], &data[i])) { ok = 0; break; }
            sum = (uint8_t)(sum + data[i]);
        }
        uint8_t cksum;
        if (!ok || !parse_hex_byte(&rec[9 + count * 2], &cksum)) {
            errors++;
            continue;
        }
        sum = (uint8_t)(sum + cksum);
        if (sum != 0u) {
            errors++;
            continue;
        }

        uint32_t addr16 = ((uint32_t)ah << 8) | (uint32_t)al;
        if (rtype == 0x00u) {
            uint32_t base = upper_addr | addr16;
            for (uint8_t i = 0; i < count; i++) {
                uint32_t a = base + i;
                *(volatile uint8_t *)a = data[i];
                if (a < min_addr) min_addr = a;
                if (a > max_addr) max_addr = a;
            }
            total_bytes += count;
        } else if (rtype == 0x01u) {
            break;
        } else if (rtype == 0x04u && count == 2u) {
            upper_addr = ((uint32_t)data[0] << 24) | ((uint32_t)data[1] << 16);
        }
    }

    uint32_t st = MMIO_UART_STATUS;
    if (aborted && total_bytes == 0u && errors == 0u) {
        uart_puts("Load aborted.\r\n");
        return;
    }
    uart_puts("Loaded "); put_dec(total_bytes); uart_puts(" bytes");
    if (total_bytes > 0u) {
        uart_puts(" ["); put_hex32(min_addr);
        uart_puts(".."); put_hex32(max_addr); uart_putc(']');
    }
    if (errors > 0u || (st & UART_RX_OVERRUN)) {
        uart_puts(" ("); put_dec(errors); uart_puts(" err");
        if (st & UART_RX_OVERRUN) uart_puts(", overrun");
        uart_putc(')');
    } else if (aborted) {
        uart_puts(" (no EOF)");
    }
    uart_puts("\r\n");
}

static void cmd_beep(uint32_t freq_hz, uint32_t ms) {
    if (freq_hz == 0u || ms == 0u) {
        MMIO_SPEAKER = 0u;
        return;
    }
    uint32_t div = (CLK_FREQ_HZ / 2u) / freq_hz;
    if (div > 0xFFFFu) div = 0xFFFFu;
    if (div == 0u) div = 1u;
    MMIO_SPEAKER = div;
    delay_us(ms * 1000u);
    MMIO_SPEAKER = 0u;
}

static void cmd_demo(void) {
    uart_puts("Testing user RAM 0x2000..0x20FF... ");
    volatile uint32_t *ram = (volatile uint32_t *)RAM_BASE;
    int err = 0;
    for (uint32_t i = 0; i < 64u; i++) {
        ram[i] = 0xA5A50000u ^ (i * 0x01010101u);
    }
    for (uint32_t i = 0; i < 64u; i++) {
        uint32_t exp = 0xA5A50000u ^ (i * 0x01010101u);
        if (ram[i] != exp) err++;
    }
    uart_puts(err == 0 ? "PASS\r\n" : "FAIL\r\n");

    uint32_t saved_led = MMIO_LED_MATRIX;
    for (int k = 0; k < 4; k++) {
        MMIO_LED_MATRIX = 0xFFu << (k * 8);
        MMIO_RGB_LED = (uint32_t)(k + 1);
        delay_us(20000u);
    }
    MMIO_RGB_LED = 0u;
    MMIO_LED_MATRIX = saved_led;
}

/* --------------------------------------------------------------------------
 * Main Monitor Loop
 * -------------------------------------------------------------------------- */
int main(void) {
    char line[96];
    char *argv[6];

    MMIO_LED_MATRIX = 0x81422418u;
    MMIO_RGB_LED    = 0x02u; /* green */
    MMIO_SPEAKER    = 0u;

    uart_puts("\r\n========================================\r\n");
    uart_puts(" iceFUN RV32I SoC Monitor v1.0 (12 MHz)\r\n");
    uart_puts(" Type 'help' for commands.\r\n");
    uart_puts("========================================\r\n");

    for (;;) {
        uart_puts("rv32> ");
        int len = read_line(line, sizeof(line));
        if (len <= 0) continue;

        int argc = split_args(line, argv, 6);
        if (argc == 0) continue;

        const char *cmd = argv[0];
        uint32_t a1 = 0, a2 = 0, a3 = 0;

        if (str_eq(cmd, "help") || str_eq(cmd, "?")) {
            cmd_help();
        } else if (str_eq(cmd, "info")) {
            cmd_info();
        } else if (str_eq(cmd, "d") && argc >= 2 && parse_hex(argv[1], &a1)) {
            a2 = 64u;
            if (argc >= 3 && !parse_u32(argv[2], &a2)) { uart_puts("ERR: len\r\n"); continue; }
            cmd_dump(a1, a2);
        } else if (str_eq(cmd, "rw") && argc == 2 && parse_hex(argv[1], &a1)) {
            uint32_t v = *(volatile uint32_t *)(a1 & ~3u);
            put_hex32(a1 & ~3u); uart_puts(": "); put_hex32(v); uart_puts("\r\n");
        } else if (str_eq(cmd, "rh") && argc == 2 && parse_hex(argv[1], &a1)) {
            uint16_t v = *(volatile uint16_t *)(a1 & ~1u);
            put_hex32(a1 & ~1u); uart_puts(": "); put_hex16(v); uart_puts("\r\n");
        } else if (str_eq(cmd, "rb") && argc == 2 && parse_hex(argv[1], &a1)) {
            uint8_t v = *(volatile uint8_t *)a1;
            put_hex32(a1); uart_puts(": "); put_hex8(v); uart_puts("\r\n");
        } else if (str_eq(cmd, "ww") && argc == 3 && parse_hex(argv[1], &a1) && parse_hex(argv[2], &a2)) {
            *(volatile uint32_t *)(a1 & ~3u) = a2;
        } else if (str_eq(cmd, "wh") && argc == 3 && parse_hex(argv[1], &a1) && parse_hex(argv[2], &a2)) {
            *(volatile uint16_t *)(a1 & ~1u) = (uint16_t)a2;
        } else if (str_eq(cmd, "wb") && argc == 3 && parse_hex(argv[1], &a1) && parse_hex(argv[2], &a2)) {
            *(volatile uint8_t *)a1 = (uint8_t)a2;
        } else if (str_eq(cmd, "fill") && argc == 4 && parse_hex(argv[1], &a1) &&
                   parse_u32(argv[2], &a2) && parse_hex(argv[3], &a3)) {
            for (uint32_t i = 0; i < a2; i++) {
                *(volatile uint8_t *)(a1 + i) = (uint8_t)a3;
            }
        } else if (str_eq(cmd, "load")) {
            cmd_load((argc >= 2 && argv[1][0] == ':') ? argv[1] : 0);
        } else if (str_eq(cmd, "g")) {
            a1 = RAM_BASE;
            if (argc >= 2 && !parse_hex(argv[1], &a1)) { uart_puts("ERR: addr\r\n"); continue; }
            uart_puts("Go 0x"); put_hex32(a1); uart_puts("...\r\n");
            uint32_t t0 = MMIO_TIMER_CYCLES;
            uint32_t (*fn)(void) = (uint32_t (*)(void))a1;
            uint32_t ret = fn();
            uint32_t dt = MMIO_TIMER_CYCLES - t0;
            uart_puts("\r\nReturned 0x"); put_hex32(ret);
            uart_puts(" ("); put_dec(dt); uart_puts(" cycles)\r\n");
        } else if (str_eq(cmd, "led") && argc == 2 && parse_hex(argv[1], &a1)) {
            MMIO_LED_MATRIX = a1;
        } else if (str_eq(cmd, "btn")) {
            uint32_t b = MMIO_BUTTONS & 0xFu;
            uart_puts("Buttons: 0x"); put_hex8((uint8_t)b);
            uart_puts(" [K4..K1]=");
            for (int i = 3; i >= 0; i--) uart_putc((b & (1u << i)) ? '1' : '0');
            uart_puts("\r\n");
        } else if (str_eq(cmd, "beep") && argc == 3 && parse_u32(argv[1], &a1) && parse_u32(argv[2], &a2)) {
            cmd_beep(a1, a2);
        } else if (str_eq(cmd, "rgb") && argc == 2 && parse_u32(argv[1], &a1)) {
            MMIO_RGB_LED = a1 & 7u;
        } else if (str_eq(cmd, "demo")) {
            cmd_demo();
        } else if (str_eq(cmd, "reset")) {
            uart_puts("Resetting...\r\n");
            delay_us(1000u);
            void (*rst)(void) = (void (*)(void))ROM_BASE;
            rst();
        } else {
            uart_puts("Unknown/bad command. Try 'help'.\r\n");
        }
    }
}
