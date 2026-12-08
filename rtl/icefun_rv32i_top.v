`timescale 1ns/1ps

// =============================================================================
// Module: icefun_rv32i_top
// =============================================================================
// Top-level System-on-Chip (SoC) integrating the `rv32i_cpu` soft-core with
// on-chip Block RAM and memory-mapped peripherals for the Devantech iceFUN
// board (Lattice iCE40-HX8K in CB132 package, 12 MHz oscillator).
//
// SoC Block Diagram:
//
//                          +-----------------------------+
//                          |   POR + key1/key4 Reset     |---> rst_n
//                          +-----------------------------+
//                                        |
//                    +-------------------+-------------------+
//                    |             rv32i_cpu                 |
//                    |   mem_valid, mem_addr, mem_wdata,     |
//                    |   mem_wstrb  <-->  mem_ready, rdata   |
//                    +-------------------+-------------------+
//                                        | (1-cycle bus_req)
//         +------------------------------+------------------------------+
//         |                              |                              |
//         v                              v                              v
//  +--------------+               +--------------+               +--------------+
//  |   bram_rom   |               |   bram_ram   |               |  MMIO Space  |
//  | 8 KiB (EBR)  |               | 4 KiB (EBR)  |               | 0x1000_00xx  |
//  | 0x0000..1FFF |               | 0x2000..2FFF |               +------+-------+
//  +--------------+               +--------------+                      |
//                                     +----------+----------+-----------+----------+
//                                     v          v          v           v          v
//                                  UART TX/RX  LED 4x8   Buttons   Piezo/RGB   Timers/ID
//
// Complete SoC Memory Map:
//   0x0000_0000 - 0x0000_1FFF : Monitor ROM  (8 KiB, synchronous EBR, read-only)
//   0x0000_2000 - 0x0000_2FFF : System RAM   (4 KiB, synchronous EBR, byte-writable)
//                                 [0x2000..0x2BFF: User RAM; 0x2C00..0x2FFF: Monitor]
//   0x1000_0000 - 0x1FFF_FFFF : Memory-Mapped I/O (decoded by mem_addr[7:0]):
//     0x1000_0000 : UART_DATA     (W: TX byte[7:0]; R: [7:0] RX byte, [8] rx_valid)
//     0x1000_0004 : UART_STATUS   (R: [0] tx_busy, [1] rx_valid, [2] rx_full,
//                                     [3] rx_overrun; reading clears rx_overrun)
//     0x1000_0010 : LED_MATRIX    (R/W: 32-bit active-high LED bitmap)
//     0x1000_0014 : BUTTONS       (R: [3:0] = {key4,key3,key2,key1}, active-high)
//     0x1000_0018 : SPEAKER       (R/W: [15:0] half-period divider; 0 = muted)
//     0x1000_001C : RGB_LED       (R/W: [2:0] = {blue, green, red}, active-high)
//     0x1000_0020 : TIMER_US      (R: 32-bit free-running 1 us counter)
//     0x1000_0024 : TIMER_CYCLES  (R: 32-bit free-running 12 MHz cycle counter)
//     0x1000_0028 : SYS_INFO      (R: constant 32'h5256_3332 = ASCII "RV32")
//   Any unmapped address returns 32'hDEAD_BEEF on reads (0x0000_0000 for unused MMIO offsets).
// =============================================================================

module icefun_rv32i_top #(
    parameter ROM_FILE = "build/monitor.hex", // Initial ROM image path
    parameter integer POR_BITS = 16           // 2^16 = 65536 cycles (~5.46 ms POR on HW; 4 in sim)
) (
    input  wire clk12MHz, // On-board 12 MHz clock oscillator

    // External UART (FTDI USB-Serial, 3.3V CMOS)
    output wire uart_tx,
    input  wire uart_rx,

    // 4x8 LED matrix (active-low rows & column enables)
    output wire led1,
    output wire led2,
    output wire led3,
    output wire led4,
    output wire led5,
    output wire led6,
    output wire led7,
    output wire led8,
    output wire lcol1,
    output wire lcol2,
    output wire lcol3,
    output wire lcol4,

    // 4 push buttons (active-low on PCB with pull-ups)
    input  wire key1,
    input  wire key2,
    input  wire key3,
    input  wire key4,

    // Piezo speaker (differential push-pull outputs)
    output wire spkp,
    output wire spkm,

    // RGB LED drivers (active-high)
    output wire red,
    output wire green,
    output wire blue
);
    // -------------------------------------------------------------------------
    // Power-on reset + manual reset chord (key1 + key4 pressed simultaneously)
    // -------------------------------------------------------------------------
    // Lattice iCE40 FPGAs initialize all flip-flops to 0 at configuration, so an
    // internal saturating counter (`por_cnt`) holds the system in reset until
    // every bit reaches 1 (`&por_cnt`, reduction-AND). For hardware, POR_BITS=16
    // gives ~5.46 ms at 12 MHz; testbenches set POR_BITS=4 (16 cycles).
    reg [POR_BITS-1:0] por_cnt = {POR_BITS{1'b0}};
    wire por_done = &por_cnt;

    always @(posedge clk12MHz) begin
        if (!por_done)
            por_cnt <= por_cnt + 1'b1;
    end

    // Button synchronizers (active-high after inversion)
    // 2-stage CDC synchronizer avoids metastability on asynchronous button pins.
    reg [3:0] btn_sync1 = 4'd0;
    reg [3:0] btn_sync2 = 4'd0;
    always @(posedge clk12MHz) begin
        btn_sync1 <= ~{key4, key3, key2, key1};
        btn_sync2 <= btn_sync1;
    end

    // Pressing key1 (bit 0) and key4 (bit 3) together asserts synchronous reset
    wire reset_chord = btn_sync2[0] & btn_sync2[3];
    wire rst_n = por_done & ~reset_chord;

    // -------------------------------------------------------------------------
    // RV32I CPU Core
    // -------------------------------------------------------------------------
    wire        mem_valid;
    reg         mem_ready;
    wire [31:0] mem_addr;
    wire [31:0] mem_wdata;
    wire [3:0]  mem_wstrb;
    reg  [31:0] mem_rdata;

    rv32i_cpu u_cpu (
        .clk       (clk12MHz),
        .rst_n     (rst_n),
        .mem_valid (mem_valid),
        .mem_ready (mem_ready),
        .mem_addr  (mem_addr),
        .mem_wdata (mem_wdata),
        .mem_wstrb (mem_wstrb),
        .mem_rdata (mem_rdata)
    );

    // -------------------------------------------------------------------------
    // Address Decoding & Single-Cycle Request Strobe
    // -------------------------------------------------------------------------
    // Region selection via upper address bits:
    wire sel_rom  = (mem_addr[31:13] == 19'h00000); // 0x0000_0000 - 0x0000_1FFF (8 KiB)
    wire sel_ram  = (mem_addr[31:12] == 20'h00002); // 0x0000_2000 - 0x0000_2FFF (4 KiB)
    wire sel_mmio = (mem_addr[31:28] == 4'h1);      // 0x1000_0000 - 0x1FFF_FFFF

    // Why `bus_req = mem_valid && !mem_ready`?
    //   The CPU keeps `mem_valid` HIGH until it observes `mem_ready` on the
    //   following posedge, which spans 2 clock edges per transfer. Gating with
    //   `!mem_ready` ensures `bus_req` is HIGH for EXACTLY ONE clock cycle per
    //   bus transaction, so side-effecting operations (BRAM write, UART TX start,
    //   UART RX FIFO pop, overrun clear) trigger once and never double-fire.
    wire bus_req  = mem_valid && !mem_ready;
    wire bus_wr   = (mem_wstrb != 4'b0000);

    // -------------------------------------------------------------------------
    // ROM (8 KiB) & RAM (4 KiB)
    // -------------------------------------------------------------------------
    // Drop the two lowest byte-offset bits [1:0] to form word indices:
    //   - ROM (2048 words): mem_addr[12:2] (11 bits)
    //   - RAM (1024 words): mem_addr[11:2] (10 bits)
    wire [31:0] rom_rdata;
    bram_rom #(
        .ROM_FILE (ROM_FILE),
        .WORDS    (2048)
    ) u_rom (
        .clk   (clk12MHz),
        .en    (bus_req && sel_rom),
        .addr  (mem_addr[12:2]),
        .rdata (rom_rdata)
    );

    wire [31:0] ram_rdata;
    bram_ram #(
        .WORDS (1024)
    ) u_ram (
        .clk   (clk12MHz),
        .en    (bus_req && sel_ram),
        .addr  (mem_addr[11:2]),
        .wstrb (mem_wstrb),
        .wdata (mem_wdata),
        .rdata (ram_rdata)
    );

    // -------------------------------------------------------------------------
    // UART (115200 8N1 + 16-byte RX FIFO)
    // -------------------------------------------------------------------------
    // Single-cycle strobes for UART side effects:
    //   - Writing 0x1000_0000 (`mmio_uart_data_wr`): starts TX of `mem_wdata[7:0]`.
    //   - Reading 0x1000_0000 (`mmio_uart_data_rd`): pops the RX FIFO. Because
    //     `mmio_rdata <= {23'd0, uart_rx_valid, uart_rx_data}` and `rx_pop`
    //     evaluate on the same posedge (NBA semantics), `mmio_rdata` safely
    //     captures the current head byte before `rd_ptr` increments!
    //   - Reading 0x1000_0004 (`mmio_uart_status_rd`): clears `rx_overrun` after
    //     capturing the status word into `mmio_rdata`.
    wire       mmio_uart_data_rd   = bus_req && sel_mmio && !bus_wr && (mem_addr[7:0] == 8'h00);
    wire       mmio_uart_data_wr   = bus_req && sel_mmio &&  bus_wr && (mem_addr[7:0] == 8'h00);
    wire       mmio_uart_status_rd = bus_req && sel_mmio && !bus_wr && (mem_addr[7:0] == 8'h04);

    wire [7:0] uart_rx_data;
    wire       uart_rx_valid;
    wire       uart_rx_full;
    wire       uart_rx_overrun;
    wire       uart_tx_busy;

    uart #(
        .CLK_FREQ  (12000000),
        .BAUD_RATE (115200)
    ) u_uart (
        .clk              (clk12MHz),
        .rst_n            (rst_n),
        .uart_tx          (uart_tx),
        .uart_rx          (uart_rx),
        .tx_start         (mmio_uart_data_wr),
        .tx_data          (mem_wdata[7:0]),
        .tx_busy          (uart_tx_busy),
        .rx_pop           (mmio_uart_data_rd),
        .rx_data          (uart_rx_data),
        .rx_valid         (uart_rx_valid),
        .rx_full          (uart_rx_full),
        .rx_overrun       (uart_rx_overrun),
        .rx_clear_overrun (mmio_uart_status_rd)
    );

    // -------------------------------------------------------------------------
    // Peripherals: LED Matrix, Speaker, RGB, Timers
    // -------------------------------------------------------------------------
    reg [31:0] led_reg; // Software-visible 4x8 LED matrix state (active-high)
    reg [15:0] spk_div; // Piezo half-period divider; 0 = muted
    reg [2:0]  rgb_reg; // RGB LED outputs: {blue, green, red}

    wire [7:0] led_bus;
    wire [3:0] lcol_bus;
    led_matrix u_leds (
        .clk       (clk12MHz),
        .rst_n     (rst_n),
        .led_state (led_reg),
        .led       (led_bus),
        .lcol      (lcol_bus)
    );
    assign {led8, led7, led6, led5, led4, led3, led2, led1} = led_bus;
    assign {lcol4, lcol3, lcol2, lcol1} = lcol_bus;

    assign {blue, green, red} = rgb_reg;

    // Piezo speaker half-period divider at 12 MHz:
    //   Toggles `spk_toggle` every (spk_div + 1) clock cycles, producing tone
    //   frequency f = 12,000,000 / (2 * (spk_div + 1)) Hz.
    //   `spkp` and `spkm` are driven in differential anti-phase (doubling the
    //   peak-to-peak swing across the piezo to ~6.6 Vpp from 3.3 V I/O). When
    //   `spk_div == 0`, both pins are held LOW to mute with zero DC bias.
    reg [15:0] spk_cnt;
    reg        spk_toggle;
    always @(posedge clk12MHz or negedge rst_n) begin
        if (!rst_n) begin
            spk_cnt    <= 16'd0;
            spk_toggle <= 1'b0;
        end else if (spk_div == 16'd0) begin
            spk_cnt    <= 16'd0;
            spk_toggle <= 1'b0;
        end else if (spk_cnt >= spk_div) begin
            spk_cnt    <= 16'd0;
            spk_toggle <= ~spk_toggle;
        end else begin
            spk_cnt <= spk_cnt + 16'd1;
        end
    end
    assign spkp = (spk_div != 16'd0) ?  spk_toggle : 1'b0;
    assign spkm = (spk_div != 16'd0) ? ~spk_toggle : 1'b0;

    // Timers: microsecond counter (12 cycles = 1 us at 12 MHz) and cycle counter
    //   - `timer_cycles`: increments every clock (~357.9 s before 32-bit wrap)
    //   - `timer_us`    : increments every 12 clocks (0..11), ~71.6 min wrap
    reg [3:0]  us_prescale;
    reg [31:0] timer_us;
    reg [31:0] timer_cycles;

    always @(posedge clk12MHz or negedge rst_n) begin
        if (!rst_n) begin
            us_prescale  <= 4'd0;
            timer_us     <= 32'd0;
            timer_cycles <= 32'd0;
        end else begin
            timer_cycles <= timer_cycles + 32'd1;
            if (us_prescale == 4'd11) begin
                us_prescale <= 4'd0;
                timer_us    <= timer_us + 32'd1;
            end else begin
                us_prescale <= us_prescale + 4'd1;
            end
        end
    end

    // -------------------------------------------------------------------------
    // MMIO Read/Write & Bus Ready Mux
    // -------------------------------------------------------------------------
    // All memory slaves (ROM, RAM, MMIO) operate with identical 1-cycle read
    // latency: on the clock edge when `bus_req` is HIGH, `mem_ready` goes HIGH,
    // the targeted slave registers its read output (`rom_rdata`, `ram_rdata`, or
    // `mmio_rdata`), and `rdata_src` records which source drives `mem_rdata`.
    reg [1:0]  rdata_src;
    reg [31:0] mmio_rdata;

    localparam [1:0] SRC_ROM  = 2'd0;
    localparam [1:0] SRC_RAM  = 2'd1;
    localparam [1:0] SRC_MMIO = 2'd2;

    always @(*) begin
        case (rdata_src)
            SRC_ROM:  mem_rdata = rom_rdata;
            SRC_RAM:  mem_rdata = ram_rdata;
            default:  mem_rdata = mmio_rdata;
        endcase
    end

    always @(posedge clk12MHz or negedge rst_n) begin
        if (!rst_n) begin
            mem_ready  <= 1'b0;
            rdata_src  <= SRC_ROM;
            mmio_rdata <= 32'd0;
            led_reg    <= 32'd0;
            spk_div    <= 16'd0;
            rgb_reg    <= 3'd0;
        end else begin
            if (bus_req) begin
                mem_ready <= 1'b1;

                if (sel_rom) begin
                    rdata_src <= SRC_ROM;
                end else if (sel_ram) begin
                    rdata_src <= SRC_RAM;
                end else begin
                    rdata_src <= SRC_MMIO;
                    if (sel_mmio) begin
                        if (bus_wr) begin
                            // MMIO register writes (word-aligned offset mem_addr[7:0])
                            case (mem_addr[7:0])
                                8'h10: led_reg <= mem_wdata;
                                8'h18: spk_div <= mem_wdata[15:0];
                                8'h1C: rgb_reg <= mem_wdata[2:0];
                                default: ; // UART_DATA write (8'h00) handled by mmio_uart_data_wr
                            endcase
                        end else begin
                            // MMIO register reads
                            case (mem_addr[7:0])
                                8'h00: mmio_rdata <= {23'd0, uart_rx_valid, uart_rx_data};
                                8'h04: mmio_rdata <= {28'd0, uart_rx_overrun, uart_rx_full, uart_rx_valid, uart_tx_busy};
                                8'h10: mmio_rdata <= led_reg;
                                8'h14: mmio_rdata <= {28'd0, btn_sync2};
                                8'h18: mmio_rdata <= {16'd0, spk_div};
                                8'h1C: mmio_rdata <= {29'd0, rgb_reg};
                                8'h20: mmio_rdata <= timer_us;
                                8'h24: mmio_rdata <= timer_cycles;
                                8'h28: mmio_rdata <= 32'h5256_3332; // "RV32"
                                default: mmio_rdata <= 32'h0000_0000;
                            endcase
                        end
                    end else begin
                        // Unmapped physical address sentinel for easier bus debugging
                        mmio_rdata <= 32'hDEAD_BEEF;
                    end
                end
            end else begin
                mem_ready <= 1'b0;
            end
        end
    end

endmodule
