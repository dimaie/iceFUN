ENTRY(_start_ram)

MEMORY
{
    USERRAM (rwx) : ORIGIN = 0x00002000, LENGTH = 3K
}

SECTIONS
{
    .text : {
        KEEP(*(.text.start))
        *(.text*)
        *(.rodata*)
        *(.data*)
        . = ALIGN(4);
    } > USERRAM

    .bss : {
        . = ALIGN(4);
        _bss_start = .;
        *(.bss*)
        *(COMMON)
        . = ALIGN(4);
        _bss_end = .;
    } > USERRAM
}
