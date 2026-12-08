`timescale 1ns/1ps

// =============================================================================
// Testbench: tb_debug
// =============================================================================
// End-to-end integration testbench verifying the hardware debug controller
// (`debug_core` + `debug_transport_uart` + `rv32i_cpu`) over bit-banged
// 115200 8N1 UART against the live Monitor ROM SoC (`build/monitor.hex`).
// =============================================================================

module tb_debug;
    localparam real BIT_NS = 1000000000.0 / 115200.0;

    reg clk = 1'b0;
    always #41.667 clk = ~clk; // 12 MHz

    wire uart_tx;
    reg  uart_rx = 1'b1;

    wire led1, led2, led3, led4, led5, led6, led7, led8;
    wire lcol1, lcol2, lcol3, lcol4;
    wire spkp, spkm;
    wire red, green, blue;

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
    // Bit-banged 115200 8N1 UART Receiver (captures bytes into queue)
    // -------------------------------------------------------------------------
    reg [7:0] rx_q [0:511];
    integer   rx_wr = 0;
    integer   rx_rd = 0;
    event     rx_ev;

    reg [8*256-1:0] text_buf = {256{8'h20}};

    reg [7:0] rx_byte_tmp;
    integer b;
    always begin
        @(negedge uart_tx);
        #(BIT_NS * 1.5);
        for (b = 0; b < 8; b = b + 1) begin
            rx_byte_tmp[b] = uart_tx;
            #BIT_NS;
        end
        rx_q[rx_wr] = rx_byte_tmp;
        rx_wr = (rx_wr + 1) % 512;
        text_buf = {text_buf[8*255-1:0], rx_byte_tmp};
        -> rx_ev;
    end

    task clear_rx;
        begin
            rx_rd    = rx_wr;
            text_buf = {256{8'h20}};
        end
    endtask

    task recv_byte;
        output [7:0] d;
        begin
            while (rx_rd == rx_wr) @(rx_ev);
            d     = rx_q[rx_rd];
            rx_rd = (rx_rd + 1) % 512;
        end
    endtask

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

    task send_str;
        input [8*64-1:0] s;
        input integer    slen;
        integer idx;
        reg [7:0] ch;
        begin
            for (idx = slen - 1; idx >= 0; idx = idx - 1) begin
                ch = s[idx*8 +: 8];
                if (ch !== 8'd0) send_byte(ch);
            end
        end
    endtask

    task send_line;
        input [8*64-1:0] s;
        input integer    slen;
        begin
            send_str(s, slen);
            send_byte(8'h0D);
        end
    endtask

    task wait_prompt;
        begin : wp_blk
            forever begin
                @(rx_ev);
                if (text_buf[47:0] == "rv32> ") disable wp_blk;
            end
        end
    endtask

    function integer buf_contains;
        input [8*32-1:0] needle;
        input integer    nlen;
        integer i, j, match;
        begin
            buf_contains = 0;
            for (i = 0; i <= 256 - nlen; i = i + 1) begin
                match = 1;
                for (j = 0; j < nlen; j = j + 1) begin
                    if (text_buf[(255 - (i + j))*8 +: 8] !== needle[(nlen - 1 - j)*8 +: 8])
                        match = 0;
                end
                if (match) buf_contains = 1;
            end
        end
    endfunction

    task exchange_pkt;
        input  [7:0]  cmd;
        input  [7:0]  arg;
        input  [31:0] word;
        output [7:0]  r_flags;
        output [7:0]  r_arg;
        output [31:0] r_word;
        reg [7:0] b0, b1, b2, b3, b4, b5;
        begin
            clear_rx();
            send_byte(cmd);
            send_byte(arg);
            send_byte(word[31:24]);
            send_byte(word[23:16]);
            send_byte(word[15:8]);
            send_byte(word[7:0]);
            recv_byte(b0);
            recv_byte(b1);
            recv_byte(b2);
            recv_byte(b3);
            recv_byte(b4);
            recv_byte(b5);
            r_flags = b0;
            r_arg   = b1;
            r_word  = {b2, b3, b4, b5};
        end
    endtask

    task write_word_ram;
        input [31:0] addr;
        input [31:0] val;
        begin
            send_byte(val[7:0]);
            send_byte(val[15:8]);
            send_byte(val[23:16]);
            send_byte(val[31:24]);
        end
    endtask

    initial begin
        #150000000;
        $display("\n[TB_DEBUG] TIMEOUT!");
        $fatal(1);
    end

    reg [7:0]  fl, ra, dbyte;
    reg [31:0] rw;
    reg [7:0]  b0, b1, b2, b3, b4, b5;
    integer    i;

    initial begin
        // 1. Verify normal console boot prompt works
        wait_prompt();
        $display("[TB_DEBUG] 1. Console boot prompt OK");

        // 2. Send 4-byte magic wake sequence (A5 DB D2 96) and verify 6-byte wake ACK
        clear_rx();
        send_byte(8'hA5);
        send_byte(8'hDB);
        send_byte(8'hD2);
        send_byte(8'h96);
        recv_byte(b0); recv_byte(b1); recv_byte(b2); recv_byte(b3); recv_byte(b4); recv_byte(b5);
        if ({b2, b3, b4, b5} !== 32'h5256_3332) begin
            $display("[TB_DEBUG] FAIL: wake ACK = 0x%08x", {b2, b3, b4, b5});
            $fatal(1);
        end
        $display("[TB_DEBUG] 2. Magic wake ACK ('RV32') OK");

        // 3. CMD_PING + CMD_HALT + CMD_STATUS
        exchange_pkt(8'h01, 8'h00, 32'd0, fl, ra, rw);
        if (rw !== 32'h5256_3332) begin
            $display("[TB_DEBUG] FAIL: PING returned 0x%08x", rw);
            $fatal(1);
        end
        exchange_pkt(8'h03, 8'h00, 32'd0, fl, ra, rw);
        if ((fl & 8'h01) == 0) begin
            $display("[TB_DEBUG] FAIL: HALT flags=0x%02x", fl);
            $fatal(1);
        end
        $display("[TB_DEBUG] 3. PING + HALT OK (PC=0x%08x)", rw);

        // 4. Register Write/Read (x5, x0)
        exchange_pkt(8'h0A, 8'd5, 32'h1234_5678, fl, ra, rw);
        exchange_pkt(8'h08, 8'd5, 32'd0, fl, ra, rw);
        if (rw !== 32'h1234_5678) begin
            $display("[TB_DEBUG] FAIL: x5 readback=0x%08x", rw);
            $fatal(1);
        end
        exchange_pkt(8'h0A, 8'd0, 32'hFFFF_FFFF, fl, ra, rw);
        exchange_pkt(8'h08, 8'd0, 32'd0, fl, ra, rw);
        if (rw !== 32'd0) begin
            $display("[TB_DEBUG] FAIL: x0 hardwired zero violated: 0x%08x", rw);
            $fatal(1);
        end
        $display("[TB_DEBUG] 4. Register file read/write + x0 invariant OK");

        // 5. Burst Write 24 bytes (6 RV32I instructions) at 0x0000_2000 & Burst Read back
        //   0x2000: lui  x10, 0x10000     (10000537)
        //   0x2004: addi x5, x0, 0x4B     (04B00293)  // 'K'
        //   0x2008: sw   x5, 0(x10)       (00552023)  // write 'K' to MMIO_UART_DATA
        //   0x200C: addi x6, x0, 0x2A     (02A00313)  // HW BP target
        //   0x2010: addi x6, x6, 1        (00130313)
        //   0x2014: ebreak                (00100073)
        clear_rx();
        send_byte(8'h0D); // CMD_WRITE_BLOCK
        send_byte(8'd24);
        send_byte(8'h00); send_byte(8'h00); send_byte(8'h20); send_byte(8'h00);
        write_word_ram(32'h2000, 32'h1000_0537);
        write_word_ram(32'h2004, 32'h04B0_0293);
        write_word_ram(32'h2008, 32'h0055_2023);
        write_word_ram(32'h200C, 32'h02A0_0313);
        write_word_ram(32'h2010, 32'h0013_0313);
        write_word_ram(32'h2014, 32'h0010_0073);
        recv_byte(b0); recv_byte(b1); recv_byte(b2); recv_byte(b3); recv_byte(b4); recv_byte(b5);
        if (b1 !== 8'd24) begin
            $display("[TB_DEBUG] FAIL: WRITE_BLOCK ACK arg=0x%02x", b1);
            $fatal(1);
        end

        // Burst Read 4 bytes at 0x200C
        clear_rx();
        send_byte(8'h0C); // CMD_READ_BLOCK
        send_byte(8'd4);
        send_byte(8'h00); send_byte(8'h00); send_byte(8'h20); send_byte(8'h0C);
        recv_byte(b0); recv_byte(b1); recv_byte(b2); recv_byte(b3); recv_byte(b4); recv_byte(b5);
        recv_byte(b0); recv_byte(b1); recv_byte(b2); recv_byte(b3);
        if ({b3, b2, b1, b0} !== 32'h02A0_0313) begin
            $display("[TB_DEBUG] FAIL: READ_BLOCK mismatch 0x%08x", {b3, b2, b1, b0});
            $fatal(1);
        end
        $display("[TB_DEBUG] 5. Burst WRITE_BLOCK & READ_BLOCK OK");

        // 6. CMD_SET_PC (0x2000) & CMD_STEP
        exchange_pkt(8'h09, 8'h00, 32'h0000_2000, fl, ra, rw);
        exchange_pkt(8'h05, 8'h00, 32'd0, fl, ra, rw);
        if (rw !== 32'h0000_2004 || (fl & 8'h03) !== 8'h03) begin
            $display("[TB_DEBUG] FAIL: STEP pc=0x%08x flags=0x%02x", rw, fl);
            $fatal(1);
        end
        $display("[TB_DEBUG] 6. SET_PC + STEP OK (PC=0x%08x)", rw);

        // 7. Set HW BP at 0x200C and RESUME -> expect halt at 0x200C with bp_hit=1
        exchange_pkt(8'h0B, 8'h80, 32'h0000_200C, fl, ra, rw);
        exchange_pkt(8'h04, 8'h00, 32'd0, fl, ra, rw);
        #200000;
        exchange_pkt(8'h02, 8'h00, 32'd0, fl, ra, rw);
        if ((fl & 8'h05) !== 8'h05 || rw !== 32'h0000_200C) begin
            $display("[TB_DEBUG] FAIL: HW BP miss fl=0x%02x pc=0x%08x", fl, rw);
            $fatal(1);
        end
        $display("[TB_DEBUG] 7. HW Breakpoint hit at 0x%08x OK", rw);

        // 8. RESUME off HW BP -> expect halt at EBREAK (0x2014) with ebreak_hit=1
        exchange_pkt(8'h04, 8'h00, 32'd0, fl, ra, rw);
        #200000;
        exchange_pkt(8'h02, 8'h00, 32'd0, fl, ra, rw);
        if ((fl & 8'h09) !== 8'h09 || rw !== 32'h0000_2014) begin
            $display("[TB_DEBUG] FAIL: EBREAK miss fl=0x%02x pc=0x%08x", fl, rw);
            $fatal(1);
        end
        exchange_pkt(8'h08, 8'd6, 32'd0, fl, ra, rw);
        if (rw !== 32'h0000_002B) begin
            $display("[TB_DEBUG] FAIL: x6 expected 0x2B got 0x%08x", rw);
            $fatal(1);
        end
        $display("[TB_DEBUG] 8. Resume off BP + EBREAK halt OK (x6=0x%02x)", rw);

        // 9. Console TX capture read ('K' = 0x4B)
        exchange_pkt(8'h10, 8'h00, 32'd0, fl, ra, rw);
        if (ra !== 8'd1 || rw[31:24] !== 8'h4B) begin
            $display("[TB_DEBUG] FAIL: CONSOLE_IO cnt=%0d data=0x%08x", ra, rw);
            $fatal(1);
        end
        $display("[TB_DEBUG] 9. Console TX capture ('K') OK");

        // 10. Reset CPU to ROM (0x0000_0000, stay halted) + DETACH -> Monitor boots cleanly
        exchange_pkt(8'h0E, 8'h01, 32'h0000_0000, fl, ra, rw);
        exchange_pkt(8'h0F, 8'h00, 32'd0, fl, ra, rw);
        if (rw !== 32'h4259_4521) begin
            $display("[TB_DEBUG] FAIL: DETACH ACK=0x%08x", rw);
            $fatal(1);
        end
        wait_prompt();
        clear_rx();
        send_line("info", 4);
        wait_prompt();
        if (!buf_contains("RV32", 4)) begin
            $display("[TB_DEBUG] FAIL: Monitor info after detach missing RV32");
            $fatal(1);
        end
        $display("[TB_DEBUG] 10. Reset + Detach + Monitor recovery OK");

        $display("\n[TB_DEBUG] ALL DEBUG CORE TESTS PASSED!");
        $finish;
    end
endmodule
