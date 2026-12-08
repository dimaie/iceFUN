#include "../../soc.h"

static void putc_ram(char c) {
    while (MMIO_UART_STATUS & UART_TX_BUSY) {
    }
    MMIO_UART_DATA = (uint8_t)c;
}

static void puts_ram(const char *s) {
    while (*s) {
        putc_ram(*s++);
    }
}

uint32_t ram_main(void) {
    puts_ram("Hello from user RAM on iceFUN RV32I!\r\n");
    MMIO_LED_MATRIX = 0x18244281u;
    MMIO_RGB_LED    = 0x04u; /* blue */
    return 0x12345678u;
}
