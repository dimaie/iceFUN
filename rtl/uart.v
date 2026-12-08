`timescale 1ns/1ps

// =============================================================================
// Module: uart
// =============================================================================
// Full-duplex 8N1 UART transceiver (1 start bit, 8 data bits LSB-first, no
// parity, 1 stop bit) with a 16-byte synchronous receive FIFO.
//
// 8N1 Serial Frame Timing (line idles HIGH = 1):
//
//   Idle    Start   D0   D1   D2   D3   D4   D5   D6   D7   Stop    Idle
//   ----+       +----+----+----+----+----+----+----+----+-------+---------
//       |  0    | LSB                              MSB  |   1   |
//       +-------+----+----+----+----+----+----+----+----+
//       |<----->|<---------------- 8 bit times -------->|<----->|
//         1 bit                                           1 bit
//
// Baud-Rate Divider Math (default 12 MHz / 115200 bps):
//   DIV      = round(12,000,000 / 115,200) = 104 clock cycles per bit
//   Actual   = 12,000,000 / 104 = 115,384.6 bps (+0.16% error, well within
//              the ~2-3% tolerance of standard UART receivers).
//   HALF_DIV = 52 clock cycles (used to sample the center of the start bit).
//
// Why a 16-Byte RX FIFO?
//   At 115200 baud, a new byte arrives every ~86.8 us (~1,042 CPU clocks).
//   When pasting multi-line Intel HEX records from a terminal with zero
//   inter-character delay, firmware needs extra buffer headroom while parsing
//   previous lines and echoing characters; the 16-byte FIFO prevents dropped
//   bytes during bursts.
// =============================================================================

module uart #(
    parameter integer CLK_FREQ  = 12000000, // System clock frequency in Hz
    parameter integer BAUD_RATE = 115200    // Target serial baud rate in bps
) (
    input  wire       clk,              // System clock
    input  wire       rst_n,            // Active-low reset
    output reg        uart_tx,          // Serial TX output pin (idle HIGH)
    input  wire       uart_rx,          // Serial RX input pin (asynchronous)

    // CPU / MMIO Transmitter Interface
    input  wire       tx_start,         // 1-cycle strobe to begin transmitting tx_data
    input  wire [7:0] tx_data,          // Byte to transmit
    output reg        tx_busy,          // HIGH while a 10-bit frame is shifting out

    // CPU / MMIO Receiver FIFO Interface
    input  wire       rx_pop,           // 1-cycle strobe to consume head byte of RX FIFO
    output wire [7:0] rx_data,          // Combinational peek of FIFO head byte
    output wire       rx_valid,         // HIGH when RX FIFO is non-empty
    output wire       rx_full,          // HIGH when RX FIFO holds 16 bytes
    output reg        rx_overrun,       // Sticky flag: set if byte arrived when full & !rx_pop
    input  wire       rx_clear_overrun, // 1-cycle strobe to clear rx_overrun

    // External RX FIFO injection (for debugger console bridge)
    input  wire       ext_rx_push,      // 1-cycle strobe to push ext_rx_data into FIFO
    input  wire [7:0] ext_rx_data       // Injected byte from debugger host
);
    // Integer-rounded baud tick period: adding (BAUD_RATE / 2) rounds to nearest
    localparam integer DIV      = (CLK_FREQ + (BAUD_RATE / 2)) / BAUD_RATE; // 104 for 12MHz/115200
    localparam integer HALF_DIV = DIV / 2;

    // -------------------------------------------------------------------------
    // UART Transmitter (8N1)
    // -------------------------------------------------------------------------
    // Uses a 10-bit shift register loaded with {1'b1 (stop), tx_data, 1'b0 (start)}.
    // Because UART sends LSB first, `tx_shift[0]` is driven onto `uart_tx` and
    // shifted right by 1 every `DIV` clocks, shifting 1'b1 (idle/stop polarity)
    // into bit 9. After 10 bit periods (`tx_bit_idx` 0..9), `tx_busy` clears.
    reg [7:0]  tx_clk_cnt; // Counts 0 .. DIV-1 clocks per bit cell
    reg [3:0]  tx_bit_idx; // Bit index 0..9 (0=start, 1..8=D0..D7, 9=stop)
    reg [9:0]  tx_shift;   // 10-bit TX frame shift register

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            uart_tx    <= 1'b1;
            tx_busy    <= 1'b0;
            tx_clk_cnt <= 8'd0;
            tx_bit_idx <= 4'd0;
            tx_shift   <= 10'h3FF;
        end else begin
            if (!tx_busy) begin
                uart_tx <= 1'b1; // Hold line HIGH (Mark/Idle) between frames
                if (tx_start) begin
                    tx_shift   <= {1'b1, tx_data, 1'b0}; // stop, data[7:0], start
                    tx_busy    <= 1'b1;
                    tx_clk_cnt <= 8'd0;
                    tx_bit_idx <= 4'd0;
                end
            end else begin
                uart_tx <= tx_shift[0];
                if (tx_clk_cnt == DIV - 1) begin
                    tx_clk_cnt <= 8'd0;
                    tx_shift   <= {1'b1, tx_shift[9:1]}; // Shift right; fill MSB with idle 1
                    if (tx_bit_idx == 4'd9) begin
                        tx_busy <= 1'b0; // Finished stop bit
                        uart_tx <= 1'b1;
                    end else begin
                        tx_bit_idx <= tx_bit_idx + 4'd1;
                    end
                end else begin
                    tx_clk_cnt <= tx_clk_cnt + 8'd1;
                end
            end
        end
    end

    // -------------------------------------------------------------------------
    // UART Receiver (8N1) + 16-byte synchronous FIFO
    // -------------------------------------------------------------------------
    // 2-Flip-Flop Clock-Domain Crossing (CDC) Synchronizer + Edge Detector:
    //   `uart_rx` is driven by an external clock (FTDI chip), so sampling it
    //   directly into FSM logic risks metastability. `rx_sync1` and `rx_sync2`
    //   synchronize the signal to `clk`; `rx_prev` delays it 1 more cycle so
    //   `(rx_prev && !rx_sync2)` cleanly detects a falling edge (start bit).
    //   All three reset to 1'b1 (UART idle) to avoid a spurious start on reset.
    reg       rx_sync1;
    reg       rx_sync2;
    reg       rx_prev;

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            rx_sync1 <= 1'b1;
            rx_sync2 <= 1'b1;
            rx_prev  <= 1'b1;
        end else begin
            rx_sync1 <= uart_rx;
            rx_sync2 <= rx_sync1;
            rx_prev  <= rx_sync2;
        end
    end

    // Receiver FSM States
    localparam [1:0] RX_IDLE  = 2'd0; // Wait for falling edge of start bit
    localparam [1:0] RX_START = 2'd1; // Wait HALF_DIV clocks to sample start-bit midpoint
    localparam [1:0] RX_DATA  = 2'd2; // Sample 8 data bits at DIV-clock mid-bit intervals
    localparam [1:0] RX_STOP  = 2'd3; // Sample stop-bit midpoint and push valid byte to FIFO

    reg [1:0] rx_state;     // Current RX FSM state
    reg [7:0] rx_clk_cnt;   // Baud phase counter
    reg [2:0] rx_bit_idx;   // Received data bit counter (0..7)
    reg [7:0] rx_shift;     // Incoming byte shift register
    reg       rx_push;      // 1-cycle strobe pushing `rx_push_byte` into FIFO
    reg [7:0] rx_push_byte; // Completed byte captured from `rx_shift`

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            rx_state     <= RX_IDLE;
            rx_clk_cnt   <= 8'd0;
            rx_bit_idx   <= 3'd0;
            rx_shift     <= 8'd0;
            rx_push      <= 1'b0;
            rx_push_byte <= 8'd0;
        end else begin
            rx_push <= 1'b0; // Default: push strobe lasts 1 clock cycle
            case (rx_state)
                RX_IDLE: begin
                    // Falling edge detected on synchronized RX line -> start bit begun
                    if (rx_prev && !rx_sync2) begin
                        rx_state   <= RX_START;
                        rx_clk_cnt <= 8'd0;
                    end
                end

                RX_START: begin
                    // Wait half a bit period so subsequent samples land in the
                    // center of each bit cell, maximizing noise/jitter margin.
                    if (rx_clk_cnt == HALF_DIV - 1) begin
                        if (!rx_sync2) begin
                            // Valid LOW start bit confirmed at midpoint
                            rx_state   <= RX_DATA;
                            rx_clk_cnt <= 8'd0;
                            rx_bit_idx <= 3'd0;
                        end else begin
                            // Line returned HIGH -> reject short noise glitch
                            rx_state <= RX_IDLE;
                        end
                    end else begin
                        rx_clk_cnt <= rx_clk_cnt + 8'd1;
                    end
                end

                RX_DATA: begin
                    // Sample every full bit period (`DIV` clocks) at bit center.
                    // Data arrives LSB-first, so each new bit enters at the MSB
                    // (`{rx_sync2, rx_shift[7:1]}`) and shifts down toward bit 0.
                    if (rx_clk_cnt == DIV - 1) begin
                        rx_clk_cnt <= 8'd0;
                        rx_shift   <= {rx_sync2, rx_shift[7:1]};
                        if (rx_bit_idx == 3'd7) begin
                            rx_state <= RX_STOP;
                        end else begin
                            rx_bit_idx <= rx_bit_idx + 3'd1;
                        end
                    end else begin
                        rx_clk_cnt <= rx_clk_cnt + 8'd1;
                    end
                end

                RX_STOP: begin
                    // Sample stop bit at its midpoint; only accept the byte if
                    // the stop bit is HIGH (framing-error rejection).
                    if (rx_clk_cnt == DIV - 1) begin
                        rx_state <= RX_IDLE;
                        if (rx_sync2) begin
                            rx_push      <= 1'b1;
                            rx_push_byte <= rx_shift;
                        end
                    end else begin
                        rx_clk_cnt <= rx_clk_cnt + 8'd1;
                    end
                end
            endcase
        end
    end

    // -------------------------------------------------------------------------
    // 16-Byte Circular RX FIFO
    // -------------------------------------------------------------------------
    // Uses 4-bit wrap-around read/write pointers and a separate 5-bit occupancy
    // counter (`fifo_cnt` = 0..16) to cleanly distinguish empty vs full.
    // `rx_data` presents the head element combinationally (First-Word-Fall-Through),
    // so the CPU can read `rx_data` and assert `rx_pop` on the same clock edge.
    reg [7:0] fifo_mem [0:15];
    reg [3:0] wr_ptr;
    reg [3:0] rd_ptr;
    reg [4:0] fifo_cnt;

    assign rx_valid = (fifo_cnt != 5'd0);
    assign rx_full  = (fifo_cnt == 5'd16);
    assign rx_data  = fifo_mem[rd_ptr];

    // Allow pushing into a full FIFO ONLY if a simultaneous pop frees a slot
    // on the very same clock cycle.
    wire       fifo_in_push = rx_push || ext_rx_push;
    wire [7:0] fifo_in_byte = ext_rx_push ? ext_rx_data : rx_push_byte;
    wire       do_push      = fifo_in_push && (!rx_full || rx_pop);
    wire       do_pop       = rx_pop && rx_valid;

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            wr_ptr     <= 4'd0;
            rd_ptr     <= 4'd0;
            fifo_cnt   <= 5'd0;
            rx_overrun <= 1'b0;
        end else begin
            // Clear sticky overrun on status read; however, if an actual overrun
            // occurs on the exact same cycle, setting rx_overrun wins (later NBA).
            if (rx_clear_overrun)
                rx_overrun <= 1'b0;
            if (fifo_in_push && rx_full && !rx_pop)
                rx_overrun <= 1'b1;

            if (do_push) begin
                fifo_mem[wr_ptr] <= fifo_in_byte;
                wr_ptr           <= wr_ptr + 4'd1;
            end
            if (do_pop) begin
                rd_ptr <= rd_ptr + 4'd1;
            end

            // Update occupancy only when push and pop do not cancel out
            case ({do_push, do_pop})
                2'b10: fifo_cnt <= fifo_cnt + 5'd1; // Push only
                2'b01: fifo_cnt <= fifo_cnt - 5'd1; // Pop only
                default: ;                          // Neither, or simultaneous push + pop
            endcase
        end
    end

endmodule
