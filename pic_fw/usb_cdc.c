#include <xc.h>
#include "usb_cdc.h"

// ============================================================================
// PIC16LF1459 Dual-Port USB RAM Allocation (Ping-Pong Disabled, PPB = 00)
// ============================================================================
// BDT index = (ep << 1) | dir   (dir: 0 = OUT, 1 = IN)
// Linear addresses in dual-port USB RAM: 0x2000..0x21FF (512 bytes)
// Bank 0 (0x020..0x06F) -> Linear 0x2000..0x204F
// Bank 1 (0x0A0..0x0EF) -> Linear 0x2050..0x209F
// Bank 2 (0x120..0x16F) -> Linear 0x20A0..0x20EF
// Bank 3 (0x1A0..0x1EF) -> Linear 0x20F0..0x213F
// Bank 4 (0x220..0x26F) -> Linear 0x2140..0x218F

typedef struct {
    uint8_t stat;
    uint8_t cnt;
    uint8_t adrl;
    uint8_t adrh;
} bdt_entry_t;

// BDT for EP0..EP4 (10 entries * 4 bytes = 40 bytes, 0x020..0x047 -> Linear 0x2000..0x2027)
static volatile bdt_entry_t bdt[10] __at(0x020);

// EP0 / EP1 / EP3 small buffers in remaining Bank 0 GPRs
static volatile uint8_t ep0_out_buf[8] __at(0x048); // Linear 0x2028
static volatile uint8_t ep0_in_buf[8]  __at(0x050); // Linear 0x2030
static volatile uint8_t ep1_in_buf[8]  __at(0x058); // Linear 0x2038 (unused)
static volatile uint8_t ep3_in_buf[8]  __at(0x060); // Linear 0x2040 (unused)

// EP2 / EP4 64-byte bulk buffers, one per bank (never cross a bank boundary)
static volatile uint8_t ep2_out_buf[64] __at(0x0A0); // Linear 0x2050
static volatile uint8_t ep2_in_buf[64]  __at(0x120); // Linear 0x20A0
static volatile uint8_t ep4_out_buf[64] __at(0x1A0); // Linear 0x20F0
static volatile uint8_t ep4_in_buf[64]  __at(0x220); // Linear 0x2140

#define EP0_OUT_ADRL 0x28
#define EP0_OUT_ADRH 0x20
#define EP0_IN_ADRL  0x30
#define EP0_IN_ADRH  0x20
#define EP2_OUT_ADRL 0x50
#define EP2_OUT_ADRH 0x20
#define EP2_IN_ADRL  0xA0
#define EP2_IN_ADRH  0x20
#define EP4_OUT_ADRL 0xF0
#define EP4_OUT_ADRH 0x20
#define EP4_IN_ADRL  0x40
#define EP4_IN_ADRH  0x21

// BDnSTAT bits
#define UOWN    0x80
#define DTS     0x40
#define DTSEN   0x08
#define BSTALL  0x04

#define PID_SETUP 0x0D

// BDT indices
#define BDT_EP0_OUT 0
#define BDT_EP0_IN  1
#define BDT_EP1_IN  3
#define BDT_EP2_OUT 4
#define BDT_EP2_IN  5
#define BDT_EP3_IN  7
#define BDT_EP4_OUT 8
#define BDT_EP4_IN  9

// ============================================================================
// USB Descriptors (Composite Dual-CDC ACM with IAD)
// ============================================================================
static const uint8_t dev_desc[18] = {
    18,         // bLength
    0x01,       // bDescriptorType (Device)
    0x00, 0x02, // bcdUSB 2.00
    0xEF,       // bDeviceClass (Miscellaneous)
    0x02,       // bDeviceSubClass (Common Class)
    0x01,       // bDeviceProtocol (Interface Association Descriptor)
    8,          // bMaxPacketSize0 (8 bytes)
    0xD8, 0x04, // idVendor  0x04D8 (Microchip)
    0x55, 0xF0, // idProduct 0xF055 (iceFUN Dual-CDC OpenFW)
    0x00, 0x01, // bcdDevice 1.00
    1,          // iManufacturer
    2,          // iProduct
    3,          // iSerialNumber
    1           // bNumConfigurations
};

