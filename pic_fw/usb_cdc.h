#ifndef USB_CDC_H
#define USB_CDC_H

#include <stdint.h>

// Initializes the PIC16LF1459 USB peripheral and dual-CDC ACM state.
void usb_init(void);

// Services USB bus events (reset, SOF, stall, error, EP0..EP4 transactions).
void usb_poll(void);

// Returns non-zero once the host has selected USB Configuration 1.
uint8_t usb_is_configured(void);

// --- CDC0: iceFUN Programmer Interface (EP2 OUT/IN) ---
uint8_t usb_cdc0_rx_ready(void);
uint8_t usb_cdc0_rx_len(void);
volatile uint8_t *usb_cdc0_rx_buf(void);
void usb_cdc0_rx_arm(void);

uint8_t usb_cdc0_tx_ready(void);
void usb_cdc0_tx_send(const uint8_t *data, uint8_t len);
void usb_cdc0_tx_send_blocking(const uint8_t *data, uint16_t len);

// --- CDC1: FPGA UART Bridge Interface (EP4 OUT/IN) ---
uint8_t usb_cdc1_rx_ready(void);
uint8_t usb_cdc1_rx_len(void);
volatile uint8_t *usb_cdc1_rx_buf(void);
void usb_cdc1_rx_arm(void);

uint8_t usb_cdc1_tx_ready(void);
void usb_cdc1_tx_send(const uint8_t *data, uint8_t len);

// Implemented by main.c: called when host updates UART baud on CDC1 (IF 2).
extern void usb_on_uart_line_coding(uint32_t baud);

#endif // USB_CDC_H
