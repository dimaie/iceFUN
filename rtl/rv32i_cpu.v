`timescale 1ns/1ps

// =============================================================================
// Module: rv32i_cpu
// =============================================================================
// A compact, unpipelined, multi-cycle RISC-V RV32I base integer soft-core
// designed specifically for Lattice iCE40 FPGAs (e.g., iCE40-HX8K on iceFUN).
//
// Architectural Overview:
//   - ISA          : RV32I (32-bit base integer instruction set, little-endian).
//                    No M/A/F/C extensions, no privileged CSRs or traps;
//                    ECALL/EBREAK perform a warm restart to PC = 0x0000_0000.
//   - Bus Model    : Von Neumann (single unified instruction + data memory bus)
//                    with a simple valid/ready handshake and 4-bit byte-write
//                    strobes (`mem_wstrb`). Addresses driven onto `mem_addr`
//                    are always 4-byte word-aligned (`addr[1:0] == 2'b00`).
//   - Register File: Dual mirrored 32x32-bit synchronous banks (`regs_a` and
//                    `regs_b`) so Yosys infers two iCE40 Embedded Block RAMs
//                    (EBR / SB_RAM40_4K) instead of ~1,024 LUTs/flip-flops.
//
// Multi-Cycle FSM & Exact Timing (with 1-cycle synchronous BRAM/MMIO bus):
//
//     +---> [ S_FETCH_ADDR ]  (1 cycle)  Drive PC on mem_addr, mem_valid=1
//     |            |                     (Previous instr reg_we commits here!)
//     |            v
//     |     [ S_FETCH_WAIT ]  (2 cycles) Cycle 1: bus latches BRAM & mem_ready=1
//     |            |                     Cycle 2: CPU captures instr, valid=0
//     |            v
//     |     [   S_DECODE   ]  (1 cycle)  Wait 1 cycle for synchronous EBR reg
//     |            |                     file read: rs1_raw/rs2_raw become valid
//     |            v
//     |     [    S_EXEC    ]  (1 cycle)  Compute ALU/branch/jump/LUI/AUIPC, OR
//     |       |          |               launch LOAD/STORE bus transaction
//     |  (non-mem)    (LOAD/STORE)
//     |       |          v
//     |       |    [  S_MEM_WAIT  ] (2 cycles) Wait for mem_ready, latch LOAD
//     |       |          |                     data / complete STORE, PC += 4
//     +-------+----------+
//
//   Total Cycles Per Instruction (CPI) with 1-cycle synchronous memory:
//     - ALU, LUI, AUIPC, JAL, JALR, BRANCH, FENCE, SYSTEM : 5 cycles
//     - LOAD (LB/LH/LW/LBU/LHU) and STORE (SB/SH/SW)      : 7 cycles
//   At 12 MHz, this yields roughly 1.7 to 2.4 MIPS while fitting comfortably
//   in minimal iCE40 logic and block RAM.
// =============================================================================

