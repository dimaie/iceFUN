#include <xc.h>
#include <stdint.h>
#include "usb_cdc.h"
#include "spi_flash.h"

// ============================================================================
// PIC16LF1459 Configuration Words
// ============================================================================
// CONFIG1
#pragma config FOSC     = INTOSC   // Internal oscillator (HFINTOSC)
#pragma config WDTE     = OFF      // Watchdog Timer disabled
#pragma config PWRTE    = ON       // Power-up Timer enabled
#pragma config MCLRE    = ON       // MCLR/VPP pin function is MCLR
#pragma config CP       = OFF      // Program memory code protection disabled
#pragma config BOREN    = ON       // Brown-out Reset enabled
#pragma config CLKOUTEN = ON       // 12 MHz CLKOUT enabled on RA4 -> FPGA P7
#pragma config IESO     = OFF      // Internal/External Switchover disabled
#pragma config FCMEN    = OFF      // Fail-Safe Clock Monitor disabled

// CONFIG2
#pragma config WRT      = OFF      // Flash self-write protection off
#pragma config CPUDIV   = NOCLKDIV // 48 MHz CPU system clock (no divide)
#pragma config USBLSCLK = 48MHz    // USB Low-Speed clock expects 48 MHz
#pragma config PLLMULT  = 3x       // 16 MHz * 3 = 48 MHz
#pragma config PLLEN    = ENABLED  // PLL enabled
#pragma config STVREN   = ON       // Stack Overflow/Underflow Reset enabled
#pragma config BORV     = LO       // Brown-out Reset low trip point
#pragma config LPBOR    = OFF      // Low-Power BOR disabled
#pragma config LVP      = ON       // Low-Voltage Programming enabled

#define _XTAL_FREQ 48000000UL

// ============================================================================
// iceFUNprog Protocol Opcodes
// ============================================================================
#define CMD_DONE         0xB0
#define CMD_GET_VER      0xB1
#define CMD_RESET_FPGA   0xB2
#define CMD_ERASE_CHIP   0xB3
#define CMD_ERASE_64K    0xB4
#define CMD_PROG_PAGE    0xB5
#define CMD_READ_PAGE    0xB6
#define CMD_VERIFY_PAGE  0xB7
#define CMD_GET_CDONE    0xB8
#define CMD_RELEASE_FPGA 0xB9

// ============================================================================
// Buffers & State
// ============================================================================
static uint8_t flash_page[256];

#define UART_RX_RING_SIZE 64
#define UART_RX_RING_MASK (UART_RX_RING_SIZE - 1)
static volatile uint8_t uart_rx_ring[UART_RX_RING_SIZE];
static volatile uint8_t uart_rx_head = 0;
static volatile uint8_t uart_rx_tail = 0;

static volatile uint8_t fpga_in_reset = 0;
static uint8_t cdc1_rx_idx = 0;

typedef enum {
    ST_IDLE = 0,
    ST_WAIT_SECTOR,
    ST_WAIT_ADDR,
    ST_WAIT_DATA
} prog_state_t;

static prog_state_t prog_state = ST_IDLE;
static uint8_t prog_cmd = 0;
static uint8_t prog_addr[3];
static uint8_t prog_addr_idx = 0;
static uint16_t prog_data_idx = 0;
static uint8_t led_toggle = 0;

// ============================================================================
// Interrupt Service Routine (Hardware EUSART RX -> Ring Buffer)
// ============================================================================
void __interrupt() isr(void) {
    if (PIE1bits.RCIE && PIR1bits.RCIF) {
        while (PIR1bits.RCIF) {
            if (RCSTAbits.OERR) {
                RCSTAbits.CREN = 0;
                RCSTAbits.CREN = 1;
            }
            uint8_t b = RCREG;
            if (!fpga_in_reset) {
                uint8_t next = (uint8_t)((uart_rx_head + 1u) & UART_RX_RING_MASK);
                if (next != uart_rx_tail) {
                    uart_rx_ring[uart_rx_head] = b;
                    uart_rx_head = next;
                }
            }
        }
    }
}

