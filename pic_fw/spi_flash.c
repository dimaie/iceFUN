#include <xc.h>
#include "spi_flash.h"
#include "usb_cdc.h"

#ifndef _XTAL_FREQ
#define _XTAL_FREQ 48000000UL
#endif

// Hardware pin mapping (per docs/icefun-fpga-board-schematic.pdf):
//   RA5 : CRESET_B (open-drain: drive 0 to reset FPGA, tristate to release)
//   RB6 : CDONE    (input from FPGA M10)
//   RC2 : SPI_MOSI (AT25SF081 pin 5 SI,  shared with FPGA M11 SDO)
//   RC3 : SPI_MISO (AT25SF081 pin 2 SO,  shared with FPGA P11 SDI)
//   RC4 : SPI_SCK  (AT25SF081 pin 6 SCK, shared with FPGA P12 SCK)
//   RC5 : SPI_CS#  (AT25SF081 pin 1 CS#, shared with FPGA P13 SS)

static void delay_ms_usb(uint16_t ms) {
    while (ms--) {
        __delay_ms(1);
        usb_poll();
    }
}

static uint8_t spi_xfer(uint8_t tx) {
    uint8_t rx = 0;
    for (uint8_t bit = 0; bit < 8; bit++) {
        LATCbits.LATC2 = (tx & 0x80) ? 1 : 0; // MOSI (RC2)
        tx <<= 1;
        NOP();
        LATCbits.LATC4 = 1; // SCK rising edge (RC4)
        NOP();
        rx = (uint8_t)((rx << 1) | (PORTCbits.RC3 ? 1 : 0)); // MISO (RC3)
        LATCbits.LATC4 = 0; // SCK falling edge (RC4)
    }
    return rx;
}

static void spi_cs_low(void) {
    LATCbits.LATC5 = 0;
    NOP();
}

static void spi_cs_high(void) {
    NOP();
    LATCbits.LATC5 = 1;
    NOP();
}

static void flash_write_enable(void) {
    spi_cs_low();
    spi_xfer(0x06); // WREN
    spi_cs_high();
}

static void flash_wait_wip(void) {
    uint8_t status;
    uint32_t poll_cnt = 0;
    do {
        spi_cs_low();
        spi_xfer(0x05); // RDSR1
        status = spi_xfer(0xFF);
        spi_cs_high();
        if ((++poll_cnt & 0x1Fu) == 0u) {
            usb_poll();
        }
    } while ((status & 0x01u) && (poll_cnt < 500000UL)); // WIP bit + timeout guard
}

void fpga_release(void) {
    // Tristate RC2..RC5 BEFORE releasing CRESET_B so the iCE40 owns the SPI bus
    TRISC |= 0x3C;
    TRISAbits.TRISA5 = 1; // CRESET_B pulled high via R4 (47k)

    // Poll CDONE (RB6) up to ~200 ms while keeping USB alive
    for (uint16_t i = 0; i < 200; i++) {
        if (PORTBbits.RB6) {
            break;
        }
        delay_ms_usb(1);
    }
}

void fpga_hold_reset_and_init_spi(uint8_t id_out[3]) {
    // Hold FPGA in reset so its SPI pins stay tristated
    LATAbits.LATA5 = 0;
    TRISAbits.TRISA5 = 0;

    // Configure SPI Mode 0 pins (CS# high, SCK low, MOSI low, MISO input)
    LATCbits.LATC5 = 1; // CS# (RC5)
    LATCbits.LATC4 = 0; // SCK (RC4)
    LATCbits.LATC2 = 0; // MOSI (RC2)
    TRISCbits.TRISC2 = 0;
    TRISCbits.TRISC3 = 1; // MISO (RC3)
    TRISCbits.TRISC4 = 0;
    TRISCbits.TRISC5 = 0;

    delay_ms_usb(2);

    // Release AT25SF081 from Deep Power-Down (0xAB)
    spi_cs_low();
    spi_xfer(0xAB);
    spi_cs_high();
    __delay_us(100);

    // Read JEDEC ID (0x9F)
    spi_cs_low();
    spi_xfer(0x9F);
    id_out[0] = spi_xfer(0xFF);
    id_out[1] = spi_xfer(0xFF);
    id_out[2] = spi_xfer(0xFF);
    spi_cs_high();
}

void flash_erase_chip(void) {
    flash_write_enable();
    spi_cs_low();
    spi_xfer(0xC7); // Chip Erase
    spi_cs_high();
    flash_wait_wip();
}

void flash_erase_64k(uint8_t sector) {
    flash_write_enable();
    spi_cs_low();
    spi_xfer(0xD8); // 64 KiB Block Erase
    spi_xfer(sector);
    spi_xfer(0x00);
    spi_xfer(0x00);
    spi_cs_high();
    flash_wait_wip();
}

uint8_t flash_verify_page(uint8_t a2, uint8_t a1, uint8_t a0, const uint8_t *buf,
                          uint8_t *fail_idx, uint8_t *exp_byte, uint8_t *got_byte) {
    uint8_t mismatch = 0;
    spi_cs_low();
    spi_xfer(0x03); // Read Data
    spi_xfer(a2);
    spi_xfer(a1);
    spi_xfer(a0);

    for (uint16_t i = 0; i < 256; i++) {
        uint8_t got = spi_xfer(0xFF);
        if (!mismatch && got != buf[i]) {
            mismatch  = 1;
            *fail_idx = (uint8_t)i;
            *exp_byte = buf[i];
            *got_byte = got;
        }
        if ((i & 0x3Fu) == 0x3Fu) {
            usb_poll();
        }
    }
    spi_cs_high();
    return mismatch;
}

uint8_t flash_prog_page(uint8_t a2, uint8_t a1, uint8_t a0, const uint8_t *buf,
                        uint8_t *fail_idx, uint8_t *exp_byte, uint8_t *got_byte) {
    flash_write_enable();
    spi_cs_low();
    spi_xfer(0x02); // Page Program
    spi_xfer(a2);
    spi_xfer(a1);
    spi_xfer(a0);

    for (uint16_t i = 0; i < 256; i++) {
        spi_xfer(buf[i]);
        if ((i & 0x3Fu) == 0x3Fu) {
            usb_poll();
        }
    }
    spi_cs_high();
    flash_wait_wip();

    return flash_verify_page(a2, a1, a0, buf, fail_idx, exp_byte, got_byte);
}

void flash_read_page(uint8_t a2, uint8_t a1, uint8_t a0, uint8_t *buf) {
    spi_cs_low();
    spi_xfer(0x03); // Read Data
    spi_xfer(a2);
    spi_xfer(a1);
    spi_xfer(a0);

    for (uint16_t i = 0; i < 256; i++) {
        buf[i] = spi_xfer(0xFF);
        if ((i & 0x3Fu) == 0x3Fu) {
            usb_poll();
        }
    }
    spi_cs_high();
}
