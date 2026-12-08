#ifndef SOC_H
#define SOC_H

#include <stdint.h>

#define ROM_BASE        0x00000000u
#define ROM_SIZE        0x00002000u
#define RAM_BASE        0x00002000u
#define USER_RAM_SIZE   0x00000C00u
#define MON_RAM_BASE    0x00002C00u
#define MON_RAM_SIZE    0x00000400u

#define MMIO_UART_DATA    (*(volatile uint32_t *)0x10000000u)
#define MMIO_UART_STATUS  (*(volatile uint32_t *)0x10000004u)
#define MMIO_LED_MATRIX   (*(volatile uint32_t *)0x10000010u)
#define MMIO_BUTTONS      (*(volatile uint32_t *)0x10000014u)
#define MMIO_SPEAKER      (*(volatile uint32_t *)0x10000018u)
#define MMIO_RGB_LED      (*(volatile uint32_t *)0x1000001Cu)
#define MMIO_TIMER_US     (*(volatile uint32_t *)0x10000020u)
#define MMIO_TIMER_CYCLES (*(volatile uint32_t *)0x10000024u)
#define MMIO_SYS_INFO     (*(volatile uint32_t *)0x10000028u)

#define UART_TX_BUSY    (1u << 0)
#define UART_RX_VALID   (1u << 1)
#define UART_RX_FULL    (1u << 2)
#define UART_RX_OVERRUN (1u << 3)

#define CLK_FREQ_HZ     12000000u

#endif /* SOC_H */
