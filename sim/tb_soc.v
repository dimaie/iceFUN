`timescale 1ns/1ps

// =============================================================================
// Testbench: tb_soc
// =============================================================================
// Full-system integration testbench verifying the SoC running the interactive
// C serial monitor firmware (`build/monitor.hex`) over bit-banged 115200 8N1 UART.
//
// Test Sequence:
//   1. Wait for the monitor's initial `"rv32> "` prompt after boot banner.
//   2. Send `"info"` and verify `"RV32"` (from SYS_INFO MMIO 0x1000_0028) is printed.
//   3. Exercise RAM read/write via `"ww 2000 deadbeef"` and `"rw 2000"`.
//   4. Exercise LED matrix MMIO via `"led a5a55a5a"` and check `dut.led_reg`.
//   5. Stress-test the UART 16-byte RX FIFO using `"load"` followed by 5 Intel
//      HEX records pasted back-to-back with ZERO inter-line delay, loading a
//      small 40-byte RV32I routine at 0x2000:
//        0x2000: li a0, 0      (00000513)
//        0x2004..0x201C: 7x nop (00000013)
//        0x2020: li a0, 0x42   (04200513)
//        0x2024: ret           (00008067)
//   6. Execute `"g 2000"` and confirm `"Returned 0x00000042"` is printed.
// =============================================================================

module tb_soc;
    // Exact 115200-baud bit period in nanoseconds (~8680.56 ns)
    localparam real BIT_NS = 1000000000.0 / 115200.0;

    // 12 MHz system clock
    reg clk = 1'b0;
    always #41.667 clk = ~clk; // 12 MHz

    wire uart_tx;
    reg  uart_rx = 1'b1; // UART RX idles HIGH

    wire led1, led2, led3, led4, led5, led6, led7, led8;
    wire lcol1, lcol2, lcol3, lcol4;
    wire spkp, spkm;
    wire red, green, blue;

    // Instantiate SoC with monitor firmware ROM and shortened 16-cycle POR
    icefun_rv32i_top #(
        .ROM_FILE ("build/monitor.hex"),
        .POR_BITS (4)
    ) dut (
        .clk12MHz (clk),
        .uart_tx  (uart_tx),
        .uart_rx  (uart_rx),
        .led1 (led1), .led2 (led2), .led3 (led3), .led4 (led4),
        .led5 (led5), .led6 (led6), .led7 (led7), .led8 (led8),
        .lcol1 (lcol1), .lcol2 (lcol2), .lcol3 (lcol3), .lcol4 (lcol4),
        .key1 (1'b1), .key2 (1'b1), .key3 (1'b1), .key4 (1'b1),
        .spkp (spkp), .spkm (spkm),
        .red  (red),  .green (green), .blue (blue)
    );

    // -------------------------------------------------------------------------
    // Sliding 256-Byte Capture Buffer & Substring Helper
    // -------------------------------------------------------------------------
    // Every character received from `dut.uart_tx` shifts into the LSB end of
    // `rx_buf`, allowing easy suffix checks (e.g. `"rv32> "`) and substring search.
    reg [8*256-1:0] rx_buf = {256{8'h20}};
    event rx_char_ev; // Triggered whenever a complete UART byte is captured

    task clear_rx_buf;
        begin
            rx_buf = {256{8'h20}};
        end
    endtask

    // Searches `rx_buf` for an ASCII substring `needle` of length `nlen` bytes
    function integer buf_contains;
        input [8*32-1:0] needle;
        input integer    nlen;
        integer i, j, match;
        begin
            buf_contains = 0;
            for (i = 0; i <= 256 - nlen; i = i + 1) begin
                match = 1;
                for (j = 0; j < nlen; j = j + 1) begin
                    if (rx_buf[(255 - (i + j))*8 +: 8] !== needle[(nlen - 1 - j)*8 +: 8])
                        match = 0;
                end
                if (match) buf_contains = 1;
            end
        end
    endfunction

    // -------------------------------------------------------------------------
    // Behavioral UART Receiver (samples `uart_tx` at 115200 8N1)
    // -------------------------------------------------------------------------
    // Waits for the start-bit falling edge, advances 1.5 bit times to land at
    // the center of D0, then samples D0..D7 spaced by 1 bit time each.
    reg [7:0] rx_byte;
    integer b;
    always begin
        @(negedge uart_tx);
        #(BIT_NS * 1.5);
        for (b = 0; b < 8; b = b + 1) begin
            rx_byte[b] = uart_tx;
            #BIT_NS;
        end
        $write("%c", rx_byte);
        if (rx_byte == 8'h0A) $fflush();
        rx_buf = {rx_buf[8*255-1:0], rx_byte};
        -> rx_char_ev;
    end

    // -------------------------------------------------------------------------
    // Behavioral UART Transmitter & Prompt Synchronization Tasks
    // -------------------------------------------------------------------------
    // Bit-bangs one 8N1 byte onto `uart_rx` (start=0, D0..D7 LSB-first, stop=1)
    task send_byte;
        input [7:0] d;
        integer k;
        begin
            uart_rx = 1'b0;
            #BIT_NS;
            for (k = 0; k < 8; k = k + 1) begin
                uart_rx = d[k];
                #BIT_NS;
            end
            uart_rx = 1'b1;
            #BIT_NS;
        end
    endtask

    // Transmits a packed Verilog string MSB-byte-first, skipping null padding
    task send_str;
        input [8*64-1:0] s;
        input integer    slen;
        integer idx;
        reg [7:0] ch;
        begin
            for (idx = slen - 1; idx >= 0; idx = idx - 1) begin
                ch = s[idx*8 +: 8];
                if (ch !== 8'd0)
                    send_byte(ch);
            end
        end
    endtask

    // Sends a string followed by Carriage Return (0x0D)
    task send_line;
        input [8*64-1:0] s;
        input integer    slen;
        begin
            send_str(s, slen);
            send_byte(8'h0D);
        end
    endtask

    // Blocks until the monitor prints the interactive prompt `"rv32> "`
    task wait_prompt;
        begin : wp_blk
            forever begin
                @(rx_char_ev);
                if (rx_buf[47:0] == "rv32> ") disable wp_blk;
            end
        end
    endtask

    // Blocks until `load` prints `":\r\n"` (24'h3A0D0A), signaling readiness for HEX input
    task wait_ready;
        begin : wr_blk
            forever begin
                @(rx_char_ev);
                if (rx_buf[23:0] == 24'h3A0D0A) disable wr_blk;
            end
        end
    endtask

    // -------------------------------------------------------------------------
    // Simulation Watchdog & Main Test Sequence
    // -------------------------------------------------------------------------
    initial begin
        // Watchdog timeout (150 ms sim time)
        #150000000;
        $display("\n[TB] TIMEOUT!");
        $fatal(1);
    end

    initial begin
        // 1. Wait for boot banner & first prompt
        wait_prompt();
        $display("\n[TB] Prompt received.");

        // 2. Test `info` command (verifies SYS_INFO MMIO read)
        clear_rx_buf();
        send_line("info", 4);
        wait_prompt();
        if (!buf_contains("RV32", 4)) begin
            $display("\n[TB] FAIL: info output missing RV32");
            $fatal(1);
        end

        // 3. Test RAM write (`ww`) and read (`rw`) at User RAM base 0x2000
        clear_rx_buf();
        send_line("ww 2000 deadbeef", 16);
        wait_prompt();

        clear_rx_buf();
        send_line("rw 2000", 7);
        wait_prompt();
        if (!buf_contains("DEADBEEF", 8)) begin
            $display("\n[TB] FAIL: rw 2000 did not return DEADBEEF");
            $fatal(1);
        end

        // 4. Test LED matrix MMIO register update via `led` command
        clear_rx_buf();
        send_line("led a5a55a5a", 12);
        wait_prompt();
        if (dut.led_reg !== 32'hA5A5_5A5A) begin
            $display("\n[TB] FAIL: led_reg=0x%08x expected 0xA5A55A5A", dut.led_reg);
            $fatal(1);
        end

        // 5. Test Intel HEX upload (`load`) with continuous back-to-back lines
        clear_rx_buf();
        send_line("load", 4);
        wait_ready();
        // Send back-to-back multi-line Intel HEX with zero inter-line delay (simulating full-speed PuTTY paste)
        send_line(":10200000130500001300000013000000130000007F", 43);
        send_line(":102010001300000013000000130000001300000074", 43);
        send_line(":08202000130520046780000095", 27);
        send_line(":0400000300002000D9", 19);
        send_line(":00000001FF", 11);
        wait_prompt();
        if (!buf_contains("Loaded 40 bytes", 15) || buf_contains("err", 3)) begin
            $display("\n[TB] FAIL: load did not report clean Loaded 40 bytes");
            $fatal(1);
        end

        // 6. Execute uploaded RAM program (`g 2000`) and check return register a0 == 0x42
        clear_rx_buf();
        send_line("g 2000", 6);
        wait_prompt();
        if (!buf_contains("Returned 0x00000042", 19)) begin
            $display("\n[TB] FAIL: g 2000 did not return 0x00000042");
            $fatal(1);
        end

        $display("\n[TB] ALL SOC MONITOR TESTS PASSED!");
        $finish;
    end
endmodule