#define CFG_TOTAL_LEN 141
static const uint8_t cfg_desc[CFG_TOTAL_LEN] = {
    // Configuration Descriptor (9 bytes)
    9, 0x02,
    (uint8_t)(CFG_TOTAL_LEN & 0xFF), (uint8_t)(CFG_TOTAL_LEN >> 8),
    4,          // bNumInterfaces (IF 0,1 = CDC0; IF 2,3 = CDC1)
    1,          // bConfigurationValue
    0,          // iConfiguration
    0x80,       // bmAttributes (Bus Powered)
    150,        // bMaxPower (300 mA)

    // ---- CDC0: iceFUN Programmer (IF 0 + IF 1, 66 bytes) ----
    // IAD (8 bytes)
    8, 0x0B, 0, 2, 0x02, 0x02, 0x01, 4,
    // Interface 0: CDC Control (9 bytes)
    9, 0x04, 0, 0, 1, 0x02, 0x02, 0x01, 4,
    // CDC Header Functional (5 bytes)
    5, 0x24, 0x00, 0x10, 0x01,
    // CDC Call Management (5 bytes)
    5, 0x24, 0x01, 0x00, 1,
    // CDC ACM (4 bytes)
    4, 0x24, 0x02, 0x02,
    // CDC Union (5 bytes)
    5, 0x24, 0x06, 0, 1,
    // EP1 IN Interrupt (7 bytes)
    7, 0x05, 0x81, 0x03, 8, 0, 16,
    // Interface 1: CDC Data (9 bytes)
    9, 0x04, 1, 0, 2, 0x0A, 0x00, 0x00, 0,
    // EP2 OUT Bulk (7 bytes)
    7, 0x05, 0x02, 0x02, 64, 0, 0,
    // EP2 IN Bulk (7 bytes)
    7, 0x05, 0x82, 0x02, 64, 0, 0,

    // ---- CDC1: iceFUN FPGA UART (IF 2 + IF 3, 66 bytes) ----
    // IAD (8 bytes)
    8, 0x0B, 2, 2, 0x02, 0x02, 0x01, 5,
    // Interface 2: CDC Control (9 bytes)
    9, 0x04, 2, 0, 1, 0x02, 0x02, 0x01, 5,
    // CDC Header Functional (5 bytes)
    5, 0x24, 0x00, 0x10, 0x01,
    // CDC Call Management (5 bytes)
    5, 0x24, 0x01, 0x00, 3,
    // CDC ACM (4 bytes)
    4, 0x24, 0x02, 0x02,
    // CDC Union (5 bytes)
    5, 0x24, 0x06, 2, 3,
    // EP3 IN Interrupt (7 bytes)
    7, 0x05, 0x83, 0x03, 8, 0, 16,
    // Interface 3: CDC Data (9 bytes)
    9, 0x04, 3, 0, 2, 0x0A, 0x00, 0x00, 0,
    // EP4 OUT Bulk (7 bytes)
    7, 0x05, 0x04, 0x02, 64, 0, 0,
    // EP4 IN Bulk (7 bytes)
    7, 0x05, 0x84, 0x02, 64, 0, 0
};

static const uint8_t str_lang[4] = {
    4, 0x03, 0x09, 0x04 // English (US)
};

static const uint8_t str_mfg[28] = {
    28, 0x03,
    'i',0, 'c',0, 'e',0, 'F',0, 'U',0, 'N',0, ' ',0, 'O',0, 'p',0, 'e',0, 'n',0, 'F',0, 'W',0
};

static const uint8_t str_prod[38] = {
    38, 0x03,
    'i',0, 'c',0, 'e',0, 'F',0, 'U',0, 'N',0, ' ',0, 'P',0, 'r',0, 'o',0, 'g',0, ' ',0, '+',0, ' ',0, 'U',0, 'A',0, 'R',0, 'T',0
};

static const uint8_t str_ser[18] = {
    18, 0x03,
    'I',0, 'F',0, 'U',0, 'N',0, '0',0, '0',0, '0',0, '1',0
};

static const uint8_t str_if0[36] = {
    36, 0x03,
    'i',0, 'c',0, 'e',0, 'F',0, 'U',0, 'N',0, ' ',0, 'P',0, 'r',0, 'o',0, 'g',0, 'r',0, 'a',0, 'm',0, 'm',0, 'e',0, 'r',0
};

static const uint8_t str_if2[34] = {
    34, 0x03,
    'i',0, 'c',0, 'e',0, 'F',0, 'U',0, 'N',0, ' ',0, 'F',0, 'P',0, 'G',0, 'A',0, ' ',0, 'U',0, 'A',0, 'R',0, 'T',0
};