// ============================================================================
// EUSART Setup & Dynamic Baud Rate (RB5 = RX, RB7 = TX)
// ============================================================================
static void uart_set_baud(uint32_t baud) {
    if (baud < 1200UL)   baud = 1200UL;
    if (baud > 500000UL) baud = 500000UL;

    // Fosc = 48 MHz, BRG16 = 1, BRGH = 1 -> Baud = 12,000,000 / (SPBRG + 1)
    uint32_t spbrg = (12000000UL + (baud >> 1)) / baud;
    if (spbrg > 0UL) {
        spbrg -= 1UL;
    }
    if (spbrg > 65535UL) {
        spbrg = 65535UL;
    }

    PIE1bits.RCIE = 0;
    RCSTAbits.CREN = 0;
    SPBRGL = (uint8_t)(spbrg & 0xFFu);
    SPBRGH = (uint8_t)((spbrg >> 8) & 0xFFu);
    if (PIR1bits.RCIF) {
        volatile uint8_t dummy = RCREG;
        (void)dummy;
    }
    RCSTAbits.CREN = 1;
    PIE1bits.RCIE = 1;
}

static void uart_init(void) {
    TRISBbits.TRISB5 = 1; // RX input (from FPGA P4)
    TRISBbits.TRISB7 = 1; // TX pin controlled by EUSART when SPEN=1 (to FPGA P5)

    TXSTA   = 0x24; // TXEN = 1, BRGH = 1, SYNC = 0
    RCSTA   = 0x90; // SPEN = 1, CREN = 1
    BAUDCON = 0x08; // BRG16 = 1

    uart_set_baud(115200UL);
}

void usb_on_uart_line_coding(uint32_t baud) {
    uart_set_baud(baud);
}

// ============================================================================
// iceFUNprog Byte-Stream Parser (CDC0)
// ============================================================================
static void send_cdc0_reply(const uint8_t *buf, uint16_t len) {
    usb_cdc0_tx_send_blocking(buf, len);
}

static void prog_process_byte(uint8_t b) {
    uint8_t resp[4];

    switch (prog_state) {
        case ST_IDLE:
            prog_cmd = b;
            switch (b) {
                case CMD_DONE:
                    fpga_release();
                    fpga_in_reset = 0;
                    resp[0] = 0x00;
                    send_cdc0_reply(resp, 1);
                    break;

                case CMD_GET_VER:
                    resp[0] = 38;
                    resp[1] = 2;
                    send_cdc0_reply(resp, 2);
                    break;

                case CMD_RESET_FPGA:
                    fpga_in_reset = 1;
                    fpga_hold_reset_and_init_spi(resp);
                    send_cdc0_reply(resp, 3);
                    break;

                case CMD_ERASE_CHIP:
                    flash_erase_chip();
                    resp[0] = 0x00;
                    send_cdc0_reply(resp, 1);
                    break;

                case CMD_ERASE_64K:
                    prog_state = ST_WAIT_SECTOR;
                    break;

                case CMD_PROG_PAGE:
                case CMD_READ_PAGE:
                case CMD_VERIFY_PAGE:
                    prog_addr_idx = 0;
                    prog_state = ST_WAIT_ADDR;
                    break;

                case CMD_GET_CDONE:
                    resp[0] = PORTBbits.RB6 ? 1u : 0u;
                    send_cdc0_reply(resp, 1);
                    break;

                case CMD_RELEASE_FPGA:
                    fpga_release();
                    uart_rx_head = 0;
                    uart_rx_tail = 0;
                    fpga_in_reset = 0;
                    resp[0] = PORTBbits.RB6 ? 1u : 0u;
                    send_cdc0_reply(resp, 1);
                    break;

                default:
                    break;
            }
            break;

        case ST_WAIT_SECTOR:
            led_toggle ^= 1;
            LATBbits.LATB4 = led_toggle;
            flash_erase_64k(b);
            resp[0] = 0x00;
            send_cdc0_reply(resp, 1);
            prog_state = ST_IDLE;
            break;

        case ST_WAIT_ADDR:
            prog_addr[prog_addr_idx++] = b;
            if (prog_addr_idx >= 3) {
                if (prog_cmd == CMD_READ_PAGE) {
                    led_toggle ^= 1;
                    LATBbits.LATB4 = led_toggle;
                    flash_read_page(prog_addr[0], prog_addr[1], prog_addr[2], flash_page);
                    send_cdc0_reply(flash_page, 256);
                    prog_state = ST_IDLE;
                } else {
                    prog_data_idx = 0;
                    prog_state = ST_WAIT_DATA;
                }
            }
            break;

        case ST_WAIT_DATA:
            flash_page[prog_data_idx++] = b;
            if (prog_data_idx >= 256) {
                uint8_t fail_idx = 0, exp_b = 0, got_b = 0;
                uint8_t err;

                led_toggle ^= 1;
                LATBbits.LATB4 = led_toggle;

                if (prog_cmd == CMD_PROG_PAGE) {
                    err = flash_prog_page(prog_addr[0], prog_addr[1], prog_addr[2],
                                          flash_page, &fail_idx, &exp_b, &got_b);
                } else {
                    err = flash_verify_page(prog_addr[0], prog_addr[1], prog_addr[2],
                                            flash_page, &fail_idx, &exp_b, &got_b);
                }

                if (err == 0) {
                    resp[0] = 0; resp[1] = 0; resp[2] = 0; resp[3] = 0;
                } else {
                    resp[0] = 1;
                    resp[1] = (uint8_t)(fail_idx + 4u);
                    resp[2] = exp_b;
                    resp[3] = got_b;
                }
                send_cdc0_reply(resp, 4);
                prog_state = ST_IDLE;
            }
            break;
    }
}