module rv32i_cpu (
    input  wire        clk,        // System clock (12 MHz on iceFUN)
    input  wire        rst_n,      // Active-low reset (synchronized externally)

    // Unified Instruction/Data Memory Bus (valid/ready handshake)
    output reg         mem_valid,  // Asserted HIGH while a bus transfer is active
    input  wire        mem_ready,  // Slave asserts HIGH for 1 cycle when complete
    output reg  [31:0] mem_addr,   // Word-aligned byte address (addr[1:0] == 2'b00)
    output reg  [31:0] mem_wdata,  // Write data (lane-replicated for SB/SH)
    output reg  [3:0]  mem_wstrb,  // Byte write enables: 4'b0000 = Read, else Write
    input  wire [31:0] mem_rdata,  // Read data returned by memory/MMIO on mem_ready

    // Hardware Debug Interface (non-intrusive when dbg_halt_req=0)
    input  wire        dbg_halt_req,    // Hold/enter S_HALTED at instruction boundary
    input  wire        dbg_step_pulse,  // 1-cycle pulse while halted to step 1 instr
    input  wire        dbg_bp_match,    // Combinational HW breakpoint match at S_FETCH_ADDR
    input  wire        dbg_ebreak_halt, // 1 = EBREAK halts in place instead of warm reset
    input  wire        dbg_set_pc,      // 1-cycle pulse to force PC while halted
    input  wire [31:0] dbg_pc_val,      // Target PC for dbg_set_pc or dbg_cpu_reset
    input  wire [4:0]  dbg_reg_addr,    // Register file tap index (0..31) while halted
    input  wire        dbg_reg_wr,      // 1-cycle write pulse to register file while halted
    input  wire [31:0] dbg_reg_wdata,   // Register value to write while halted
    input  wire        dbg_cpu_reset,   // 1-cycle reset pulse while halted
    output wire        cpu_halted,      // HIGH when FSM is in S_HALTED
    output wire        cpu_at_fetch,    // HIGH when FSM is in S_FETCH_ADDR
    output wire        cpu_ebreak_now,  // HIGH for 1 cycle when EBREAK halts in debug mode
    output wire [31:0] cpu_pc,          // Current PC
    output wire [31:0] cpu_instr,       // Current instruction register
    output wire [31:0] dbg_reg_rdata    // Synchronous read data from register tap
);
    // -------------------------------------------------------------------------
    // RV32I Major Opcodes (instr[6:0])
    // -------------------------------------------------------------------------
    // Every RV32I instruction is 32 bits wide; bits [6:0] determine the major
    // instruction group and immediate encoding format.
    localparam [6:0] OP_LUI    = 7'b0110111; // U-type: Load Upper Immediate (rd = imm_u)
    localparam [6:0] OP_AUIPC  = 7'b0010111; // U-type: Add Upper Imm to PC (rd = pc + imm_u)
    localparam [6:0] OP_JAL    = 7'b1101111; // J-type: Jump and Link (rd = pc+4, pc += imm_j)
    localparam [6:0] OP_JALR   = 7'b1100111; // I-type: Jump and Link Reg (rd = pc+4, pc = rs1+imm_i)
    localparam [6:0] OP_BRANCH = 7'b1100011; // B-type: Conditional branches (BEQ/BNE/BLT/BGE/BLTU/BGEU)
    localparam [6:0] OP_LOAD   = 7'b0000011; // I-type: Memory loads (LB/LH/LW/LBU/LHU)
    localparam [6:0] OP_STORE  = 7'b0100011; // S-type: Memory stores (SB/SH/SW)
    localparam [6:0] OP_ALUI   = 7'b0010011; // I-type: Register-Immediate ALU (ADDI, SLTI, XORI, ...)
    localparam [6:0] OP_ALU    = 7'b0110011; // R-type: Register-Register ALU (ADD, SUB, SLL, ...)
    localparam [6:0] OP_FENCE  = 7'b0001111; // I-type: Memory ordering fence (NOP on single in-order core)
    localparam [6:0] OP_SYSTEM = 7'b1110011; // I-type: ECALL/EBREAK (warm reset) & CSR (treated as NOP)

    // -------------------------------------------------------------------------
    // Control Unit FSM States
    // -------------------------------------------------------------------------
    localparam [2:0] S_FETCH_ADDR = 3'd0; // Drive PC onto bus & wait for any pending reg_we writeback
    localparam [2:0] S_FETCH_WAIT = 3'd1; // Hold mem_valid until mem_ready, then latch instr
    localparam [2:0] S_DECODE     = 3'd2; // 1-cycle stall so EBR register file outputs rs1_raw/rs2_raw
    localparam [2:0] S_EXEC       = 3'd3; // Execute instruction / initiate LOAD or STORE
    localparam [2:0] S_MEM_WAIT   = 3'd4; // Wait for LOAD/STORE mem_ready and retire instruction
    localparam [2:0] S_HALTED     = 3'd5; // Halted at instruction boundary for hardware debugger

    reg [2:0]  state;    // Current FSM state
    reg [31:0] pc;       // Program Counter (byte address of current instruction)
    reg [31:0] instr;    // Instruction Register (holds fetched 32-bit instruction)
    reg [1:0]  byte_off; // Saved eff_addr[1:0] during S_MEM_WAIT for LB/LBU/LH/LHU extraction

    // -------------------------------------------------------------------------
    // Dual Mirrored Register File (32 x 32-bit, EBR-friendly)
    // -------------------------------------------------------------------------
    // Why two identical register arrays (`regs_a` and `regs_b`)?
    //   RV32I requires reading TWO registers simultaneously (rs1 and rs2) in
    //   S_DECODE and writing ONE register (rd) on writeback. However, Lattice
    //   iCE40 Embedded Block RAMs (SB_RAM40_4K) only have ONE read port and ONE
    //   write port (simple dual-port, 1R1W).
    //
    //   By mirroring every write to both `regs_a` and `regs_b`, `regs_a` can
    //   service `rs1` while `regs_b` independently services `rs2`. Yosys
    //   synthesizes this pattern into two hardware EBRs, saving hundreds of
    //   LUTs and flip-flops.
    //
    // Note: The initial loop sets all registers (including x0..x31) to zero for
    // simulation and FPGA bitstream initialization.
    reg [31:0] regs_a [0:31];
    reg [31:0] regs_b [0:31];
    reg [31:0] rs1_raw;  // Registered read output from bank A (1-cycle synchronous read latency)
    reg [31:0] rs2_raw;  // Registered read output from bank B (1-cycle synchronous read latency)

    integer i;
    initial begin
        for (i = 0; i < 32; i = i + 1) begin
            regs_a[i] = 32'd0;
            regs_b[i] = 32'd0;
        end
    end

    // -------------------------------------------------------------------------
    // Instruction Field Decoding & Immediate Generation
    // -------------------------------------------------------------------------
    // RV32I Base Instruction Formats (bit 31 is always the immediate sign bit):
    //
    //   31        25 24   20 19   15 14  12 11        7 6       0
    //  +------------+-------+-------+------+-----------+---------+
    //  |   funct7   |  rs2  |  rs1  |funct3|    rd     | opcode  | R-type
    //  +------------+-------+-------+------+-----------+---------+
    //  |       imm[11:0]    |  rs1  |funct3|    rd     | opcode  | I-type
    //  +------------+-------+-------+------+-----------+---------+
    //  | imm[11:5]  |  rs2  |  rs1  |funct3| imm[4:0]  | opcode  | S-type
    //  +------------+-------+-------+------+-----------+---------+
    //  |12|imm[10:5]|  rs2  |  rs1  |funct3|imm[4:1]|11| opcode  | B-type
    //  +------------+-------+-------+------+-----------+---------+
    //  |              imm[31:12]           |    rd     | opcode  | U-type
    //  +-----------------------------------+-----------+---------+
    //  |20| imm[10:1]  |11|   imm[19:12]   |    rd     | opcode  | J-type
    //  +-----------------------------------+-----------+---------+
    //
    // Keeping rs1, rs2, rd, and bit 31 in fixed positions across formats lets
    // hardware decode register addresses and sign-extension in parallel!
    wire [6:0] opcode = instr[6:0];
    wire [4:0] rd     = instr[11:7];
    wire [2:0] funct3 = instr[14:12];
    wire [4:0] rs1    = instr[19:15];
    wire [4:0] rs2    = instr[24:20];
    wire [6:0] funct7 = instr[31:25];

    // Sign-extended 32-bit immediates:
    //   - B-type and J-type encode even byte offsets, so bit 0 is implicitly 1'b0.
    //   - U-type places the 20-bit immediate in [31:12] with 12 zeroed LSBs.
    wire [31:0] imm_i = {{20{instr[31]}}, instr[31:20]};
    wire [31:0] imm_s = {{20{instr[31]}}, instr[31:25], instr[11:7]};
    wire [31:0] imm_b = {{19{instr[31]}}, instr[31], instr[7], instr[30:25], instr[11:8], 1'b0};
    wire [31:0] imm_u = {instr[31:12], 12'b0};
    wire [31:0] imm_j = {{11{instr[31]}}, instr[31], instr[19:12], instr[20], instr[30:21], 1'b0};

    // Enforce RISC-V x0 hardwired-zero invariant on reads: even if EBR slot 0
    // is read, x0 always evaluates to 0 (writes to rd==0 are also suppressed).
    wire [31:0] rs1_val = (rs1 == 5'd0) ? 32'd0 : rs1_raw;
    wire [31:0] rs2_val = (rs2 == 5'd0) ? 32'd0 : rs2_raw;

    // -------------------------------------------------------------------------
    // ALU & Barrel Shifter
    // -------------------------------------------------------------------------
    // Both R-type (OP_ALU) and I-type (OP_ALUI) share the same ALU and funct3
    // encoding:
    //   - `alu_op2` selects `rs2_val` for R-type or `imm_i` for I-type.
    //   - `shamt` (shift amount, 0..31) comes from `rs2_val[4:0]` or `instr[24:20]`.
    //   - `sub_or_sra` checks `funct7[5]` (instr[30]) ONLY when the instruction
    //     is R-type (to distinguish SUB from ADD, and SRA from SRL) OR when it
    //     is a right-shift immediate (`funct3 == 3'b101`, SRAI vs SRLI). Note
    //     that ADDI has no "SUBI" variant, so bit 30 of ADDI is part of `imm_i`
    //     and must NOT trigger subtraction!
    wire        is_alu_reg = (opcode == OP_ALU);
    wire [31:0] alu_op2    = is_alu_reg ? rs2_val : imm_i;
    wire [4:0]  shamt      = is_alu_reg ? rs2_val[4:0] : instr[24:20];
    wire        sub_or_sra = (is_alu_reg || (funct3 == 3'b101)) ? funct7[5] : 1'b0;

    // Verilog `>>>` only performs an arithmetic (sign-preserving) shift when
    // the left operand is signed AND the assignment context is signed.
    wire signed [31:0] sra_res = $signed(rs1_val) >>> shamt;

    reg [31:0] alu_res;
    always @(*) begin
        case (funct3)
            3'b000: alu_res = (is_alu_reg && sub_or_sra) ? (rs1_val - alu_op2) : (rs1_val + alu_op2); // ADD / SUB / ADDI
            3'b001: alu_res = rs1_val << shamt;                                                       // SLL / SLLI
            3'b010: alu_res = ($signed(rs1_val) < $signed(alu_op2)) ? 32'd1 : 32'd0;                  // SLT / SLTI (signed)
            3'b011: alu_res = (rs1_val < alu_op2) ? 32'd1 : 32'd0;                                    // SLTU / SLTIU (unsigned)
            3'b100: alu_res = rs1_val ^ alu_op2;                                                      // XOR / XORI
            3'b101: alu_res = sub_or_sra ? sra_res : (rs1_val >> shamt);                              // SRL/SRA / SRLI/SRAI
            3'b110: alu_res = rs1_val | alu_op2;                                                      // OR / ORI
            3'b111: alu_res = rs1_val & alu_op2;                                                      // AND / ANDI
            default: alu_res = 32'd0;
        endcase
    end

    // -------------------------------------------------------------------------
    // Branch Comparator (OP_BRANCH)
    // -------------------------------------------------------------------------
    // Evaluates all six RV32I conditional branch comparisons between rs1 and rs2.
    reg branch_taken;
    always @(*) begin
        case (funct3)
            3'b000: branch_taken = (rs1_val == rs2_val);                   // BEQ
            3'b001: branch_taken = (rs1_val != rs2_val);                   // BNE
            3'b100: branch_taken = ($signed(rs1_val) <  $signed(rs2_val)); // BLT  (signed)
            3'b101: branch_taken = ($signed(rs1_val) >= $signed(rs2_val)); // BGE  (signed)
            3'b110: branch_taken = (rs1_val <  rs2_val);                   // BLTU (unsigned)
            3'b111: branch_taken = (rs1_val >= rs2_val);                   // BGEU (unsigned)
            default: branch_taken = 1'b0;
        endcase
    end

    // -------------------------------------------------------------------------
    // Effective Load/Store Address & Sub-Word Load Extraction
    // -------------------------------------------------------------------------
    // Loads are I-type (`rs1 + imm_i`), while stores are S-type (`rs1 + imm_s`).
    wire [31:0] eff_addr = rs1_val + ((opcode == OP_STORE) ? imm_s : imm_i);

    // Memory always returns a full 32-bit little-endian word from
    // {eff_addr[31:2], 2'b00}. During S_MEM_WAIT, `byte_off` (the saved
    // eff_addr[1:0]) selects the addressed byte or halfword lane, which is then
    // sign-extended (LB/LH) or zero-extended (LBU/LHU) to 32 bits.
    // (Note: Unaligned halfword/word accesses do not trap; LH/LHU use bit 1
    // of byte_off to select the lower [15:0] or upper [31:16] halfword.)
    reg [31:0] load_data;
    wire [7:0] load_byte =
        (byte_off == 2'd0) ? mem_rdata[7:0]   :
        (byte_off == 2'd1) ? mem_rdata[15:8]  :
        (byte_off == 2'd2) ? mem_rdata[23:16] : mem_rdata[31:24];
    wire [15:0] load_half = byte_off[1] ? mem_rdata[31:16] : mem_rdata[15:0];

    always @(*) begin
        case (funct3)
            3'b000: load_data = {{24{load_byte[7]}}, load_byte};   // LB  (signed 8-bit)
            3'b001: load_data = {{16{load_half[15]}}, load_half};  // LH  (signed 16-bit)
            3'b010: load_data = mem_rdata;                         // LW  (32-bit word)
            3'b100: load_data = {24'd0, load_byte};                // LBU (unsigned 8-bit)
            3'b101: load_data = {16'd0, load_half};                // LHU (unsigned 16-bit)
            default: load_data = mem_rdata;
        endcase
    end

    // -------------------------------------------------------------------------
    // Synchronous Register File Read / Write Port Logic
    // -------------------------------------------------------------------------
    // Intentionally has NO asynchronous reset (`rst_n`) so synthesis maps
    // `regs_a` and `regs_b` to Lattice iCE40 EBR blocks (SB_RAM40_4K).
    //
    // Pipeline overlap of register writeback:
    //   When an instruction finishes in S_EXEC or S_MEM_WAIT, the FSM asserts
    //   `reg_we <= 1'b1` and sets `reg_wdata`, transitioning to S_FETCH_ADDR.
    //   During S_FETCH_ADDR, `instr` (and therefore `rd`) still holds the
    //   retiring instruction! On the clock edge leaving S_FETCH_ADDR, this
    //   block writes `reg_wdata` into `regs_a[rd]` and `regs_b[rd]` (unless
    //   rd == x0). Because `S_FETCH_WAIT` and `S_DECODE` follow before the next
    //   instruction reaches `S_EXEC`, the new register value is safely in EBR
    //   before the next instruction reads its operands in `S_DECODE`.
    reg        reg_we;
    reg [31:0] reg_wdata;

    // Debug tap mux (preserves 1R1W EBR inference with zero extra ports)
    wire        cpu_is_halted = (state == S_HALTED);
    wire [4:0]  rf_raddr_a    = cpu_is_halted ? dbg_reg_addr : rs1;
    wire        rf_we         = cpu_is_halted ? (dbg_reg_wr && (dbg_reg_addr != 5'd0))
                                              : (reg_we && (rd != 5'd0));
    wire [4:0]  rf_waddr      = cpu_is_halted ? dbg_reg_addr : rd;
    wire [31:0] rf_wdata      = cpu_is_halted ? dbg_reg_wdata : reg_wdata;

    assign cpu_halted     = cpu_is_halted;
    assign cpu_at_fetch   = (state == S_FETCH_ADDR);
    assign cpu_ebreak_now = (state == S_EXEC) && (opcode == OP_SYSTEM) && (funct3 == 3'b000) && instr[20] && dbg_ebreak_halt;
    assign cpu_pc         = pc;
    assign cpu_instr      = instr;
    assign dbg_reg_rdata  = (dbg_reg_addr == 5'd0) ? 32'd0 : rs1_raw;

    always @(posedge clk) begin
        if (rf_we) begin
            regs_a[rf_waddr] <= rf_wdata;
            regs_b[rf_waddr] <= rf_wdata;
        end
        rs1_raw <= regs_a[rf_raddr_a];
        rs2_raw <= regs_b[rs2];
    end

    // -------------------------------------------------------------------------
    // Main Control FSM
    // -------------------------------------------------------------------------
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            state     <= S_FETCH_ADDR;
            pc        <= 32'h0000_0000;
            instr     <= 32'h0000_0013; // NOP (ADDI x0, x0, 0) ensures safe idle decode fields
            byte_off  <= 2'd0;
            mem_valid <= 1'b0;
            mem_addr  <= 32'd0;
            mem_wdata <= 32'd0;
            mem_wstrb <= 4'b0000;
            reg_we    <= 1'b0;
            reg_wdata <= 32'd0;
        end else begin
            // Default: `reg_we` is a single-cycle pulse set only when an
            // instruction retires with a destination register result.
            reg_we <= 1'b0;

            case (state)
                // -------------------------------------------------------------
                // S_FETCH_ADDR: Launch instruction fetch at PC
                // (Also the cycle during which the prior instruction's reg_we
                // is active and committed to EBR at the end of this cycle.)
                // -------------------------------------------------------------
                S_FETCH_ADDR: begin
                    if (dbg_halt_req || dbg_bp_match) begin
                        mem_valid <= 1'b0;
                        mem_wstrb <= 4'b0000;
                        state     <= S_HALTED;
                    end else begin
                        mem_valid <= 1'b1;
                        mem_addr  <= pc;
                        mem_wstrb <= 4'b0000; // Read transaction
                        mem_wdata <= 32'd0;
                        state     <= S_FETCH_WAIT;
                    end
                end

                // -------------------------------------------------------------
                // S_FETCH_WAIT: Wait for memory/bus ready, then latch instr
                // -------------------------------------------------------------
                S_FETCH_WAIT: begin
                    if (mem_ready) begin
                        instr     <= mem_rdata;
                        mem_valid <= 1'b0;
                        state     <= S_DECODE;
                    end
                end

                // -------------------------------------------------------------
                // S_DECODE: Wait 1 cycle for synchronous EBR register reads
                // (`instr` became stable on the posedge entering S_DECODE, so
                // `rs1_raw` and `rs2_raw` are latched on the posedge leaving
                // S_DECODE and are ready for combinational logic in S_EXEC.)
                // -------------------------------------------------------------
                S_DECODE: begin
                    // rs1_raw and rs2_raw are latched on this posedge
                    state <= S_EXEC;
                end

                // -------------------------------------------------------------
                // S_EXEC: Decode opcode and execute or start memory transaction
                // -------------------------------------------------------------
                S_EXEC: begin
                    case (opcode)
                        OP_LUI: begin
                            // Load Upper Immediate: rd = {imm[31:12], 12'b0}
                            reg_we    <= 1'b1;
                            reg_wdata <= imm_u;
                            pc        <= pc + 32'd4;
                            state     <= S_FETCH_ADDR;
                        end

                        OP_AUIPC: begin
                            // Add Upper Immediate to PC: rd = pc + {imm[31:12], 12'b0}
                            reg_we    <= 1'b1;
                            reg_wdata <= pc + imm_u;
                            pc        <= pc + 32'd4;
                            state     <= S_FETCH_ADDR;
                        end

                        OP_JAL: begin
                            // Jump and Link: save return address (pc+4), jump to pc + imm_j
                            reg_we    <= 1'b1;
                            reg_wdata <= pc + 32'd4;
                            pc        <= pc + imm_j;
                            state     <= S_FETCH_ADDR;
                        end

                        OP_JALR: begin
                            // Jump and Link Register: save return address (pc+4),
                            // jump to (rs1 + imm_i) with LSB cleared per RV32I spec.
                            reg_we    <= 1'b1;
                            reg_wdata <= pc + 32'd4;
                            pc        <= (rs1_val + imm_i) & 32'hFFFF_FFFE;
                            state     <= S_FETCH_ADDR;
                        end

                        OP_BRANCH: begin
                            // Conditional branch: no register writeback; update PC
                            pc    <= branch_taken ? (pc + imm_b) : (pc + 32'd4);
                            state <= S_FETCH_ADDR;
                        end

                        OP_ALUI, OP_ALU: begin
                            // Register-Immediate or Register-Register ALU operation
                            reg_we    <= 1'b1;
                            reg_wdata <= alu_res;
                            pc        <= pc + 32'd4;
                            state     <= S_FETCH_ADDR;
                        end

                        OP_LOAD: begin
                            // Initiate word-aligned bus read; save byte offset for
                            // sub-word lane extraction when data returns in S_MEM_WAIT.
                            mem_valid <= 1'b1;
                            mem_addr  <= {eff_addr[31:2], 2'b00};
                            mem_wstrb <= 4'b0000;
                            byte_off  <= eff_addr[1:0];
                            state     <= S_MEM_WAIT;
                        end

                        OP_STORE: begin
                            // Initiate word-aligned bus write using byte-lane
                            // replication + `mem_wstrb` byte-enable masking:
                            //   - SB: replicate low byte across all 4 lanes, enable 1 lane
                            //   - SH: replicate low halfword across both halves, enable 2 lanes
                            //   - SW: drive full 32-bit word, enable all 4 lanes
                            // Replicating data eliminates a 32-bit write barrel shifter.
                            mem_valid <= 1'b1;
                            mem_addr  <= {eff_addr[31:2], 2'b00};
                            byte_off  <= eff_addr[1:0];
                            case (funct3)
                                3'b000: begin // SB
                                    mem_wdata <= {4{rs2_val[7:0]}};
                                    mem_wstrb <= 4'b0001 << eff_addr[1:0];
                                end
                                3'b001: begin // SH
                                    mem_wdata <= {2{rs2_val[15:0]}};
                                    mem_wstrb <= eff_addr[1] ? 4'b1100 : 4'b0011;
                                end
                                // -------------------------------------------------------------
                // S_HALTED: Frozen at instruction boundary for hardware debugger
                // -------------------------------------------------------------
                S_HALTED: begin
                    mem_valid <= 1'b0;
                    mem_wstrb <= 4'b0000;
                    if (dbg_cpu_reset) begin
                        pc    <= {dbg_pc_val[31:2], 2'b00};
                        instr <= 32'h0000_0013; // NOP
                        if (!dbg_halt_req)
                            state <= S_FETCH_ADDR;
                    end else if (dbg_set_pc) begin
                        pc <= {dbg_pc_val[31:2], 2'b00};
                    end else if (dbg_step_pulse || !dbg_halt_req) begin
                        // Jump directly to S_FETCH_WAIT so stepping/resuming off a HW BP
                        // executes the current instruction once before re-checking dbg_bp_match.
                        mem_valid <= 1'b1;
                        mem_addr  <= pc;
                        mem_wstrb <= 4'b0000;
                        mem_wdata <= 32'd0;
                        state     <= S_FETCH_WAIT;
                    end
                end

                default: begin // SW
                                    mem_wdata <= rs2_val;
                                    mem_wstrb <= 4'b1111;
                                end
                            endcase
                            state <= S_MEM_WAIT;
                        end

                        OP_FENCE: begin
                            // Single in-order uncached core: FENCE has no effect
                            pc    <= pc + 32'd4;
                            state <= S_FETCH_ADDR;
                        end

                        OP_SYSTEM: begin
                            if (funct3 == 3'b000) begin
                                if (instr[20] && dbg_ebreak_halt) begin
                                    // EBREAK in debug mode -> halt in place at EBREAK PC
                                    pc    <= pc;
                                    state <= S_HALTED;
                                end else begin
                                    // ECALL / EBREAK (non-debug) -> warm restart to monitor ROM entry
                                    pc    <= 32'h0000_0000;
                                    state <= S_FETCH_ADDR;
                                end
                            end else begin
                                // CSR instructions are not implemented; advance as NOP
                                pc    <= pc + 32'd4;
                                state <= S_FETCH_ADDR;
                            end
                        end

                        // -------------------------------------------------------------
                // S_HALTED: Frozen at instruction boundary for hardware debugger
                // -------------------------------------------------------------
                S_HALTED: begin
                    mem_valid <= 1'b0;
                    mem_wstrb <= 4'b0000;
                    if (dbg_cpu_reset) begin
                        pc    <= {dbg_pc_val[31:2], 2'b00};
                        instr <= 32'h0000_0013; // NOP
                        if (!dbg_halt_req)
                            state <= S_FETCH_ADDR;
                    end else if (dbg_set_pc) begin
                        pc <= {dbg_pc_val[31:2], 2'b00};
                    end else if (dbg_step_pulse || !dbg_halt_req) begin
                        // Jump directly to S_FETCH_WAIT so stepping/resuming off a HW BP
                        // executes the current instruction once before re-checking dbg_bp_match.
                        mem_valid <= 1'b1;
                        mem_addr  <= pc;
                        mem_wstrb <= 4'b0000;
                        mem_wdata <= 32'd0;
                        state     <= S_FETCH_WAIT;
                    end
                end

                default: begin
                            // Illegal/unimplemented opcode: skip gracefully
                            pc    <= pc + 32'd4;
                            state <= S_FETCH_ADDR;
                        end
                    endcase
                end

                // -------------------------------------------------------------
                // S_MEM_WAIT: Complete LOAD/STORE transfer and advance PC
                // -------------------------------------------------------------
                S_MEM_WAIT: begin
                    if (mem_ready) begin
                        if (opcode == OP_LOAD) begin
                            reg_we    <= 1'b1;
                            reg_wdata <= load_data;
                        end
                        mem_valid <= 1'b0;
                        mem_wstrb <= 4'b0000;
                        pc        <= pc + 32'd4;
                        state     <= S_FETCH_ADDR;
                    end
                end

                // -------------------------------------------------------------
                // S_HALTED: Frozen at instruction boundary for hardware debugger
                // -------------------------------------------------------------
                S_HALTED: begin
                    mem_valid <= 1'b0;
                    mem_wstrb <= 4'b0000;
                    if (dbg_cpu_reset) begin
                        pc    <= {dbg_pc_val[31:2], 2'b00};
                        instr <= 32'h0000_0013; // NOP
                        if (!dbg_halt_req)
                            state <= S_FETCH_ADDR;
                    end else if (dbg_set_pc) begin
                        pc <= {dbg_pc_val[31:2], 2'b00};
                    end else if (dbg_step_pulse || !dbg_halt_req) begin
                        // Jump directly to S_FETCH_WAIT so stepping/resuming off a HW BP
                        // executes the current instruction once before re-checking dbg_bp_match.
                        mem_valid <= 1'b1;
                        mem_addr  <= pc;
                        mem_wstrb <= 4'b0000;
                        mem_wdata <= 32'd0;
                        state     <= S_FETCH_WAIT;
                    end
                end

                default: begin
                    state <= S_FETCH_ADDR;
                end
            endcase
        end
    end

endmodule