// ============================================================================
// USB Device & EP0 State
// ============================================================================
typedef enum {
    EP0_IDLE = 0,
    EP0_IN_DATA,
    EP0_OUT_DATA
} ep0_state_t;

static uint8_t usb_config = 0;
static uint8_t pending_addr = 0;
static uint8_t addr_pending = 0;

static ep0_state_t ep0_state = EP0_IDLE;
static const uint8_t *ep0_tx_ptr = 0;
static uint16_t ep0_tx_rem = 0;
static uint8_t ep0_tx_zlp = 0;
static uint8_t ep0_in_dts = 1;
static uint8_t ep0_lc_if = 0;
static uint8_t ep0_small_reply[2];

// Line coding for CDC0 (default 19200 8N2) and CDC1 (default 115200 8N1)
static uint8_t line_coding[2][7] = {
    { 0x00, 0x4B, 0x00, 0x00, 0x02, 0x00, 0x08 }, // 19200, 2 stop, no parity, 8 bits
    { 0x00, 0xC2, 0x01, 0x00, 0x00, 0x00, 0x08 }  // 115200, 1 stop, no parity, 8 bits
};

// Bulk endpoint data toggles and ready flags
static uint8_t ep2_out_dts = 0;
static uint8_t ep2_in_dts  = 0;
static uint8_t ep4_out_dts = 0;
static uint8_t ep4_in_dts  = 0;

static uint8_t cdc0_rx_have = 0;
static uint8_t cdc0_rx_count = 0;
static uint8_t cdc1_rx_have = 0;
static uint8_t cdc1_rx_count = 0;

// ============================================================================
// Internal Helpers
// ============================================================================
static void ep0_arm_out(uint8_t dts_bit) {
    bdt[BDT_EP0_OUT].cnt  = 8;
    bdt[BDT_EP0_OUT].adrl = EP0_OUT_ADRL;
    bdt[BDT_EP0_OUT].adrh = EP0_OUT_ADRH;
    bdt[BDT_EP0_OUT].stat = dts_bit ? (UOWN | DTS | DTSEN) : (UOWN | DTSEN);
}

static void ep0_stall(void) {
    bdt[BDT_EP0_IN].stat  = UOWN | BSTALL;
    bdt[BDT_EP0_OUT].cnt  = 8;
    bdt[BDT_EP0_OUT].adrl = EP0_OUT_ADRL;
    bdt[BDT_EP0_OUT].adrh = EP0_OUT_ADRH;
    bdt[BDT_EP0_OUT].stat = UOWN | BSTALL;
    ep0_state = EP0_IDLE;
    ep0_tx_rem = 0;
    ep0_tx_zlp = 0;
}

static void ep0_send_in_packet(uint8_t len, uint8_t dts_bit) {
    bdt[BDT_EP0_IN].cnt  = len;
    bdt[BDT_EP0_IN].adrl = EP0_IN_ADRL;
    bdt[BDT_EP0_IN].adrh = EP0_IN_ADRH;
    bdt[BDT_EP0_IN].stat = dts_bit ? (UOWN | DTS | DTSEN) : (UOWN | DTSEN);
}

static void ep0_send_status_zlp(void) {
    ep0_state  = EP0_IDLE;
    ep0_tx_rem = 0;
    ep0_tx_zlp = 0;
    ep0_send_in_packet(0, 1);
}

static void ep0_start_in_transfer(const uint8_t *src, uint16_t avail_len, uint16_t wLength) {
    uint16_t actual = (avail_len < wLength) ? avail_len : wLength;
    ep0_tx_ptr = src;
    ep0_tx_rem = actual;
    ep0_tx_zlp = (actual < wLength) && ((actual & 7u) == 0u);
    ep0_in_dts = 1;
    ep0_state  = EP0_IN_DATA;

    // Arm EP0 OUT with DATA1 for the host's Status OUT ZLP (SETUP always overrides)
    ep0_arm_out(1);

    uint8_t chunk = (ep0_tx_rem > 8u) ? 8u : (uint8_t)ep0_tx_rem;
    for (uint8_t i = 0; i < chunk; i++) {
        ep0_in_buf[i] = ep0_tx_ptr[i];
    }
    ep0_tx_ptr += chunk;
    ep0_tx_rem -= chunk;
    ep0_send_in_packet(chunk, ep0_in_dts);
    ep0_in_dts ^= 1;
}

