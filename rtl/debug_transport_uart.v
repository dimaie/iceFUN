`timescale 1ns/1ps

// =============================================================================
// Module: debug_transport_uart
// =============================================================================
// Self-contained 115200 8N1 UART packet & burst transport for the iceFUN RV32I
// hardware debugger. Shares the single physical UART (P4/P5) transparently
// with the Monitor ROM:
//   - Resets in pass-through console mode (`debug_mode == 0`).
//   - Passively snoops RX for the 4-byte non-ASCII magic sequence
//     `A5 DB D2 96` (ignored with zero echo by Monitor ROM).
//   - Once matched and `cpu_tx_busy == 0`, enters `debug_mode = 1` and pulses
//     `wake_pulse` so `debug_core` sends a 6-byte wake ACK (`RV32`).
//   - Exchanges 6-byte MSB-first packets: {cmd[7:0], arg[7:0], word[31:0]}.
//   - Supports full wire-speed burst streaming for CMD_READ_BLOCK / CMD_WRITE_BLOCK.
//   - Returns to `debug_mode = 0` when `dbg_exit_mode` pulses after CMD_DETACH.
// =============================================================================

module debug_transport_uart #(
    parameter integer CLK_FREQ  = 12000000,
    parameter integer BAUD_RATE = 115200
) (
    input  wire        clk,
    input  wire        rst_n,

    // Physical UART pins
    input  wire        uart_rx,
    output reg         dbg_uart_tx,

    // Mode handshake with SoC / CPU UART
    input  wire        cpu_tx_busy,
    output reg         debug_mode,
    output reg         wake_pulse,
    input  wire        dbg_exit_mode,

    // 6-byte packet interface to debug_core
    input  wire [47:0] status_word,
    input  wire        status_valid,
    output reg  [47:0] cmd_word,
    output reg         cmd_valid,

    // Burst streaming interface
    input  wire        burst_tx_active,
    input  wire [7:0]  burst_tx_byte,
    input  wire        burst_tx_we,
    output wire        burst_tx_busy,

    input  wire        burst_rx_active,
    output wire [7:0]  burst_rx_byte,
    output wire        burst_rx_done,
    output reg         tx_header_done
);
    localparam integer DIV      = (CLK_FREQ + (BAUD_RATE / 2)) / BAUD_RATE; // 104
    localparam integer HALF_DIV = DIV / 2;                                   // 52

    // -------------------------------------------------------------------------
    // 8N1 UART Receiver (2-FF CDC synchronizer)
    // -------------------------------------------------------------------------
    reg rx_sync1, rx_sync2, rx_prev;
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

    localparam [1:0] RX_IDLE  = 2'd0;
    localparam [1:0] RX_START = 2'd1;
    localparam [1:0] RX_DATA  = 2'd2;
    localparam [1:0] RX_STOP  = 2'd3;

    reg [1:0] rx_state;
    reg [7:0] rx_clk_cnt;
    reg [2:0] rx_bit_idx;
    reg [7:0] rx_shift;
    reg [7:0] rx_byte;
    reg       rx_done;

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            rx_state   <= RX_IDLE;
            rx_clk_cnt <= 8'd0;
            rx_bit_idx <= 3'd0;
            rx_shift   <= 8'd0;
            rx_byte    <= 8'd0;
            rx_done    <= 1'b0;
        end else begin
            rx_done <= 1'b0;
            case (rx_state)
                RX_IDLE: begin
                    if (rx_prev && !rx_sync2) begin
                        rx_state   <= RX_START;
                        rx_clk_cnt <= 8'd0;
                    end
                end
                RX_START: begin
                    if (rx_clk_cnt == HALF_DIV - 1) begin
                        if (!rx_sync2) begin
                            rx_state   <= RX_DATA;
                            rx_clk_cnt <= 8'd0;
                            rx_bit_idx <= 3'd0;
                        end else begin
                            rx_state <= RX_IDLE;
                        end
                    end else begin
                        rx_clk_cnt <= rx_clk_cnt + 8'd1;
                    end
                end
                RX_DATA: begin
                    if (rx_clk_cnt == DIV - 1) begin
                        rx_clk_cnt <= 8'd0;
                        rx_shift   <= {rx_sync2, rx_shift[7:1]};
                        if (rx_bit_idx == 3'd7)
                            rx_state <= RX_STOP;
                        else
                            rx_bit_idx <= rx_bit_idx + 3'd1;
                    end else begin
                        rx_clk_cnt <= rx_clk_cnt + 8'd1;
                    end
                end
                RX_STOP: begin
                    if (rx_clk_cnt == DIV - 1) begin
                        rx_state <= RX_IDLE;
                        if (rx_sync2) begin
                            rx_byte <= rx_shift;
                            rx_done <= 1'b1;
                        end
                    end else begin
                        rx_clk_cnt <= rx_clk_cnt + 8'd1;
                    end
                end
            endcase
        end
    end

    // -------------------------------------------------------------------------
    // 8N1 UART Transmitter
    // -------------------------------------------------------------------------
    reg [7:0] tx_byte;
    reg       tx_we;
    reg       tx_busy;
    reg [7:0] tx_clk_cnt;
    reg [3:0] tx_bit_idx;
    reg [9:0] tx_shift;

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            dbg_uart_tx <= 1'b1;
            tx_busy     <= 1'b0;
            tx_clk_cnt  <= 8'd0;
            tx_bit_idx  <= 4'd0;
            tx_shift    <= 10'h3FF;
        end else begin
            if (!tx_busy) begin
                dbg_uart_tx <= 1'b1;
                if (tx_we) begin
                    tx_shift   <= {1'b1, tx_byte, 1'b0};
                    tx_busy    <= 1'b1;
                    tx_clk_cnt <= 8'd0;
                    tx_bit_idx <= 4'd0;
                end
            end else begin
                dbg_uart_tx <= tx_shift[0];
                if (tx_clk_cnt == DIV - 1) begin
                    tx_clk_cnt <= 8'd0;
                    tx_shift   <= {1'b1, tx_shift[9:1]};
                    if (tx_bit_idx == 4'd9) begin
                        tx_busy     <= 1'b0;
                        dbg_uart_tx <= 1'b1;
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
    // Magic Wake Snoop & 6-Byte Packet Receiver
    // -------------------------------------------------------------------------
    reg [1:0]  magic_idx;
    reg        wake_pending;
    reg [39:0] rx_pkt_shift;
    reg [2:0]  rx_pkt_cnt;
    reg [17:0] rx_timeout;
    reg        tx_trigger;
    reg [47:0] tx_word_latched;
    reg        tx_pending;
    reg [18:0] tx_wait_timeout;

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            debug_mode      <= 1'b0;
            wake_pulse      <= 1'b0;
            magic_idx       <= 2'd0;
            wake_pending    <= 1'b0;
            rx_pkt_shift    <= 40'd0;
            rx_pkt_cnt      <= 3'd0;
            rx_timeout      <= 18'd0;
            cmd_word        <= 48'd0;
            cmd_valid       <= 1'b0;
            tx_trigger      <= 1'b0;
            tx_word_latched <= 48'd0;
            tx_pending      <= 1'b0;
            tx_wait_timeout <= 19'd0;
        end else begin
            wake_pulse <= 1'b0;
            cmd_valid  <= 1'b0;
            tx_trigger <= 1'b0;

            if (dbg_exit_mode) begin
                debug_mode   <= 1'b0;
                magic_idx    <= 2'd0;
                wake_pending <= 1'b0;
                rx_pkt_cnt   <= 3'd0;
                rx_timeout   <= 18'd0;
                tx_pending   <= 1'b0;
            end else if (!debug_mode) begin
                rx_pkt_cnt <= 3'd0;
                rx_timeout <= 18'd0;
                if (rx_done) begin
                    case (magic_idx)
                        2'd0: magic_idx <= (rx_byte == 8'hA5) ? 2'd1 : 2'd0;
                        2'd1: magic_idx <= (rx_byte == 8'hDB) ? 2'd2 : ((rx_byte == 8'hA5) ? 2'd1 : 2'd0);
                        2'd2: magic_idx <= (rx_byte == 8'hD2) ? 2'd3 : ((rx_byte == 8'hA5) ? 2'd1 : 2'd0);
                        2'd3: begin
                            if (rx_byte == 8'h96) begin
                                wake_pending <= 1'b1;
                                magic_idx    <= 2'd0;
                            end else begin
                                magic_idx <= (rx_byte == 8'hA5) ? 2'd1 : 2'd0;
                            end
                        end
                    endcase
                end

                if (wake_pending && !cpu_tx_busy) begin
                    debug_mode      <= 1'b1;
                    wake_pending    <= 1'b0;
                    wake_pulse      <= 1'b1;
                    tx_pending      <= 1'b1;
                    tx_wait_timeout <= 19'd0;
                end
            end else begin
                // Active debug mode: collect 6-byte packets unless burst RX owns stream
                if (burst_rx_active) begin
                    rx_pkt_cnt <= 3'd0;
                    rx_timeout <= 18'd0;
                end else if (rx_done) begin
                    rx_timeout <= 18'd0;
                    if (rx_pkt_cnt == 3'd5) begin
                        cmd_word        <= {rx_pkt_shift, rx_byte};
                        cmd_valid       <= 1'b1;
                        rx_pkt_cnt      <= 3'd0;
                        tx_pending      <= 1'b1;
                        tx_wait_timeout <= 19'd0;
                    end else begin
                        rx_pkt_shift <= {rx_pkt_shift[31:0], rx_byte};
                        rx_pkt_cnt   <= rx_pkt_cnt + 3'd1;
                    end
                end else if (rx_pkt_cnt != 3'd0) begin
                    if (rx_timeout < 18'd120_000) begin // ~10 ms inter-byte timeout
                        rx_timeout <= rx_timeout + 18'd1;
                    end else begin
                        rx_pkt_cnt <= 3'd0;
                        rx_timeout <= 18'd0;
                    end
                end
            end

            // Await debug_core status response
            if (tx_pending) begin
                if (status_valid) begin
                    tx_word_latched <= status_word;
                    tx_trigger      <= 1'b1;
                    tx_pending      <= 1'b0;
                end else if (burst_rx_active) begin
                    tx_wait_timeout <= 19'd0;
                end else if (tx_wait_timeout < 19'd300_000) begin // ~25 ms fallback
                    tx_wait_timeout <= tx_wait_timeout + 19'd1;
                end else begin
                    tx_word_latched <= status_word;
                    tx_trigger      <= 1'b1;
                    tx_pending      <= 1'b0;
                end
            end
        end
    end

    // -------------------------------------------------------------------------
    // 6-Byte Packet Transmitter (MSB first) + Burst TX Mux
    // -------------------------------------------------------------------------
    localparam [1:0] TX_IDLE      = 2'd0;
    localparam [1:0] TX_WAIT_BUSY = 2'd1;
    localparam [1:0] TX_WAIT_DONE = 2'd2;

    reg [1:0] tx_fsm;
    reg [2:0] tx_byte_idx;

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            tx_fsm         <= TX_IDLE;
            tx_byte        <= 8'h00;
            tx_we          <= 1'b0;
            tx_byte_idx    <= 3'd0;
            tx_header_done <= 1'b0;
        end else begin
            tx_header_done <= 1'b0;
            case (tx_fsm)
                TX_IDLE: begin
                    tx_we <= 1'b0;
                    if (tx_trigger) begin
                        tx_byte_idx <= 3'd0;
                        tx_byte     <= tx_word_latched[47:40];
                        tx_we       <= 1'b1;
                        tx_fsm      <= TX_WAIT_BUSY;
                    end else if (burst_tx_active) begin
                        tx_byte <= burst_tx_byte;
                        tx_we   <= burst_tx_we;
                    end
                end
                TX_WAIT_BUSY: begin
                    if (tx_busy) begin
                        tx_we  <= 1'b0;
                        tx_fsm <= TX_WAIT_DONE;
                    end
                end
                TX_WAIT_DONE: begin
                    if (!tx_busy) begin
                        if (tx_byte_idx == 3'd5) begin
                            tx_header_done <= 1'b1;
                            tx_fsm         <= TX_IDLE;
                        end else begin
                            tx_byte_idx <= tx_byte_idx + 3'd1;
                            case (tx_byte_idx)
                                3'd0: tx_byte <= tx_word_latched[39:32];
                                3'd1: tx_byte <= tx_word_latched[31:24];
                                3'd2: tx_byte <= tx_word_latched[23:16];
                                3'd3: tx_byte <= tx_word_latched[15:8];
                                3'd4: tx_byte <= tx_word_latched[7:0];
                                default: tx_byte <= 8'h00;
                            endcase
                            tx_we  <= 1'b1;
                            tx_fsm <= TX_WAIT_BUSY;
                        end
                    end
                end
                default: tx_fsm <= TX_IDLE;
            endcase
        end
    end

    reg burst_tx_busy_reg;
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n)
            burst_tx_busy_reg <= 1'b0;
        else if (burst_tx_we)
            burst_tx_busy_reg <= 1'b1;
        else if (!tx_busy && !tx_we)
            burst_tx_busy_reg <= 1'b0;
    end

    assign burst_tx_busy = burst_tx_busy_reg || tx_busy || tx_we || burst_tx_we;
    assign burst_rx_byte = rx_byte;
    assign burst_rx_done = rx_done && burst_rx_active;

endmodule
