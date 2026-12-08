`timescale 1ns/1ps

// =============================================================================
// Testbench: tb_rv32i
// =============================================================================
// Self-checking RV32I instruction-set verification testbench.
//
// How It Works:
//   1. Generates a 12 MHz clock (`#41.667` ns half-period -> 83.334 ns period).
//   2. Instantiates the full SoC (`icefun_rv32i_top`) preloaded with the
//      assembled `build/isa_test.hex` self-test program (from `fw/tests/isa_test.S`).
//      `POR_BITS` is overridden from 16 to 4 so power-on reset finishes in 16
//      clock cycles (~1.33 us) instead of 65,536 cycles.
//   3. Ties idle external inputs HIGH (`uart_rx = 1` idle mark; `key1..key4 = 1`
//      unpressed active-low buttons).
//   4. Snoops the DUT's internal `led_reg` MMIO register (0x1000_0010) on every
//      rising clock edge via Verilog hierarchical reference (`dut.led_reg`):
//        - `32'hCAFE_BABE` -> all RV32I ISA tests passed ($finish).
//        - `32'hDEAD_xxxx` -> test number `xxxx` failed ($fatal).
//        - 10,000-cycle watchdog prevents hanging if the CPU stalls.
// =============================================================================

module tb_rv32i;
    // 12 MHz clock generator (1 / (2 * 41.667 ns) ~= 12.000 MHz)
    reg clk = 1'b0;
    always #41.667 clk = ~clk; // 12 MHz

    // DUT output observation wires
    wire uart_tx;
    wire led1, led2, led3, led4, led5, led6, led7, led8;
    wire lcol1, lcol2, lcol3, lcol4;
    wire spkp, spkm;
    wire red, green, blue;

    // Instantiate SoC with ISA self-test ROM and shortened simulation POR
    icefun_rv32i_top #(
        .ROM_FILE ("build/isa_test.hex"),
        .POR_BITS (4)
    ) dut (
        .clk12MHz (clk),
        .uart_tx  (uart_tx),
        .uart_rx  (1'b1),
        .led1 (led1), .led2 (led2), .led3 (led3), .led4 (led4),
        .led5 (led5), .led6 (led6), .led7 (led7), .led8 (led8),
        .lcol1 (lcol1), .lcol2 (lcol2), .lcol3 (lcol3), .lcol4 (lcol4),
        .key1 (1'b1), .key2 (1'b1), .key3 (1'b1), .key4 (1'b1),
        .spkp (spkp), .spkm (spkm),
        .red  (red),  .green (green), .blue (blue)
    );

    // Cycle-by-cycle status monitor with 10,000-cycle timeout watchdog
    integer cycles;
    initial begin
        for (cycles = 0; cycles < 10000; cycles = cycles + 1) begin
            @(posedge clk);
            if (dut.led_reg === 32'hCAFE_BABE) begin
                $display("ISA TEST PASSED (0xCAFEBABE) at cycle %0d", cycles);
                $finish;
            end
            if ((dut.led_reg & 32'hFFFF_0000) === 32'hDEAD_0000) begin
                $display("ISA TEST FAILED with code 0x%08x at cycle %0d", dut.led_reg, cycles);
                $fatal(1);
            end
        end
        $display("ISA TEST TIMED OUT! led_reg=0x%08x pc=0x%08x", dut.led_reg, dut.u_cpu.pc);
        $fatal(1);
    end
endmodule
