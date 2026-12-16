"""兼容层：v1.5 及以前的 ``core.project_migrator`` 已按职责拆分为以下模块，此处统一转发导出。

- core.cmake_ops         CMakeLists.txt 解析与注入、工程名/芯片识别、自建源码扫描
- core.chip_db           STM32 系列 → OpenOCD target / Cortex-M 内核 单一事实源
- core.vscode_workspace  .vscode 与 .clangd 统一生成管线（合并、占位符、引号转义）
- core.stm32_workspace   STM32 CubeMX 工程配置、工程体检、共享库上下文
- core.elf_audit         ELF 占用分析、H7 .ram_d2 体检/修补、DTCMRAM DMA 审计
- core.flash_ops         独立烧录与芯片急救
- core.keil_migrate      Keil 解析、模式 A/B、兼容体检、CMSIS-DSP 编库
- core.project_verify    一键试编 + clangd 验收

新代码请直接从上述模块导入。
"""

from __future__ import annotations

from core.chip_db import SERIES_TABLE, guess_mcpu, guess_openocd_target  # noqa: F401
from core.cmake_ops import (  # noqa: F401
    CMakeParseError,
    append_link_library,
    detect_project_name_and_chip,
    detect_target_cpu_flags,
    inject_cmake_lists,
    inject_items_into_cmake_text,
    parse_cmake_commands,
    scan_user_sources,
)
from core.elf_audit import (  # noqa: F401
    DMA_NAME_PATTERN,
    RAM_D2_SECTION_SNIPPET,
    ElfDmaAuditResult,
    ElfMemoryReport,
    ElfSymbolRisk,
    H7LinkerCheckResult,
    MemoryRegionUsage,
    TopSymbolItem,
    analyze_elf_dma_risks,
    analyze_elf_memory_usage,
    inspect_h7_linker_script,
    parse_ld_memory_regions,
    patch_h7_linker_script,
    pick_linker_script,
    read_elf_header,
    resolve_binutils_for_elf,
)
from core.flash_ops import FirmwareOpResult, build_openocd_command, run_openocd_firmware_op  # noqa: F401
from core.keil_migrate import (  # noqa: F401
    KeilGccCompatIssue,
    KeilGccCompatReport,
    UvprojxInfo,
    build_cmsis_dsp_gcc_static_lib,
    generate_clangd_for_keil_mode_a,
    migrate_keil_to_cmake_mode_b,
    parse_uvprojx,
    scan_keil_gcc_compatibility,
)
from core.project_verify import ProjectVerifyResult, verify_project_build_and_clangd  # noqa: F401
from core.stm32_workspace import (  # noqa: F401
    ProjectHealthItem,
    configure_shared_lib_clangd,
    detect_freertos_and_rtt,
    find_svd_for_chip,
    generate_clangd_for_cmake,
    generate_stm32_workspace_settings,
    generate_vscode_tasks_and_launch,
    inspect_project_health,
    read_shared_lib_clangd_target,
)
from core.vscode_workspace import merge_vscode_launch_file, merge_vscode_tasks_file  # noqa: F401
