#ifndef SPI_FLASH_H
#define SPI_FLASH_H

#include <stdint.h>

// Releases CRESET_B (Hi-Z) and tristates shared SPI lines so the iCE40 FPGA
// boots from the AT25SF081 flash. Polls CDONE (RB6) while servicing USB.
void fpga_release(void);

// Holds FPGA in reset (RA5 = 0), configures RC2..RC5 for SPI Mode 0, wakes
// the AT25SF081 flash from deep power-down, and reads its 3-byte JEDEC ID.
void fpga_hold_reset_and_init_spi(uint8_t id_out[3]);

// Erases the entire 1 MiB AT25SF081 flash while keeping USB alive.
void flash_erase_chip(void);

// Erases one 64 KiB block (sector 0..15 -> 0x000000..0x0F0000).
void flash_erase_64k(uint8_t sector);

// Programs and verifies one 256-byte page. Returns 0 on success, 1 on verify mismatch.
uint8_t flash_prog_page(uint8_t a2, uint8_t a1, uint8_t a0, const uint8_t *buf,
                        uint8_t *fail_idx, uint8_t *exp_byte, uint8_t *got_byte);

// Verifies one 256-byte page against buf. Returns 0 on match, 1 on mismatch.
uint8_t flash_verify_page(uint8_t a2, uint8_t a1, uint8_t a0, const uint8_t *buf,
                          uint8_t *fail_idx, uint8_t *exp_byte, uint8_t *got_byte);

// Reads one 256-byte page into buf.
void flash_read_page(uint8_t a2, uint8_t a1, uint8_t a0, uint8_t *buf);

#endif // SPI_FLASH_H