static void usb_arm_bulk_out(uint8_t idx, uint8_t adrl, uint8_t adrh, uint8_t *dts_flag) {
    bdt[idx].cnt  = 64;
    bdt[idx].adrl = adrl;
    bdt[idx].adrh = adrh;
    bdt[idx].stat = (*dts_flag) ? (UOWN | DTS | DTSEN) : (UOWN | DTSEN);
    *dts_flag ^= 1;
}

static void usb_enable_endpoints(void) {
    UEP1 = 0x1A; // EP1 IN Interrupt
    UEP2 = 0x1E; // EP2 OUT + IN Bulk
    UEP3 = 0x1A; // EP3 IN Interrupt
    UEP4 = 0x1E; // EP4 OUT + IN Bulk

    bdt[BDT_EP1_IN].stat  = 0;
    bdt[BDT_EP2_IN].stat  = 0;
    bdt[BDT_EP3_IN].stat  = 0;
    bdt[BDT_EP4_IN].stat  = 0;

    ep2_out_dts = 0;
    ep2_in_dts  = 0;
    ep4_out_dts = 0;
    ep4_in_dts  = 0;
    cdc0_rx_have = 0;
    cdc1_rx_have = 0;

    usb_arm_bulk_out(BDT_EP2_OUT, EP2_OUT_ADRL, EP2_OUT_ADRH, &ep2_out_dts);
    usb_arm_bulk_out(BDT_EP4_OUT, EP4_OUT_ADRL, EP4_OUT_ADRH, &ep4_out_dts);
}

static void usb_reset_bus(void) {
    UADDR = 0;
    pending_addr = 0;
    addr_pending = 0;
    usb_config = 0;
    ep0_state = EP0_IDLE;
    ep0_tx_rem = 0;
    ep0_tx_zlp = 0;

    UEP1 = 0;
    UEP2 = 0;
    UEP3 = 0;
    UEP4 = 0;
    UEP0 = 0x16;

    for (uint8_t i = 0; i < 10; i++) {
        bdt[i].stat = 0;
        bdt[i].cnt  = 0;
    }

    cdc0_rx_have = 0;
    cdc1_rx_have = 0;

    while (UIRbits.TRNIF) {
        UIRbits.TRNIF = 0;
    }

    UCONbits.PKTDIS = 0;
    ep0_arm_out(0);
}

