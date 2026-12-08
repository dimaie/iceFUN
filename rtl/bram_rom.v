`timescale 1ns/1ps

// =============================================================================
// Module: bram_rom
// =============================================================================
// Synchronous 32-bit Read-Only Memory inferred into Lattice iCE40 Embedded
// Block RAM (EBR / SB_RAM40_4K).
//
// Capacity & Resource Mapping (default WORDS = 2048):
//   - 2048 x 32-bit words = 8,192 bytes (8 KiB) = 65,536 bits.
//   - Each iCE40 EBR holds 4,096 bits (e.g., 256 x 16 or 512 x 8), so this
//     ROM maps cleanly onto 16 EBR blocks (out of 32 available on iCE40-HX8K).
//
// Synthesis Rules for EBR Inference:
//   - `rdata` MUST be updated synchronously on `posedge clk` (1-cycle latency).
//   - Do NOT add an asynchronous reset (`negedge rst_n`) on `rdata` or `mem`,
//     otherwise Yosys cannot map the array to hard EBR primitives and would
//     fall back to thousands of LUTs.
//   - `$readmemh` initializes the EBR contents directly inside the FPGA
//     bitstream at synthesis time (and in simulation).
// =============================================================================

module bram_rom #(
    parameter ROM_FILE = "build/monitor.hex", // Hex file (one 32-bit word per line)
    parameter integer WORDS = 2048            // Depth in 32-bit words (8 KiB default)
) (
    input  wire        clk,   // System clock
    input  wire        en,    // Synchronous read enable (active-high)
    input  wire [10:0] addr,  // Word address (mem_addr[12:2]; 2^11 = 2048 words)
    output reg  [31:0] rdata  // Registered 32-bit read data (valid 1 cycle after `en`)
);
    // 2048 x 32-bit ROM array
    reg [31:0] mem [0:WORDS-1];

    // Preload firmware image into EBR initialization bits / simulation memory
    initial begin
        $readmemh(ROM_FILE, mem);
    end

    // Synchronous read port (1-cycle latency)
    always @(posedge clk) begin
        if (en) begin
            rdata <= mem[addr];
        end
    end

endmodule