static void service_cdc0_programmer(void) {
    if (!usb_cdc0_rx_ready()) {
        return;
    }
    uint8_t len = usb_cdc0_rx_len();
    volatile uint8_t *buf = usb_cdc0_rx_buf();
    for (uint8_t i = 0; i < len; i++) {
        prog_process_byte(buf[i]);
    }
    usb_cdc0_rx_arm();
}

// ============================================================================
// Transparent USB <-> FPGA UART Bridge (CDC1)
// ============================================================================
static void service_cdc1_uart(void) {
    if (fpga_in_reset) {
        if (usb_cdc1_rx_ready()) {
            cdc1_rx_idx = 0;
            usb_cdc1_rx_arm();
        }
        return;
    }

    // Host -> FPGA TX (USB bulk-OUT NAK backpressure prevents TX drops)
    if (usb_cdc1_rx_ready()) {
        uint8_t len = usb_cdc1_rx_len();
        volatile uint8_t *buf = usb_cdc1_rx_buf();
        while (cdc1_rx_idx < len && PIR1bits.TXIF) {
            TXREG = buf[cdc1_rx_idx++];
        }
        if (cdc1_rx_idx >= len) {
            cdc1_rx_idx = 0;
            usb_cdc1_rx_arm();
        }
    }

    // FPGA RX -> Host (up to 63 bytes per USB IN packet for immediate flush)
    if (usb_cdc1_tx_ready()) {
        uint8_t head = uart_rx_head;
        uint8_t tail = uart_rx_tail;
        if (head != tail) {
            uint8_t pkt[63];
            uint8_t cnt = 0;
            while (tail != head && cnt < 63u) {
                pkt[cnt++] = uart_rx_ring[tail];
                tail = (uint8_t)((tail + 1u) & UART_RX_RING_MASK);
            }
            uart_rx_tail = tail;
            usb_cdc1_tx_send(pkt, cnt);
        }
    }
}

// ============================================================================
// Main Entry Point
// ============================================================================
void main(void) {
    // Configure 16 MHz HFINTOSC * 3x PLL = 48 MHz (RA4 CLKOUT = 12 MHz)
    OSCCON = 0xFC;
    while (!OSCSTATbits.PLLRDY) {
        ;
    }
    ACTCON = 0x90; // Active Clock Tuning from USB SOF

    // All pins digital
    ANSELA = 0x00;
    ANSELB = 0x00;
    ANSELC = 0x00;

    // Leave FPGA CRESET_B (RA5) and SPI lines (RC2..RC5) Hi-Z at boot
    TRISA = 0xFF;
    TRISC = 0xFF;

    // RB4 = Blue LED L33 (output, initially OFF), RB6 = CDONE (input)
    LATBbits.LATB4 = 0;
    TRISB = 0xEF;

    uart_init();
    usb_init();

    INTCONbits.PEIE = 1;
    INTCONbits.GIE  = 1;

    while (1) {
        usb_poll();

        if (!fpga_in_reset) {
            LATBbits.LATB4 = usb_is_configured() ? 1 : 0;
        }

        if (usb_is_configured()) {
            service_cdc0_programmer();
            service_cdc1_uart();
        }
    }
}