static void handle_ep0_setup(void) {
    uint8_t bmRequestType = ep0_out_buf[0];
    uint8_t bRequest      = ep0_out_buf[1];
    uint16_t wValue       = (uint16_t)ep0_out_buf[2] | ((uint16_t)ep0_out_buf[3] << 8);
    uint16_t wIndex       = (uint16_t)ep0_out_buf[4] | ((uint16_t)ep0_out_buf[5] << 8);
    uint16_t wLength      = (uint16_t)ep0_out_buf[6] | ((uint16_t)ep0_out_buf[7] << 8);

    // Abort any prior incomplete control transfer
    bdt[BDT_EP0_IN].stat = 0;
    ep0_tx_rem = 0;
    ep0_tx_zlp = 0;
    ep0_state  = EP0_IDLE;

    uint8_t req_type = bmRequestType & 0x60;

    if (req_type == 0x00) {
        // ---- Standard USB Device Requests ----
        switch (bRequest) {
            case 0x00: // GET_STATUS
                ep0_small_reply[0] = 0;
                ep0_small_reply[1] = 0;
                if ((bmRequestType & 0x1F) == 0x02) {
                    uint8_t ep = (uint8_t)(wIndex & 0x0F);
                    uint8_t dir = (wIndex & 0x80) ? 1u : 0u;
                    if (ep <= 4) {
                        uint8_t idx = (uint8_t)((ep << 1) | dir);
                        if (bdt[idx].stat & BSTALL) {
                            ep0_small_reply[0] = 1;
                        }
                    }
                }
                ep0_start_in_transfer(ep0_small_reply, 2, wLength);
                break;

            case 0x01: // CLEAR_FEATURE
            case 0x03: // SET_FEATURE
                if ((bmRequestType & 0x1F) == 0x02 && wValue == 0x0000) {
                    uint8_t ep = (uint8_t)(wIndex & 0x0F);
                    uint8_t dir = (wIndex & 0x80) ? 1u : 0u;
                    if (ep >= 1 && ep <= 4) {
                        uint8_t idx = (uint8_t)((ep << 1) | dir);
                        if (bRequest == 0x01) {
                            // Clear endpoint HALT and reset data toggle to DATA0
                            if (ep == 2 && dir == 0) {
                                ep2_out_dts = 0;
                                if (!cdc0_rx_have) {
                                    usb_arm_bulk_out(BDT_EP2_OUT, EP2_OUT_ADRL, EP2_OUT_ADRH, &ep2_out_dts);
                                }
                            } else if (ep == 2 && dir == 1) {
                                ep2_in_dts = 0;
                                bdt[idx].stat = 0;
                            } else if (ep == 4 && dir == 0) {
                                ep4_out_dts = 0;
                                if (!cdc1_rx_have) {
                                    usb_arm_bulk_out(BDT_EP4_OUT, EP4_OUT_ADRL, EP4_OUT_ADRH, &ep4_out_dts);
                                }
                            } else if (ep == 4 && dir == 1) {
                                ep4_in_dts = 0;
                                bdt[idx].stat = 0;
                            } else {
                                bdt[idx].stat = 0;
                            }
                        } else {
                            bdt[idx].stat = UOWN | BSTALL;
                        }
                        ep0_arm_out(0);
                        ep0_send_status_zlp();
                        break;
                    }
                }
                ep0_stall();
                break;

            case 0x05: // SET_ADDRESS
                pending_addr = (uint8_t)(wValue & 0x7F);
                addr_pending = 1;
                ep0_arm_out(0);
                ep0_send_status_zlp();
                break;

            case 0x06: { // GET_DESCRIPTOR
                uint8_t desc_type = (uint8_t)(wValue >> 8);
                uint8_t desc_idx  = (uint8_t)(wValue & 0xFF);
                const uint8_t *ptr = 0;
                uint16_t len = 0;

                if (desc_type == 0x01 && desc_idx == 0) {
                    ptr = dev_desc;
                    len = sizeof(dev_desc);
                } else if (desc_type == 0x02 && desc_idx == 0) {
                    ptr = cfg_desc;
                    len = sizeof(cfg_desc);
                } else if (desc_type == 0x03) {
                    switch (desc_idx) {
                        case 0: ptr = str_lang; len = sizeof(str_lang); break;
                        case 1: ptr = str_mfg;  len = sizeof(str_mfg);  break;
                        case 2: ptr = str_prod; len = sizeof(str_prod); break;
                        case 3: ptr = str_ser;  len = sizeof(str_ser);  break;
                        case 4: ptr = str_if0;  len = sizeof(str_if0);  break;
                        case 5: ptr = str_if2;  len = sizeof(str_if2);  break;
                        default: break;
                    }
                }

                if (ptr != 0) {
                    ep0_start_in_transfer(ptr, len, wLength);
                } else {
                    ep0_stall();
                }
                break;
            }

            case 0x08: // GET_CONFIGURATION
                ep0_small_reply[0] = usb_config;
                ep0_start_in_transfer(ep0_small_reply, 1, wLength);
                break;

            case 0x09: // SET_CONFIGURATION
                usb_config = (uint8_t)(wValue & 0xFF);
                if (usb_config == 1) {
                    usb_enable_endpoints();
                } else {
                    UEP1 = 0; UEP2 = 0; UEP3 = 0; UEP4 = 0;
                }
                ep0_arm_out(0);
                ep0_send_status_zlp();
                break;

            case 0x0A: // GET_INTERFACE
                ep0_small_reply[0] = 0;
                ep0_start_in_transfer(ep0_small_reply, 1, wLength);
                break;

            case 0x0B: // SET_INTERFACE
                ep0_arm_out(0);
                ep0_send_status_zlp();
                break;

            default:
                ep0_stall();
                break;
        }
    } else if (req_type == 0x20) {
        // ---- CDC ACM Class Requests ----
        uint8_t lc_idx = (wIndex == 2) ? 1u : 0u;
        switch (bRequest) {
            case 0x20: // SET_LINE_CODING (7-byte DATA OUT stage)
                if (wLength == 7) {
                    ep0_lc_if = (uint8_t)(wIndex & 0xFF);
                    ep0_state = EP0_OUT_DATA;
                    ep0_arm_out(1); // DATA1 expected for Control OUT data stage
                } else {
                    ep0_stall();
                }
                break;

            case 0x21: // GET_LINE_CODING
                ep0_start_in_transfer(line_coding[lc_idx], 7, wLength);
                break;

            case 0x22: // SET_CONTROL_LINE_STATE
            case 0x23: // SEND_BREAK
                ep0_arm_out(0);
                ep0_send_status_zlp();
                break;

            default:
                ep0_stall();
                break;
        }
    } else {
        ep0_stall();
    }

    // Re-enable SIE packet processing after SETUP token
    UCONbits.PKTDIS = 0;
}

