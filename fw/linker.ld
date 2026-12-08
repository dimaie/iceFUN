ENTRY(_start)

MEMORY
{
    ROM (rx)     : ORIGIN = 0x00000000, LENGTH = 8K
    MONRAM (rwx) : ORIGIN = 0x00002C00, LENGTH = 1K
}

SECTIONS
{
    .text : {
        KEEP(*(.text.start))
        *(.text*)
        *(.rodata*)
        . = ALIGN(4);
    } > ROM

    _sidata = LOADADDR(.data);

    .data : {
        . = ALIGN(4);
        _sdata = .;
        *(.data*)
        . = ALIGN(4);
        _edata = .;
    } > MONRAM AT > ROM

    .bss : {
        . = ALIGN(4);
        _sbss = .;
        *(.bss*)
        *(COMMON)
        . = ALIGN(4);
        _ebss = .;
    } > MONRAM

    _stack_top = ORIGIN(MONRAM) + LENGTH(MONRAM);
}
