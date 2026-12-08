`timescale 1ns/1ps

// =============================================================================
// Module: bram_ram
// =============================================================================
// Synchronous 32-bit RAM with per-byte write strobes (`wstrb`), tailored for
// Lattice iCE40 Embedded Block RAM (EBR / SB_RAM40_4K) inference.
//
// Capacity & SoC Usage (default WORDS = 1024):
//   - 1024 x 32-bit words = 4,096 bytes (4 KiB):
//       * 3 KiB (0x2000 - 0x2BFF): User RAM for `load`, `ww`, `g`
//       * 1 KiB (0x2C00 - 0x2FFF): Monitor firmware .data/.bss & stack
//   - Maps to 8 iCE40 EBR blocks (2 EBRs per 1024 x 8-bit byte lane).
//
// Why Four Separate 8-bit Arrays (`mem0`..`mem3`)?
//   RV32I supports byte (`SB`), halfword (`SH`), and word (`SW`) writes via
//   4-bit byte enables (`wstrb[3:0]`). Splitting the 32-bit word into four
//   independent 8-bit arrays lets Yosys infer clean byte-writeable EBRs
//   without synthesizing read-modify-write logic or failing EBR inference.
//
// Little-Endian Byte-Lane Mapping:
//   - `mem0` (`wstrb[0]`): bits [7:0]   (byte offset 0)
//   - `mem1` (`wstrb[1]`): bits [15:8]  (byte offset 1)
//   - `mem2` (`wstrb[2]`): bits [23:16] (byte offset 2)
//   - `mem3` (`wstrb[3]`): bits [31:24] (byte offset 3)
//
// Note: No async reset on `mem*` or `rdata` (required for iCE40 EBR inference).
// =============================================================================

module bram_ram #(
    parameter integer WORDS = 1024 // Depth in 32-bit words (4 KiB default)
) (
    input  wire        clk,    // System clock
    input  wire        en,     // Synchronous access enable (active-high)
    input  wire [9:0]  addr,   // Word address (mem_addr[11:2]; 2^10 = 1024 words)
    input  wire [3:0]  wstrb,  // Byte write enables: 4'b0000 = read, bit i writes byte i
    input  wire [31:0] wdata,  // 32-bit write data (lane-replicated by CPU for SB/SH)
    output reg  [31:0] rdata   // Registered 32-bit read data (valid 1 cycle after `en`)
);
    // Four independent byte-lane memory banks
    reg [7:0] mem0 [0:WORDS-1];
    reg [7:0] mem1 [0:WORDS-1];
    reg [7:0] mem2 [0:WORDS-1];
    reg [7:0] mem3 [0:WORDS-1];

    // Zero-initialize RAM in simulation and FPGA EBR init bits
    integer i;
    initial begin
        for (i = 0; i < WORDS; i = i + 1) begin
            mem0[i] = 8'd0;
            mem1[i] = 8'd0;
            mem2[i] = 8'd0;
            mem3[i] = 8'd0;
        end
    end

    // Synchronous read/write port (NBA semantics yield read-before-write if
    // both occur simultaneously; CPU only reads or writes in a given bus cycle)
    always @(posedge clk) begin
        if (en) begin
            if (wstrb[0]) mem0[addr] <= wdata[7:0];
            if (wstrb[1]) mem1[addr] <= wdata[15:8];
            if (wstrb[2]) mem2[addr] <= wdata[23:16];
            if (wstrb[3]) mem3[addr] <= wdata[31:24];
            rdata[7:0]   <= mem0[addr];
            rdata[15:8]  <= mem1[addr];
            rdata[23:16] <= mem2[addr];
            rdata[31:24] <= mem3[addr];
        end
    end

endmodule