static void handle_ep0_out_data(void) {
    if (ep0_state == EP0_OUT_DATA) {
        uint8_t cnt = bdt[BDT_EP0_OUT].cnt;
        uint8_t idx = (ep0_lc_if == 2) ? 1u : 0u;
        if (cnt > 7) cnt = 7;
        for (uint8_t i = 0; i < cnt; i++) {
            line_coding[idx][i] = ep0_out_buf[i];
        }
        if (ep0_lc_if == 2 && cnt == 7) {
            uint32_t baud = (uint32_t)line_coding[1][0]
                          | ((uint32_t)line_coding[1][1] << 8)
                          | ((uint32_t)line_coding[1][2] << 16)
                          | ((uint32_t)line_coding[1][3] << 24);
            usb_on_uart_line_coding(baud);
        }
        ep0_arm_out(0);
        ep0_send_status_zlp();
    } else {
        // Status OUT ZLP from host after Control IN transfer
        ep0_state = EP0_IDLE;
        ep0_tx_rem = 0;
        ep0_tx_zlp = 0;
        ep0_arm_out(0);
    }
}

static void handle_ep0_in(void) {
    if (addr_pending) {
        UADDR = pending_addr;
        addr_pending = 0;
    }

    if (ep0_state == EP0_IN_DATA) {
        if (ep0_tx_rem > 0) {
            uint8_t chunk = (ep0_tx_rem > 8u) ? 8u : (uint8_t)ep0_tx_rem;
            for (uint8_t i = 0; i < chunk; i++) {
                ep0_in_buf[i] = ep0_tx_ptr[i];
            }
            ep0_tx_ptr += chunk;
            ep0_tx_rem -= chunk;
            ep0_send_in_packet(chunk, ep0_in_dts);
            ep0_in_dts ^= 1;
        } else if (ep0_tx_zlp) {
            ep0_tx_zlp = 0;
            ep0_send_in_packet(0, ep0_in_dts);
            ep0_in_dts ^= 1;
        } else {
            ep0_state = EP0_IDLE;
        }
    }
}

// ============================================================================
// Public USB API
// ============================================================================
void usb_init(void) {
    UCON = 0;
    UIE  = 0;
    UEIE = 0;
    UIR  = 0;
    UEIR = 0;

    UCFG = 0x14; // UPUEN = 1 (internal pull-up), FSEN = 1 (full speed), PPB = 00
    usb_reset_bus();

    (void)ep1_in_buf;
    (void)ep3_in_buf;
    UCONbits.USBEN = 1;
}

void usb_poll(void) {
    if (UIRbits.URSTIF) {
        usb_reset_bus();
        UIRbits.URSTIF = 0;
    }

    if (UIRbits.ACTVIF && UCONbits.SUSPND) {
        UCONbits.SUSPND = 0;
        while (UIRbits.ACTVIF) {
            UIRbits.ACTVIF = 0;
        }
    }

    if (UIRbits.IDLEIF) {
        UCONbits.SUSPND = 1;
        UIRbits.IDLEIF = 0;
    }

    if (UIRbits.STALLIF) {
        if (UEP0bits.EPSTALL) {
            UEP0bits.EPSTALL = 0;
            ep0_arm_out(0);
        }
        UIRbits.STALLIF = 0;
    }

    if (UIRbits.UERRIF) {
        UEIR = 0;
        UIRbits.UERRIF = 0;
    }

    if (UIRbits.SOFIF) {
        UIRbits.SOFIF = 0;
    }

    // Process up to 4 completed token transactions per poll
    for (uint8_t n = 0; n < 4 && UIRbits.TRNIF; n++) {
        uint8_t ustat = USTAT;
        UIRbits.TRNIF = 0; // Advance USTAT FIFO after capturing

        uint8_t ep  = (ustat >> 3) & 0x0F;
        uint8_t dir = (ustat >> 2) & 0x01; // 0 = OUT/SETUP, 1 = IN

        if (ep == 0) {
            if (dir == 0) {
                uint8_t pid = (bdt[BDT_EP0_OUT].stat >> 2) & 0x0F;
                if (pid == PID_SETUP) {
                    handle_ep0_setup();
                } else {
                    handle_ep0_out_data();
                }
            } else {
                handle_ep0_in();
            }
        } else if (ep == 2 && dir == 0) {
            cdc0_rx_count = bdt[BDT_EP2_OUT].cnt;
            cdc0_rx_have  = 1;
        } else if (ep == 4 && dir == 0) {
            cdc1_rx_count = bdt[BDT_EP4_OUT].cnt;
            cdc1_rx_have  = 1;
        }
    }
}

