`timescale 1ns/1ps

// =============================================================================
// Module: led_matrix
// =============================================================================
// Time-multiplexed driver for the Devantech iceFUN on-board 4x8 LED matrix
// (32 LEDs driven using 8 row pins + 4 column-enable pins = 12 FPGA I/Os).
//
// Electrical Polarity on iceFUN:
//   - Software sees a clean 32-bit active-high register (`led_state`):
//       * `led_state[7:0]`   -> Column 0 (8 LEDs)
//       * `led_state[15:8]`  -> Column 1 (8 LEDs)
//       * `led_state[23:16]` -> Column 2 (8 LEDs)
//       * `led_state[31:24]` -> Column 3 (8 LEDs)
//   - Board hardware drives both columns (`lcol[3:0]`) and rows (`led[7:0]`)
//     ACTIVE-LOW (0 = ON, 1 = OFF), so this module asserts one-cold column
//     selects (`4'b1110` .. `4'b0111`) and bitwise-inverts (`~`) the row bits.
//
// Multiplexing & Refresh Rate (at 12 MHz `clk`):
//   - `scan_cnt` is 14 bits wide; `scan_cnt[13:12]` selects the active column.
//   - Each column stays active for 2^12 = 4,096 clocks (~341.3 us).
//   - A full 4-column scan completes every 2^14 = 16,384 clocks (~1.365 ms),
//     giving a flicker-free refresh rate of ~732.4 Hz (25% duty cycle/LED).
// =============================================================================

module led_matrix (
    input  wire        clk,       // 12 MHz system clock
    input  wire        rst_n,     // Active-low reset
    input  wire [31:0] led_state, // [7:0]=col0 .. [31:24]=col3, active-high
    output reg  [7:0]  led,       // 8 row cathodes/drivers (active-low)
    output reg  [3:0]  lcol       // 4 column enables (one-cold, active-low)
);
    // Free-running 14-bit scan divider counter
    reg [13:0] scan_cnt;

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            scan_cnt <= 14'd0;
        end else begin
            scan_cnt <= scan_cnt + 14'd1;
        end
    end

    // Top 2 bits cycle 0 -> 1 -> 2 -> 3 at ~2.93 kHz column step (~732 Hz frame)
    wire [1:0] col_sel = scan_cnt[13:12];

    // Combinational column/row multiplexer (converts active-high state to active-low pins)
    always @(*) begin
        case (col_sel)
            2'd0: begin
                lcol = 4'b1110;
                led  = ~led_state[7:0];
            end
            2'd1: begin
                lcol = 4'b1101;
                led  = ~led_state[15:8];
            end
            2'd2: begin
                lcol = 4'b1011;
                led  = ~led_state[23:16];
            end
            2'd3: begin
                lcol = 4'b0111;
                led  = ~led_state[31:24];
            end
        endcase
    end

endmodule
