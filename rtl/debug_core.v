`timescale 1ns/1ps

// =============================================================================
// Module: debug_core
// =============================================================================
// Hardware Debug Controller for the iceFUN RV32I SoC.
// Provides non-intrusive CPU halt/resume, hardware single-stepping, 4 hardware
// breakpoint comparators (working across both ROM and RAM), full 32-bit
// register file + PC inspection/modification, 32-bit memory/MMIO peek/poke,
// 256-byte burst block read/write, CPU reset, and a 256-byte EBR console TX
// capture + RX injection bridge while debug mode is active.
//
// 6-Byte Packet Format:
//   Request : {cmd[7:0], arg[7:0], word[31:0]}
//   Response: {flags[7:0], echo_or_arg[7:0], data[31:0]}
//
// Status Flags (response byte 5):
//   Bit 0 (0x01): is_halted
//   Bit 1 (0x02): step_done
//   Bit 2 (0x04): bp_hit
//   Bit 3 (0x08): ebreak_hit
//   Bit 4 (0x10): console_tx_avail
// =============================================================================

module debug_core #(
    parameter [31:0] SIGNATURE = 32'h5256_3332 // ASCII "RV32"
) (
    input  wire        clk,
    input  wire        rst_n,

    // Mode & 6-byte packet interface from debug_transport_uart
    input  wire        debug_mode,
    input  wire        wake_pulse,
    output reg         dbg_exit_mode,
    input  wire [47:0] cmd_word,
    input  wire        cmd_valid,
    output reg  [47:0] status_word,
    output reg         status_valid,

    // Burst streaming interface
    output reg         burst_tx_active,
    output reg  [7:0]  burst_tx_byte,
    output reg         burst_tx_we,
    input  wire        burst_tx_busy,
    output reg         burst_rx_active,
    input  wire [7:0]  burst_rx_byte,
    input  wire        burst_rx_done,
    input  wire        tx_header_done,

    // RV32I CPU debug interface
    output reg         dbg_halt_req,
    output reg         dbg_step_pulse,
    output wire        dbg_bp_match,
    output wire        dbg_ebreak_halt,
    output reg         dbg_set_pc,
    output reg  [31:0] dbg_pc_val,
    output reg  [4:0]  dbg_reg_addr,
    output reg         dbg_reg_wr,
    output reg  [31:0] dbg_reg_wdata,
    output reg         dbg_cpu_reset,
    input  wire        cpu_halted,
    input  wire        cpu_at_fetch,
    input  wire        cpu_ebreak_now,
    input  wire [31:0] cpu_pc,
    input  wire [31:0] cpu_instr,
    input  wire [31:0] dbg_reg_rdata,

    // SoC bus master interface (active when cpu_halted == 1)
    output reg         dbg_mem_valid,
    input  wire        dbg_mem_ready,
    output reg  [31:0] dbg_mem_addr,
    output reg  [31:0] dbg_mem_wdata,
    output reg  [3:0]  dbg_mem_wstrb,
    input  wire [31:0] dbg_mem_rdata,

    // Console TX snoop & RX injection
    input  wire        cpu_uart_tx_we,
    input  wire [7:0]  cpu_uart_tx_data,
    output reg         ext_rx_push,
    output reg  [7:0]  ext_rx_data
);
    // Command opcodes
    localparam [7:0] CMD_PING        = 8'h01;
    localparam [7:0] CMD_STATUS      = 8'h02;
    localparam [7:0] CMD_HALT        = 8'h03;
    localparam [7:0] CMD_RESUME      = 8'h04;
    localparam [7:0] CMD_STEP        = 8'h05;
    localparam [7:0] CMD_READ_MEM    = 8'h06;
    localparam [7:0] CMD_WRITE_MEM   = 8'h07;
    localparam [7:0] CMD_READ_REG    = 8'h08;
    localparam [7:0] CMD_SET_PC      = 8'h09;
    localparam [7:0] CMD_WRITE_REG   = 8'h0A;
    localparam [7:0] CMD_SET_BP      = 8'h0B;
    localparam [7:0] CMD_READ_BLOCK  = 8'h0C;
    localparam [7:0] CMD_WRITE_BLOCK = 8'h0D;
    localparam [7:0] CMD_RESET_CPU   = 8'h0E;
    localparam [7:0] CMD_DETACH      = 8'h0F;
    localparam [7:0] CMD_CONSOLE_IO  = 8'h10;

    // FSM states
    localparam [4:0]
        STATE_RUNNING             = 5'd0,
        STATE_WAIT_HALT           = 5'd1,
        STATE_HALTED              = 5'd2,
        STATE_STEP_LAUNCH         = 5'd3,
        STATE_STEP_WAIT           = 5'd4,
        STATE_MEM_READ            = 5'd5,
        STATE_MEM_WRITE           = 5'd6,
        STATE_REG_READ            = 5'd7,
        STATE_BURST_READ_WAIT_HDR = 5'd8,
        STATE_BURST_READ_MEM      = 5'd9,
        STATE_BURST_READ_TX_START = 5'd10,
        STATE_BURST_READ_TX_WAIT  = 5'd11,
        STATE_BURST_WRITE_WAIT_RX = 5'd12,
        STATE_BURST_WRITE_MEM     = 5'd13,
        STATE_RESET_WAIT_HALT     = 5'd14,
        STATE_RESET_PULSE         = 5'd15,
        STATE_DETACH_WAIT         = 5'd16,
        STATE_CON_READ            = 5'd17,
        STATE_REG_READ_WAIT       = 5'd18;

    reg [4:0]  state;
    reg [4:0]  con_ret_state;
    reg        step_done;
    reg        bp_hit;
    reg        ebreak_hit;
    reg        reset_keep_halted;
    reg [1:0]  mem_byte_off;
    reg [7:0]  pending_arg;
    reg [15:0] watchdog;
    reg [8:0]  burst_count;
    reg [31:0] burst_addr;
    reg [7:0]  burst_len;
    reg [23:0] burst_timeout;

    // 4 Hardware Breakpoints (word-aligned PC comparators)
    reg [3:0]  bp_en;
    reg [31:0] bp_addr [0:3];

    assign dbg_ebreak_halt = debug_mode;
    assign dbg_bp_match = debug_mode && (state == STATE_RUNNING) && cpu_at_fetch && (
        (bp_en[0] && (cpu_pc == bp_addr[0])) ||
        (bp_en[1] && (cpu_pc == bp_addr[1])) ||
        (bp_en[2] && (cpu_pc == bp_addr[2])) ||
        (bp_en[3] && (cpu_pc == bp_addr[3]))
    );

    // -------------------------------------------------------------------------
    // 256-Byte EBR Console TX Capture FIFO (1R1W synchronous RAM, no async reset)
    // -------------------------------------------------------------------------
    reg [7:0] con_buf [0:255];
    reg [7:0] con_wr;
    reg [7:0] con_rd;
    reg [8:0] con_cnt;
    reg [7:0] con_rdata;
    reg        con_pop;
    reg [2:0]  con_pop_idx;
    reg [1:0]  con_step;
    reg [31:0] con_pack;

    wire con_avail = (con_cnt != 9'd0);
    wire con_push  = debug_mode && cpu_uart_tx_we && ((con_cnt < 9'd256) || con_pop);

    always @(posedge clk) begin
        if (con_push)
            con_buf[con_wr] <= cpu_uart_tx_data;
        con_rdata <= con_buf[con_rd];
    end

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            con_wr  <= 8'd0;
            con_rd  <= 8'd0;
            con_cnt <= 9'd0;
        end else if (wake_pulse || dbg_exit_mode) begin
            con_wr  <= 8'd0;
            con_rd  <= 8'd0;
            con_cnt <= 9'd0;
        end else begin
            if (con_push)
                con_wr <= con_wr + 8'd1;
            if (con_pop && con_avail)
                con_rd <= con_rd + 8'd1;
            case ({con_push, (con_pop && con_avail)})
                2'b10:   con_cnt <= con_cnt + 9'd1;
                2'b01:   con_cnt <= con_cnt - 9'd1;
                default: ;
            endcase
        end
    end

    // Decoded command fields
    wire [7:0]  cmd_op   = cmd_word[47:40];
    wire [7:0]  cmd_arg  = cmd_word[39:32];
    wire [31:0] cmd_data = cmd_word[31:0];

    wire [7:0] flags_now = {3'b000, con_avail, ebreak_hit, bp_hit, step_done, cpu_halted};

    // Byte extraction for CMD_READ_MEM
    wire [7:0] mem_rbyte =
        (mem_byte_off == 2'd0) ? dbg_mem_rdata[7:0]   :
        (mem_byte_off == 2'd1) ? dbg_mem_rdata[15:8]  :
        (mem_byte_off == 2'd2) ? dbg_mem_rdata[23:16] : dbg_mem_rdata[31:24];

    // Byte extraction for burst read
    wire [7:0] burst_rbyte =
        (burst_addr[1:0] == 2'd0) ? dbg_mem_rdata[7:0]   :
        (burst_addr[1:0] == 2'd1) ? dbg_mem_rdata[15:8]  :
        (burst_addr[1:0] == 2'd2) ? dbg_mem_rdata[23:16] : dbg_mem_rdata[31:24];

    // Main Debug FSM
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            state             <= STATE_RUNNING;
            con_ret_state     <= STATE_RUNNING;
            dbg_exit_mode     <= 1'b0;
            status_word       <= {8'h00, 8'h01, SIGNATURE};
            status_valid      <= 1'b0;
            burst_tx_active   <= 1'b0;
            burst_tx_byte     <= 8'h00;
            burst_tx_we       <= 1'b0;
            burst_rx_active   <= 1'b0;
            dbg_halt_req      <= 1'b0;
            dbg_step_pulse    <= 1'b0;
            dbg_set_pc        <= 1'b0;
            dbg_pc_val        <= 32'd0;
            dbg_reg_addr      <= 5'd0;
            dbg_reg_wr        <= 1'b0;
            dbg_reg_wdata     <= 32'd0;
            dbg_cpu_reset     <= 1'b0;
            dbg_mem_valid     <= 1'b0;
            dbg_mem_addr      <= 32'd0;
            dbg_mem_wdata     <= 32'd0;
            dbg_mem_wstrb     <= 4'b0000;
            step_done         <= 1'b0;
            bp_hit            <= 1'b0;
            ebreak_hit        <= 1'b0;
            reset_keep_halted <= 1'b0;
            mem_byte_off      <= 2'd0;
            pending_arg       <= 8'd0;
            watchdog          <= 16'd0;
            burst_count       <= 9'd0;
            burst_addr        <= 32'd0;
            burst_len         <= 8'd0;
            burst_timeout     <= 24'd0;
            bp_en             <= 4'b0000;
            bp_addr[0]        <= 32'd0;
            bp_addr[1]        <= 32'd0;
            bp_addr[2]        <= 32'd0;
            bp_addr[3]        <= 32'd0;
            ext_rx_push       <= 1'b0;
            ext_rx_data       <= 8'd0;
            con_pop           <= 1'b0;
            con_pop_idx       <= 3'd0;
            con_step          <= 2'd0;
            con_pack          <= 32'd0;
        end else begin
            dbg_exit_mode  <= 1'b0;
            status_valid   <= 1'b0;
            dbg_step_pulse <= 1'b0;
            dbg_set_pc     <= 1'b0;
            dbg_reg_wr     <= 1'b0;
            dbg_cpu_reset  <= 1'b0;
            burst_tx_we    <= 1'b0;
            ext_rx_push    <= 1'b0;
            con_pop        <= 1'b0;

            if (wake_pulse) begin
                // Fresh debug session: keep CPU running unless halted by host
                status_word  <= {flags_now, 8'h52, SIGNATURE};
                status_valid <= 1'b1;
            end else begin
                case (state)
                    // ---------------------------------------------------------
                    // STATE_RUNNING: CPU runs freely; monitor HW BP & EBREAK
                    // ---------------------------------------------------------
                    STATE_RUNNING: begin
                        dbg_halt_req  <= 1'b0;
                        dbg_mem_valid <= 1'b0;
                        dbg_mem_wstrb <= 4'b0000;

                        if (dbg_bp_match) begin
                            dbg_halt_req <= 1'b1;
                            bp_hit       <= 1'b1;
                            ebreak_hit   <= 1'b0;
                            step_done    <= 1'b0;
                            state        <= STATE_HALTED;
                        end else if (cpu_ebreak_now) begin
                            dbg_halt_req <= 1'b1;
                            bp_hit       <= 1'b0;
                            ebreak_hit   <= 1'b1;
                            step_done    <= 1'b0;
                            state        <= STATE_HALTED;
                        end else if (cmd_valid) begin
                            case (cmd_op)
                                CMD_PING: begin
                                    status_word  <= {flags_now, CMD_PING, SIGNATURE};
                                    status_valid <= 1'b1;
                                end
                                CMD_STATUS: begin
                                    status_word  <= {flags_now, CMD_STATUS, cpu_pc};
                                    status_valid <= 1'b1;
                                end
                                CMD_HALT: begin
                                    dbg_halt_req <= 1'b1;
                                    step_done    <= 1'b0;
                                    bp_hit       <= 1'b0;
                                    ebreak_hit   <= 1'b0;
                                    watchdog     <= 16'd0;
                                    state        <= STATE_WAIT_HALT;
                                end
                                CMD_RESUME: begin
                                    status_word  <= {flags_now, CMD_RESUME, cpu_pc};
                                    status_valid <= 1'b1;
                                end
                                CMD_SET_BP: begin
                                    bp_en[cmd_arg[1:0]]   <= cmd_arg[7];
                                    bp_addr[cmd_arg[1:0]] <= {cmd_data[31:2], 2'b00};
                                    status_word           <= {flags_now, cmd_arg, {cmd_data[31:2], 2'b00}};
                                    status_valid          <= 1'b1;
                                end
                                CMD_RESET_CPU: begin
                                    dbg_halt_req      <= 1'b1;
                                    reset_keep_halted <= cmd_arg[0];
                                    dbg_pc_val        <= {cmd_data[31:2], 2'b00};
                                    step_done         <= 1'b0;
                                    bp_hit            <= 1'b0;
                                    ebreak_hit        <= 1'b0;
                                    watchdog          <= 16'd0;
                                    state             <= STATE_RESET_WAIT_HALT;
                                end
                                CMD_DETACH: begin
                                    bp_en        <= 4'b0000;
                                    step_done    <= 1'b0;
                                    bp_hit       <= 1'b0;
                                    ebreak_hit   <= 1'b0;
                                    status_word  <= {8'h00, CMD_DETACH, 32'h4259_4521}; // "BYE!"
                                    status_valid <= 1'b1;
                                    state        <= STATE_DETACH_WAIT;
                                end
                                CMD_CONSOLE_IO: begin
                                    if (cmd_arg[0]) begin
                                        ext_rx_push <= 1'b1;
                                        ext_rx_data <= cmd_data[7:0];
                                    end
                                    con_pop_idx   <= 3'd0;
                                    con_step      <= 2'd0;
                                    con_pack      <= 32'd0;
                                    con_ret_state <= STATE_RUNNING;
                                    state         <= STATE_CON_READ;
                                end
                                default: begin
                                    // Halted-only command received while running
                                    status_word  <= {flags_now, cmd_op, cpu_pc};
                                    status_valid <= 1'b1;
                                end
                            endcase
                        end
                    end

                    // ---------------------------------------------------------
                    // STATE_WAIT_HALT: Wait for CPU to reach S_HALTED
                    // ---------------------------------------------------------
                    STATE_WAIT_HALT: begin
                        if (cpu_halted) begin
                            status_word  <= {flags_now, CMD_HALT, cpu_pc};
                            status_valid <= 1'b1;
                            state        <= STATE_HALTED;
                        end else if (watchdog < 16'd60000) begin
                            watchdog <= watchdog + 16'd1;
                        end else begin
                            status_word  <= {flags_now, CMD_HALT, cpu_pc};
                            status_valid <= 1'b1;
                            state        <= STATE_HALTED;
                        end
                    end

                    // ---------------------------------------------------------
                    // STATE_HALTED: CPU frozen at instruction boundary
                    // ---------------------------------------------------------
                    STATE_HALTED: begin
                        dbg_halt_req  <= 1'b1;
                        dbg_mem_valid <= 1'b0;
                        dbg_mem_wstrb <= 4'b0000;

                        if (cmd_valid) begin
                            case (cmd_op)
                                CMD_PING: begin
                                    status_word  <= {flags_now, CMD_PING, SIGNATURE};
                                    status_valid <= 1'b1;
                                end
                                CMD_STATUS: begin
                                    status_word  <= {flags_now, CMD_STATUS, cpu_pc};
                                    status_valid <= 1'b1;
                                end
                                CMD_HALT: begin
                                    status_word  <= {flags_now, CMD_HALT, cpu_pc};
                                    status_valid <= 1'b1;
                                end
                                CMD_RESUME: begin
                                    dbg_halt_req <= 1'b0;
                                    step_done    <= 1'b0;
                                    bp_hit       <= 1'b0;
                                    ebreak_hit   <= 1'b0;
                                    status_word  <= {{3'b000, con_avail, 4'b0000}, CMD_RESUME, cpu_pc};
                                    status_valid <= 1'b1;
                                    state        <= STATE_RUNNING;
                                end
                                CMD_STEP: begin
                                    step_done      <= 1'b0;
                                    bp_hit         <= 1'b0;
                                    ebreak_hit     <= 1'b0;
                                    dbg_step_pulse <= 1'b1;
                                    watchdog       <= 16'd0;
                                    state          <= STATE_STEP_LAUNCH;
                                end
                                CMD_READ_MEM: begin
                                    dbg_mem_addr  <= {cmd_data[31:2], 2'b00};
                                    dbg_mem_wstrb <= 4'b0000;
                                    dbg_mem_valid <= 1'b1;
                                    mem_byte_off  <= cmd_data[1:0];
                                    watchdog      <= 16'd0;
                                    state         <= STATE_MEM_READ;
                                end
                                CMD_WRITE_MEM: begin
                                    dbg_mem_addr  <= {cmd_data[31:2], 2'b00};
                                    dbg_mem_wdata <= {4{cmd_arg}};
                                    dbg_mem_wstrb <= 4'b0001 << cmd_data[1:0];
                                    dbg_mem_valid <= 1'b1;
                                    pending_arg   <= cmd_arg;
                                    watchdog      <= 16'd0;
                                    state         <= STATE_MEM_WRITE;
                                end
                                CMD_READ_REG: begin
                                    if (cmd_arg == 8'd32) begin
                                        status_word  <= {flags_now, cmd_arg, cpu_pc};
                                        status_valid <= 1'b1;
                                    end else if (cmd_arg == 8'd33) begin
                                        status_word  <= {flags_now, cmd_arg, cpu_instr};
                                        status_valid <= 1'b1;
                                    end else begin
                                        dbg_reg_addr <= cmd_arg[4:0];
                                        pending_arg  <= cmd_arg;
                                        state        <= STATE_REG_READ_WAIT;
                                    end
                                end
                                CMD_SET_PC: begin
                                    dbg_set_pc   <= 1'b1;
                                    dbg_pc_val   <= {cmd_data[31:2], 2'b00};
                                    step_done    <= 1'b0;
                                    bp_hit       <= 1'b0;
                                    ebreak_hit   <= 1'b0;
                                    status_word  <= {flags_now, CMD_SET_PC, {cmd_data[31:2], 2'b00}};
                                    status_valid <= 1'b1;
                                end
                                CMD_WRITE_REG: begin
                                    if (cmd_arg == 8'd32) begin
                                        dbg_set_pc   <= 1'b1;
                                        dbg_pc_val   <= {cmd_data[31:2], 2'b00};
                                        status_word  <= {flags_now, cmd_arg, {cmd_data[31:2], 2'b00}};
                                        status_valid <= 1'b1;
                                    end else begin
                                        dbg_reg_addr  <= cmd_arg[4:0];
                                        dbg_reg_wdata <= cmd_data;
                                        dbg_reg_wr    <= 1'b1;
                                        status_word   <= {flags_now, cmd_arg, (cmd_arg[4:0] == 5'd0) ? 32'd0 : cmd_data};
                                        status_valid  <= 1'b1;
                                    end
                                end
                                CMD_SET_BP: begin
                                    bp_en[cmd_arg[1:0]]   <= cmd_arg[7];
                                    bp_addr[cmd_arg[1:0]] <= {cmd_data[31:2], 2'b00};
                                    status_word           <= {flags_now, cmd_arg, {cmd_data[31:2], 2'b00}};
                                    status_valid          <= 1'b1;
                                end
                                CMD_READ_BLOCK: begin
                                    burst_count     <= (cmd_arg == 8'h00) ? 9'd256 : {1'b0, cmd_arg};
                                    burst_addr      <= cmd_data;
                                    burst_len       <= cmd_arg;
                                    status_word     <= {flags_now, cmd_arg, cmd_data};
                                    status_valid    <= 1'b1;
                                    burst_tx_active <= 1'b0;
                                    burst_timeout   <= 24'd0;
                                    state           <= STATE_BURST_READ_WAIT_HDR;
                                end
                                CMD_WRITE_BLOCK: begin
                                    burst_count     <= (cmd_arg == 8'h00) ? 9'd256 : {1'b0, cmd_arg};
                                    burst_addr      <= cmd_data;
                                    burst_len       <= cmd_arg;
                                    burst_rx_active <= 1'b1;
                                    burst_timeout   <= 24'd0;
                                    state           <= STATE_BURST_WRITE_WAIT_RX;
                                end
                                CMD_RESET_CPU: begin
                                    reset_keep_halted <= cmd_arg[0];
                                    dbg_halt_req      <= cmd_arg[0];
                                    dbg_pc_val        <= {cmd_data[31:2], 2'b00};
                                    dbg_cpu_reset     <= 1'b1;
                                    step_done         <= 1'b0;
                                    bp_hit            <= 1'b0;
                                    ebreak_hit        <= 1'b0;
                                    state             <= STATE_RESET_PULSE;
                                end
                                CMD_DETACH: begin
                                    bp_en        <= 4'b0000;
                                    step_done    <= 1'b0;
                                    bp_hit       <= 1'b0;
                                    ebreak_hit   <= 1'b0;
                                    status_word  <= {8'h00, CMD_DETACH, 32'h4259_4521}; // "BYE!"
                                    status_valid <= 1'b1;
                                    state        <= STATE_DETACH_WAIT;
                                end
                                CMD_CONSOLE_IO: begin
                                    if (cmd_arg[0]) begin
                                        ext_rx_push <= 1'b1;
                                        ext_rx_data <= cmd_data[7:0];
                                    end
                                    con_pop_idx   <= 3'd0;
                                    con_step      <= 2'd0;
                                    con_pack      <= 32'd0;
                                    con_ret_state <= STATE_HALTED;
                                    state         <= STATE_CON_READ;
                                end
                                default: begin
                                    status_word  <= {flags_now, cmd_op, cpu_pc};
                                    status_valid <= 1'b1;
                                end
                            endcase
                        end
                    end

                    // ---------------------------------------------------------
                    // Single-Step Handshake: wait for CPU to leave S_HALTED,
                    // execute 1 instruction, and return to S_HALTED
                    // ---------------------------------------------------------
                    STATE_STEP_LAUNCH: begin
                        if (!cpu_halted) begin
                            state <= STATE_STEP_WAIT;
                        end else if (watchdog < 16'd16) begin
                            watchdog <= watchdog + 16'd1;
                        end else begin
                            status_word  <= {flags_now, CMD_STEP, cpu_pc};
                            status_valid <= 1'b1;
                            state        <= STATE_HALTED;
                        end
                    end

                    STATE_STEP_WAIT: begin
                        if (cpu_ebreak_now) begin
                            ebreak_hit   <= 1'b1;
                            step_done    <= 1'b1;
                            state        <= STATE_STEP_WAIT; // Next cycle cpu_halted==1
                        end else if (cpu_halted) begin
                            step_done    <= 1'b1;
                            status_word  <= {{3'b000, con_avail, ebreak_hit, 1'b0, 1'b1, 1'b1}, CMD_STEP, cpu_pc};
                            status_valid <= 1'b1;
                            state        <= STATE_HALTED;
                        end else if (watchdog < 16'd60000) begin
                            watchdog <= watchdog + 16'd1;
                        end else begin
                            status_word  <= {flags_now, CMD_STEP, cpu_pc};
                            status_valid <= 1'b1;
                            state        <= STATE_HALTED;
                        end
                    end

                    // ---------------------------------------------------------
                    // Single-Byte Bus Read / Write
                    // ---------------------------------------------------------
                    STATE_MEM_READ: begin
                        if (dbg_mem_ready || watchdog >= 16'd255) begin
                            dbg_mem_valid <= 1'b0;
                            status_word   <= {flags_now, CMD_READ_MEM, 24'd0, mem_rbyte};
                            status_valid  <= 1'b1;
                            state         <= STATE_HALTED;
                        end else begin
                            watchdog <= watchdog + 16'd1;
                        end
                    end

                    STATE_MEM_WRITE: begin
                        if (dbg_mem_ready || watchdog >= 16'd255) begin
                            dbg_mem_valid <= 1'b0;
                            dbg_mem_wstrb <= 4'b0000;
                            status_word   <= {flags_now, CMD_WRITE_MEM, 24'd0, pending_arg};
                            status_valid  <= 1'b1;
                            state         <= STATE_HALTED;
                        end else begin
                            watchdog <= watchdog + 16'd1;
                        end
                    end

                    // ---------------------------------------------------------
                    // Synchronous Register File Read (wait 1 cycle for EBR output)
                    // ---------------------------------------------------------
                    STATE_REG_READ_WAIT: begin
                        // At this posedge, rs1_raw <= regs_a[dbg_reg_addr]
                        state <= STATE_REG_READ;
                    end

                    STATE_REG_READ: begin
                        status_word  <= {flags_now, pending_arg, dbg_reg_rdata};
                        status_valid <= 1'b1;
                        state        <= STATE_HALTED;
                    end

                    // ---------------------------------------------------------
                    // Burst Read (6-byte header + N raw bytes)
                    // ---------------------------------------------------------
                    STATE_BURST_READ_WAIT_HDR: begin
                        if (tx_header_done) begin
                            burst_tx_active <= 1'b1;
                            dbg_mem_addr    <= {burst_addr[31:2], 2'b00};
                            dbg_mem_wstrb   <= 4'b0000;
                            dbg_mem_valid   <= 1'b1;
                            watchdog        <= 16'd0;
                            burst_timeout   <= 24'd0;
                            state           <= STATE_BURST_READ_MEM;
                        end else if (burst_timeout < 24'd12_000_000) begin
                            burst_timeout <= burst_timeout + 24'd1;
                        end else begin
                            burst_tx_active <= 1'b0;
                            state           <= STATE_HALTED;
                        end
                    end

                    STATE_BURST_READ_MEM: begin
                        if (dbg_mem_ready || watchdog >= 16'd255) begin
                            dbg_mem_valid <= 1'b0;
                            burst_tx_byte <= burst_rbyte;
                            burst_count   <= burst_count - 9'd1;
                            burst_addr    <= burst_addr + 32'd1;
                            state         <= STATE_BURST_READ_TX_START;
                        end else begin
                            watchdog <= watchdog + 16'd1;
                        end
                    end

                    STATE_BURST_READ_TX_START: begin
                        if (!burst_tx_busy) begin
                            burst_tx_we   <= 1'b1;
                            burst_timeout <= 24'd0;
                            state         <= STATE_BURST_READ_TX_WAIT;
                        end else if (burst_timeout < 24'd12_000_000) begin
                            burst_timeout <= burst_timeout + 24'd1;
                        end else begin
                            burst_tx_active <= 1'b0;
                            state           <= STATE_HALTED;
                        end
                    end

                    STATE_BURST_READ_TX_WAIT: begin
                        if (!burst_tx_busy) begin
                            burst_timeout <= 24'd0;
                            if (burst_count == 9'd0) begin
                                burst_tx_active <= 1'b0;
                                state           <= STATE_HALTED;
                            end else begin
                                dbg_mem_addr  <= {burst_addr[31:2], 2'b00};
                                dbg_mem_wstrb <= 4'b0000;
                                dbg_mem_valid <= 1'b1;
                                watchdog      <= 16'd0;
                                state         <= STATE_BURST_READ_MEM;
                            end
                        end else if (burst_timeout < 24'd12_000_000) begin
                            burst_timeout <= burst_timeout + 24'd1;
                        end else begin
                            burst_tx_active <= 1'b0;
                            state           <= STATE_HALTED;
                        end
                    end

                    // ---------------------------------------------------------
                    // Burst Write (N raw bytes + 6-byte ACK)
                    // ---------------------------------------------------------
                    STATE_BURST_WRITE_WAIT_RX: begin
                        if (burst_rx_done) begin
                            burst_timeout <= 24'd0;
                            dbg_mem_addr  <= {burst_addr[31:2], 2'b00};
                            dbg_mem_wdata <= {4{burst_rx_byte}};
                            dbg_mem_wstrb <= 4'b0001 << burst_addr[1:0];
                            dbg_mem_valid <= 1'b1;
                            watchdog      <= 16'd0;
                            state         <= STATE_BURST_WRITE_MEM;
                        end else if (burst_timeout < 24'd12_000_000) begin
                            burst_timeout <= burst_timeout + 24'd1;
                        end else begin
                            burst_rx_active <= 1'b0;
                            status_word     <= {flags_now, 8'hEE, burst_addr};
                            status_valid    <= 1'b1;
                            state           <= STATE_HALTED;
                        end
                    end

                    STATE_BURST_WRITE_MEM: begin
                        if (dbg_mem_ready || watchdog >= 16'd255) begin
                            dbg_mem_valid <= 1'b0;
                            dbg_mem_wstrb <= 4'b0000;
                            burst_addr    <= burst_addr + 32'd1;
                            burst_count   <= burst_count - 9'd1;
                            if (burst_count == 9'd1) begin
                                burst_rx_active <= 1'b0;
                                status_word     <= {flags_now, burst_len, burst_addr + 32'd1};
                                status_valid    <= 1'b1;
                                state           <= STATE_HALTED;
                            end else begin
                                state <= STATE_BURST_WRITE_WAIT_RX;
                            end
                        end else begin
                            watchdog <= watchdog + 16'd1;
                        end
                    end

                    // ---------------------------------------------------------
                    // CPU Reset Sequence
                    // ---------------------------------------------------------
                    STATE_RESET_WAIT_HALT: begin
                        if (cpu_halted) begin
                            dbg_halt_req  <= reset_keep_halted;
                            dbg_cpu_reset <= 1'b1;
                            state         <= STATE_RESET_PULSE;
                        end else if (watchdog < 16'd60000) begin
                            watchdog <= watchdog + 16'd1;
                        end else begin
                            dbg_halt_req  <= reset_keep_halted;
                            dbg_cpu_reset <= 1'b1;
                            state         <= STATE_RESET_PULSE;
                        end
                    end

                    STATE_RESET_PULSE: begin
                        status_word  <= {{3'b000, con_avail, 3'b000, reset_keep_halted}, CMD_RESET_CPU, dbg_pc_val};
                        status_valid <= 1'b1;
                        state        <= reset_keep_halted ? STATE_HALTED : STATE_RUNNING;
                    end

                    // ---------------------------------------------------------
                    // Detach: wait for 6-byte BYE! packet to finish on UART
                    // ---------------------------------------------------------
                    STATE_DETACH_WAIT: begin
                        if (tx_header_done) begin
                            dbg_halt_req  <= 1'b0;
                            dbg_exit_mode <= 1'b1;
                            state         <= STATE_RUNNING;
                        end else if (watchdog < 16'd60000) begin
                            watchdog <= watchdog + 16'd1;
                        end else begin
                            dbg_halt_req  <= 1'b0;
                            dbg_exit_mode <= 1'b1;
                            state         <= STATE_RUNNING;
                        end
                    end

                    // ---------------------------------------------------------
                    // Console TX FIFO Drain (up to 4 bytes per CMD_CONSOLE_IO)
                    // ---------------------------------------------------------
                    STATE_CON_READ: begin
                        case (con_step)
                            2'd0: begin
                                if (con_avail && (con_pop_idx < 3'd4)) begin
                                    con_pop  <= 1'b1;
                                    con_step <= 2'd1;
                                end else begin
                                    status_word  <= {flags_now, {5'd0, con_pop_idx}, con_pack};
                                    status_valid <= 1'b1;
                                    state        <= con_ret_state;
                                end
                            end
                            2'd1: begin
                                // Wait for con_pop to advance FIFO and latch con_rdata
                                con_step <= 2'd2;
                            end
                            2'd2: begin
                                case (con_pop_idx)
                                    3'd0: con_pack[31:24] <= con_rdata;
                                    3'd1: con_pack[23:16] <= con_rdata;
                                    3'd2: con_pack[15:8]  <= con_rdata;
                                    3'd3: con_pack[7:0]   <= con_rdata;
                                    default: ;
                                endcase
                                con_pop_idx <= con_pop_idx + 3'd1;
                                con_step    <= 2'd0;
                            end
                            default: con_step <= 2'd0;
                        endcase
                    end

                    default: state <= STATE_RUNNING;
                endcase
            end
        end
    end

endmodule