uint8_t usb_is_configured(void) {
    return (usb_config == 1) && !UCONbits.SUSPND;
}

// --- CDC0 (Programmer) ---
uint8_t usb_cdc0_rx_ready(void) {
    return cdc0_rx_have;
}

uint8_t usb_cdc0_rx_len(void) {
    return cdc0_rx_count;
}

volatile uint8_t *usb_cdc0_rx_buf(void) {
    return ep2_out_buf;
}

void usb_cdc0_rx_arm(void) {
    cdc0_rx_have = 0;
    cdc0_rx_count = 0;
    usb_arm_bulk_out(BDT_EP2_OUT, EP2_OUT_ADRL, EP2_OUT_ADRH, &ep2_out_dts);
}

uint8_t usb_cdc0_tx_ready(void) {
    return usb_is_configured() && ((bdt[BDT_EP2_IN].stat & UOWN) == 0);
}

void usb_cdc0_tx_send(const uint8_t *data, uint8_t len) {
    if (len > 64) len = 64;
    for (uint8_t i = 0; i < len; i++) {
        ep2_in_buf[i] = data[i];
    }
    bdt[BDT_EP2_IN].cnt  = len;
    bdt[BDT_EP2_IN].adrl = EP2_IN_ADRL;
    bdt[BDT_EP2_IN].adrh = EP2_IN_ADRH;
    bdt[BDT_EP2_IN].stat = ep2_in_dts ? (UOWN | DTS | DTSEN) : (UOWN | DTSEN);
    ep2_in_dts ^= 1;
}

void usb_cdc0_tx_send_blocking(const uint8_t *data, uint16_t len) {
    uint16_t off = 0;
    while (off < len) {
        while (!usb_cdc0_tx_ready()) {
            usb_poll();
            if (!usb_is_configured()) return;
        }
        uint16_t rem = len - off;
        uint8_t chunk = (rem > 64u) ? 64u : (uint8_t)rem;
        usb_cdc0_tx_send(data + off, chunk);
        off += chunk;
    }
    if (len > 0 && (len & 63u) == 0u) {
        while (!usb_cdc0_tx_ready()) {
            usb_poll();
            if (!usb_is_configured()) return;
        }
        usb_cdc0_tx_send(0, 0);
    }
}

// --- CDC1 (FPGA UART Bridge) ---
uint8_t usb_cdc1_rx_ready(void) {
    return cdc1_rx_have;
}

uint8_t usb_cdc1_rx_len(void) {
    return cdc1_rx_count;
}

volatile uint8_t *usb_cdc1_rx_buf(void) {
    return ep4_out_buf;
}

void usb_cdc1_rx_arm(void) {
    cdc1_rx_have = 0;
    cdc1_rx_count = 0;
    usb_arm_bulk_out(BDT_EP4_OUT, EP4_OUT_ADRL, EP4_OUT_ADRH, &ep4_out_dts);
}

uint8_t usb_cdc1_tx_ready(void) {
    return usb_is_configured() && ((bdt[BDT_EP4_IN].stat & UOWN) == 0);
}

void usb_cdc1_tx_send(const uint8_t *data, uint8_t len) {
    if (len > 63) len = 63; // <=63B avoids needing ZLP for usbser.sys flush
    for (uint8_t i = 0; i < len; i++) {
        ep4_in_buf[i] = data[i];
    }
    bdt[BDT_EP4_IN].cnt  = len;
    bdt[BDT_EP4_IN].adrl = EP4_IN_ADRL;
    bdt[BDT_EP4_IN].adrh = EP4_IN_ADRH;
    bdt[BDT_EP4_IN].stat = ep4_in_dts ? (UOWN | DTS | DTSEN) : (UOWN | DTSEN);
    ep4_in_dts ^= 1;
}
