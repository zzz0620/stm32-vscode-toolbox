"""STM32 VS Code Toolbox 核心模块非破坏性自动化测试套件。

安全约束：
- 本机环境扫描仅执行只读查询，绝不修改本机 User/Machine PATH、注册表或真实 VS Code 配置；
- 绝不修改真实样本工程 project_003 与 project_004，所有写测试均在临时目录副本上执行。
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from core.backup import BackupManager, parse_jsonc, read_jsonc_file
from core.downloader import (
    KEIL_PACK_REPOS,
    build_prepended_user_path,
    expand_download_candidates,
    install_keil_pack_to_keil,
    prepend_dirs_to_user_path,
)
from core.env_scanner import (
    KeilInstallation,
    compute_readiness_summary,
    detect_keil_installations,
    inspect_openocd_integrity,
    list_installed_keil_packs,
    scan_environment,
)
from core.extensions import (
    ExtensionItem,
    classify_extension,
    clean_orphan_dirs,
    compute_extensions_summary,
    find_orphan_extension_dirs,
)
from core.hpm_support import (
    detect_hpm_sdks,
    detect_ses_installations,
    generate_hpm_vscode_project_config,
    generate_ses_clangd_and_compile_commands,
    parse_emproject,
)
from core.project_migrator import (
    analyze_elf_dma_risks,
    analyze_elf_memory_usage,
    detect_freertos_and_rtt,
    detect_project_name_and_chip,
    find_svd_for_chip,
    generate_clangd_for_cmake,
    generate_clangd_for_keil_mode_a,
    generate_vscode_tasks_and_launch,
    inject_cmake_lists,
    inspect_h7_linker_script,
    inspect_project_health,
    migrate_keil_to_cmake_mode_b,
    parse_uvprojx,
    patch_h7_linker_script,
    run_openocd_firmware_op,
    scan_user_sources,
)
from core.vscode_config import (
    SettingsOptions,
    TeamPreset,
    ToolchainPathHints,
    apply_keil_keybindings,
    apply_vscode_settings,
    export_team_preset,
    import_team_preset,
    inspect_keybindings_status,
    inspect_settings_status,
    preview_settings_changes,
)

SAMPLE_KEIL_DIR = Path(r"E:\Gemini_Project\project_003_stm32_tb6612_motor")
SAMPLE_KEIL_UVPROJX = SAMPLE_KEIL_DIR / "MDK-ARM" / "project_003_stm32_tb6612_motor.uvprojx"
SAMPLE_H7_DIR = Path(r"E:\Gemini_Project\project_004_H743_LCD_ST7796_CubeMX")
SAMPLE_H7_LD = SAMPLE_H7_DIR / "STM32H743XX_FLASH.ld"
SAMPLE_H7_ELF = SAMPLE_H7_DIR / "build" / "Debug" / "H743_LCD_ST7796.elf"


class TestJsoncAndBackup(unittest.TestCase):
    def test_jsonc_comments_urls_and_trailing_commas(self) -> None:
        raw = """
        {
            // 单行注释，确保 URL 内双斜杠不被误删
            "claudeCode.apiBaseUrl": "https://example.internal/v1",
            "claudeCode.apiKey": "sk-dummy-preserve-me",
            "pattern": "/* keep comment tokens inside string */",
            /* 多行块注释
               第二行注释说明 */
            "editor.fontSize": 14,
            "arr": [1, 2, 3,],
        }
        """
        data = parse_jsonc(raw)
        self.assertEqual(data["claudeCode.apiBaseUrl"], "https://example.internal/v1")
        self.assertEqual(data["claudeCode.apiKey"], "sk-dummy-preserve-me")
        self.assertEqual(data["pattern"], "/* keep comment tokens inside string */")
        self.assertEqual(data["arr"], [1, 2, 3])

    def test_settings_preserve_unrelated_keys_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            settings_file = tmp / "settings.json"
            original_raw = (
                "{\n"
                '    // 保留原有 claudeCode 配置\n'
                '    "claudeCode.secretToken": "MUST_NOT_BE_LOST",\n'
                '    "cmake.configureSettings": {"EXISTING_VAR": "1"},\n'
                "}\n"
            )
            settings_file.write_text(original_raw, encoding="utf-8")
            mgr = BackupManager(tmp / "backups")

            snap_id, updated_keys = apply_vscode_settings(
                settings_path=settings_file,
                options=SettingsOptions(),
                paths=ToolchainPathHints(
                    clangd_path=r"E:\Tools\clangd\bin\clangd.exe",
                    ninja_path=r"E:\Tools\ninja\ninja.exe",
                    openocd_path=r"E:\Tools\openocd\bin\openocd.exe",
                    arm_gcc_bin_dir=r"C:\ArmGNU\14.3.Rel1\bin",
                ),
                backup_mgr=mgr,
            )
            self.assertIn("clangd.path", updated_keys)
            after = read_jsonc_file(settings_file)
            self.assertEqual(after["claudeCode.secretToken"], "MUST_NOT_BE_LOST")
            self.assertEqual(after["cmake.configureSettings"]["EXISTING_VAR"], "1")
            self.assertEqual(after["cmake.configureSettings"]["CMAKE_MAKE_PROGRAM"], "E:/Tools/ninja/ninja.exe")
            self.assertEqual(after["material-icon-theme.opacity"], 1)
            self.assertFalse(after["files.autoGuessEncoding"])

            # 测试一键回滚还原（恢复含注释的原始字节）
            msg = mgr.restore_snapshot(snap_id)
            self.assertIn("已还原文件", msg)
            self.assertEqual(settings_file.read_text(encoding="utf-8"), original_raw)

    def test_keybindings_conflict_protection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            kb_file = tmp / "keybindings.json"
            kb_file.write_text(
                '[\n  // 已有自定义 f7 绑定\n  {"key": "f7", "command": "my.custom.action"},\n]\n',
                encoding="utf-8",
            )
            mgr = BackupManager(tmp / "backups")
            snap_id, applied, conflicts = apply_keil_keybindings(kb_file, "cmsis-dap", mgr)
            self.assertTrue(snap_id)
            self.assertEqual(len(conflicts), 1)
            self.assertIn("F7", conflicts[0])
            self.assertEqual(len(applied), 1)
            self.assertIn("F8", applied[0])

            loaded = read_jsonc_file(kb_file)
            f7_items = [x for x in loaded if x.get("key") == "f7"]
            f8_items = [x for x in loaded if x.get("key") == "f8"]
            self.assertEqual(f7_items[0]["command"], "my.custom.action")
            self.assertEqual(f8_items[0]["args"], "Flash (OpenOCD DAP-Link)")

    def test_user_path_prepend_and_rollback_mocked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = BackupManager(Path(td) / "backups")
            fake_env = {"user_path": r"E:\OldTool\bin;C:\Existing\bin"}

            snap_id, new_val = prepend_dirs_to_user_path(
                [r"E:\Tools\openocd\bin", r"C:\Existing\bin"],
                backup_mgr=mgr,
                current_path_reader=lambda: fake_env["user_path"],
                user_path_writer=lambda v: fake_env.__setitem__("user_path", v),
            )
            self.assertTrue(new_val.startswith(r"E:\Tools\openocd\bin;"))
            self.assertIn(r"E:\OldTool\bin", new_val)
            # 去重检查：C:\Existing\bin 仅出现一次
            self.assertEqual(len(new_val.split(";")), 3)

            # 还原 User PATH
            mgr.restore_snapshot(snap_id, user_path_writer=lambda v: fake_env.__setitem__("user_path", v))
            self.assertEqual(fake_env["user_path"], r"E:\OldTool\bin;C:\Existing\bin")

    def test_team_preset_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "preset.json"
            preset = TeamPreset(preset_name="RoboMaster-H7", tools_root=r"E:\Tools", proxy_enabled=True, proxy_url="http://127.0.0.1:7890")
            export_team_preset(preset, dest)
            loaded = import_team_preset(dest)
            self.assertEqual(loaded.preset_name, "RoboMaster-H7")
            self.assertTrue(loaded.proxy_enabled)
            self.assertEqual(loaded.proxy_url, "http://127.0.0.1:7890")

    def test_download_mirror_candidate_order(self) -> None:
        url = "https://github.com/ninja-build/ninja/releases/download/v1.13.2/ninja-win.zip"
        with_proxy = expand_download_candidates(url, proxy_url="http://127.0.0.1:7890")
        no_proxy = expand_download_candidates(url, proxy_url="")
        self.assertEqual(with_proxy[0], url)
        self.assertTrue(no_proxy[0].startswith("https://gh-proxy.com/"))
        self.assertEqual(no_proxy[-1], url)

    def test_settings_status_and_change_preview(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sfile = tmp / "settings.json"
            sfile.write_text(
                '{"claudeCode.token": "keep", "files.autoGuessEncoding": false}',
                encoding="utf-8",
            )
            hints = ToolchainPathHints(
                clangd_path=r"E:\Tools\clangd\bin\clangd.exe",
                ninja_path=r"E:\Tools\ninja\ninja.exe",
                openocd_path=r"E:\Tools\openocd\bin\openocd.exe",
            )
            statuses = inspect_settings_status(sfile, hints)
            self.assertEqual(statuses["apply_disable_auto_guess_encoding"][0], "applied")
            self.assertEqual(statuses["apply_clangd"][0], "unset")

            lines = preview_settings_changes(sfile, SettingsOptions(), hints)
            joined = "\n".join(lines)
            self.assertIn("[新增] clangd.path", joined)
            self.assertIn("[不变] files.autoGuessEncoding", joined)
            self.assertIn("claudeCode.*", joined)

            kb = tmp / "keybindings.json"
            kb.write_text('[{"key": "f7", "command": "workbench.action.tasks.build"}]', encoding="utf-8")
            kb_st = inspect_keybindings_status(kb)
            self.assertIn("已生效", kb_st["f7"])
            self.assertIn("未绑定", kb_st["f8"])


class TestExtensionsRules(unittest.TestCase):
    def test_classify_and_orphan_cleanup(self) -> None:
        self.assertEqual(classify_extension("ms-vscode.cpptools")[0], "conflict")
        self.assertEqual(classify_extension("llvm-vs-code-extensions.vscode-clangd")[0], "recommended")

        with tempfile.TemporaryDirectory() as td:
            ext_root = Path(td)
            (ext_root / "llvm-vs-code-extensions.vscode-clangd-0.1.30").mkdir()
            orphan_dir = ext_root / "old.orphan-ext-1.0.0"
            orphan_dir.mkdir()
            (ext_root / "extensions.json").write_text(
                json.dumps([{"relativeLocation": "llvm-vs-code-extensions.vscode-clangd-0.1.30"}]),
                encoding="utf-8",
            )

            orphans = find_orphan_extension_dirs(ext_root)
            self.assertEqual(len(orphans), 1)
            self.assertEqual(orphans[0].ext_id, "old.orphan-ext-1.0.0")

            summary = compute_extensions_summary(
                [
                    *orphans,
                    ExtensionItem("llvm-vs-code-extensions.vscode-clangd", "0.1.30", "recommended", ""),
                    ExtensionItem("ms-vscode.cpptools", "1.20.0", "conflict", ""),
                ]
            )
            self.assertEqual(summary["bundle_installed"], 1)
            self.assertEqual(summary["conflict_count"], 1)
            self.assertEqual(summary["orphan_count"], 1)

            res = clean_orphan_dirs(ext_root, [orphans[0].location])
            self.assertTrue(res[0][1])
            self.assertFalse(orphan_dir.exists())


class TestLocalReadonlyEnvironment(unittest.TestCase):
    def test_scan_local_environment_and_openocd_conflict(self) -> None:
        report = scan_environment()
        self.assertTrue(report.vscode.found, "应检测到本机 VS Code")
        tool_map = {t.name: t for t in report.tools}
        for key in ("arm-none-eabi-gcc", "cmake", "ninja", "openocd", "clangd"):
            self.assertTrue(tool_map[key].found, f"应检测到工具 {key}")

        # 核验串口名称中文无乱码
        for com in report.com_ports:
            self.assertNotIn("\ufffd", com.name, f"串口名称不应出现编码乱码：{com.name}")

        # 核验 5 项环境就绪总览与 User PATH 字符长度统计
        readiness = compute_readiness_summary(report)
        self.assertEqual(len(readiness), 5)
        self.assertGreater(report.user_path_length, 0)
        if report.keil.packs_dir and Path(report.keil.packs_dir).is_dir():
            packs = list_installed_keil_packs(report.keil.packs_dir)
            self.assertIsInstance(packs, list)

        # 核验裁剪版 OpenOCD 冲突检测能力（本机裁剪版 OpenOCD 缺 scripts/stm32h7x.cfg）
        trimmed_candidates = [
            Path(r"E:\W.PIE-project\sdk_env\tools\openocd\openocd.exe"),
            Path(r"E:\W.PIE-project\sdk_env\tools\openocd\bin\openocd.exe"),
        ]
        for trimmed_ocd in trimmed_candidates:
            if trimmed_ocd.is_file():
                st, _ = inspect_openocd_integrity(trimmed_ocd)
                self.assertEqual(st, "conflict")
                self.assertEqual(tool_map["openocd"].status, "conflict")
                break

    def test_keil_multi_instance_detection_and_pack_catalog(self) -> None:
        self.assertGreaterEqual(len(KEIL_PACK_REPOS), 25)
        for name, meta in KEIL_PACK_REPOS.items():
            self.assertTrue(meta.get("fallback_url"), f"{name} 必须配置 fallback_url")
            self.assertTrue(meta.get("category"), f"{name} 必须配置 category")

        installs = detect_keil_installations()
        types = {i.product_type for i in installs}
        if Path(r"E:\Keil_v5\MDK\TOOLS.INI").is_file():
            self.assertIn("MDK-ARM", types)
            mdk = next(i for i in installs if i.product_type == "MDK-ARM")
            self.assertTrue(mdk.supports_arm_pack)
            self.assertTrue(bool(mdk.rte_path))
        if Path(r"E:\Keil_v5\TOOLS.INI").is_file():
            self.assertIn("C251", types)
            c251 = next(i for i in installs if i.product_type == "C251")
            self.assertFalse(c251.supports_arm_pack)

        # 验证误将 ARM .pack 配置给 C251 时被严格拦截
        with tempfile.TemporaryDirectory() as td:
            fake_pack = Path(td) / "dummy.pack"
            fake_pack.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
            fake_c251 = KeilInstallation(product_type="C251", root_dir=td, supports_arm_pack=False)
            with self.assertRaises(ValueError):
                install_keil_pack_to_keil(fake_pack, keil_install=fake_c251)


class TestRealSamplesIsolated(unittest.TestCase):
    def test_keil_uvprojx_parse_and_dual_mode_migration(self) -> None:
        if not SAMPLE_KEIL_UVPROJX.is_file():
            self.skipTest("样本工程 project_003 不存在")

        info = parse_uvprojx(SAMPLE_KEIL_UVPROJX)
        self.assertIn("STM32F103", info.device)
        self.assertEqual(info.mcpu, "cortex-m3")
        self.assertEqual(info.openocd_target, "target/stm32f1x.cfg")
        self.assertIn("USE_HAL_DRIVER", info.defines)
        self.assertTrue(len(info.user_sources) > 0)
        self.assertTrue(any("startup_stm32f103xb.s" in s for s in info.skipped_files))

        # 在临时副本中测试模式 A 与模式 B，绝不触碰原工程
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            mgr = BackupManager(tmp / "backups")

            # 模式 A 临时目录
            fake_keil_root = tmp / "keil_copy"
            fake_keil_root.mkdir()
            info_copy = parse_uvprojx(SAMPLE_KEIL_UVPROJX)
            info_copy.project_root = str(fake_keil_root)
            clangd_path = generate_clangd_for_keil_mode_a(info_copy, backup_mgr=mgr)
            clangd_text = clangd_path.read_text(encoding="utf-8")
            self.assertIn("-mcpu=cortex-m3", clangd_text)
            self.assertIn("PathMatch: Drivers/.*", clangd_text)

            # 模式 B：基于 project_004 的 CMakeLists.txt 副本测试合并
            if (SAMPLE_H7_DIR / "CMakeLists.txt").is_file():
                cmake_copy = tmp / "CMakeLists.txt"
                shutil.copy2(SAMPLE_H7_DIR / "CMakeLists.txt", cmake_copy)
                res = migrate_keil_to_cmake_mode_b(info, cmake_copy, backup_mgr=mgr)
                self.assertTrue(len(res["added_sources"]) > 0)
                self.assertTrue(len(res["skipped_files"]) > 0)
                updated_cmake = cmake_copy.read_text(encoding="utf-8")
                self.assertIn(info.user_sources[0], updated_cmake)

    def test_h7_cmake_config_ld_patch_and_elf_audit(self) -> None:
        if not SAMPLE_H7_DIR.is_dir():
            self.skipTest("样本工程 project_004 不存在")

        # 1. 原工程 .ld 只读体检（已知含 .ram_d2）与工程 6 项健康状态
        orig_check = inspect_h7_linker_script(SAMPLE_H7_LD)
        self.assertTrue(orig_check.is_h7)
        self.assertTrue(orig_check.has_ram_d2_section)

        health_items = inspect_project_health(SAMPLE_H7_DIR)
        self.assertEqual(len(health_items), 6)
        h_map = {h.name: h.status for h in health_items}
        self.assertEqual(h_map["CMakeLists.txt"], "ok")
        self.assertEqual(h_map["STM32H7 .ram_d2"], "ok")

        # 2. 在临时目录副本测试：删去 .ram_d2 -> 检出缺失 -> 一键补入 -> 回滚还原
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            mgr = BackupManager(tmp / "backups")
            proj_copy = tmp / "h7_copy"
            proj_copy.mkdir()
            shutil.copy2(SAMPLE_H7_DIR / "CMakeLists.txt", proj_copy / "CMakeLists.txt")
            shutil.copy2(SAMPLE_H7_LD, proj_copy / "STM32H743XX_FLASH.ld")
            (proj_copy / "User").mkdir()
            (proj_copy / "User" / "new_sensor.c").write_text("int sensor_init(void){return 0;}\n", encoding="utf-8")
            (proj_copy / "User" / "new_sensor.h").write_text("#pragma once\n", encoding="utf-8")

            # 测试删除 .ram_d2 后检出并一键补入
            ld_copy = proj_copy / "STM32H743XX_FLASH.ld"
            ld_text = ld_copy.read_text(encoding="utf-8")
            stripped_ld = re.sub(r"\.ram_d2\b[\s\S]*?>RAM_D2", "", ld_text)
            ld_copy.write_text(stripped_ld, encoding="utf-8")

            missing_chk = inspect_h7_linker_script(ld_copy)
            self.assertFalse(missing_chk.has_ram_d2_section)

            patched, msg = patch_h7_linker_script(ld_copy, backup_mgr=mgr)
            self.assertTrue(patched, msg)
            fixed_chk = inspect_h7_linker_script(ld_copy)
            self.assertTrue(fixed_chk.has_ram_d2_section)

            # 测试 CMakeLists 注入 + .clangd + tasks/launch 生成
            name, chip = detect_project_name_and_chip(proj_copy)
            self.assertEqual(name, "H743_LCD_ST7796")
            self.assertIn("STM32H743", chip)

            srcs, incs = scan_user_sources(proj_copy)
            inj = inject_cmake_lists(proj_copy / "CMakeLists.txt", srcs, incs, backup_mgr=mgr)
            self.assertIn("User/new_sensor.c", inj["added_sources"])

            clangd_file = generate_clangd_for_cmake(proj_copy, backup_mgr=mgr)
            self.assertIn("Drivers/.*", clangd_file.read_text(encoding="utf-8"))

            svd = find_svd_for_chip(chip, [Path(r"C:\Users\1\AppData\Local\Arm\Packs")])
            t_path, l_path = generate_vscode_tasks_and_launch(
                project_dir=proj_copy,
                project_name=name,
                openocd_path=r"E:\Tools\openocd\bin\openocd.exe",
                target_cfg="target/stm32h7x.cfg",
                probe_type="cmsis-dap",
                svd_path=svd,
                enable_rtos=True,
                enable_rtt=True,
                backup_mgr=mgr,
            )
            launch_obj = json.loads(l_path.read_text(encoding="utf-8"))
            cfg0 = launch_obj["configurations"][0]
            self.assertTrue(cfg0["liveWatch"]["enabled"])
            self.assertEqual(cfg0["rtos"], "FreeRTOS")
            self.assertTrue(cfg0["rttConfig"]["enabled"])
            self.assertTrue(t_path.is_file())

        # 3. 只读解析真实 ELF 符号表 + Flash/RAM 占用与 Top 25 排行
        nm_exe = Path(r"C:\ArmGNU\14.3.Rel1\bin\arm-none-eabi-nm.exe")
        if SAMPLE_H7_ELF.is_file() and nm_exe.is_file():
            audit = analyze_elf_dma_risks(SAMPLE_H7_ELF, str(nm_exe))
            self.assertGreater(audit.total_symbols, 10)
            self.assertIn("D-Cache", audit.advice)

            mem = analyze_elf_memory_usage(SAMPLE_H7_ELF, str(nm_exe), ld_path=str(SAMPLE_H7_LD))
            self.assertEqual(mem.arch, "ARM")
            self.assertGreater(mem.text_bytes, 0)
            self.assertGreaterEqual(len(mem.regions), 4)
            self.assertGreater(len(mem.top_symbols), 5)

        # 4. 只读检测 FreeRTOS（project_003 含 FreeRTOS）与烧录参数校验
        if SAMPLE_KEIL_DIR.is_dir():
            has_rtos, _ = detect_freertos_and_rtt(SAMPLE_KEIL_DIR)
            self.assertTrue(has_rtos)
        bad_op = run_openocd_firmware_op(r"Z:\nonexistent\openocd.exe", "chip_info", "interface/cmsis-dap.cfg", "target/stm32h7x.cfg")
        self.assertFalse(bad_op.ok)

    def test_hpm_sdk_detection_and_vscode_config_generation(self) -> None:
        sdks = detect_hpm_sdks()
        if not sdks:
            self.skipTest("本机未检测到先楫 HPM sdk_env")
        top = sdks[0]
        self.assertTrue(Path(top.hpm_sdk_base).is_dir())
        self.assertTrue(Path(top.gcc_exe).is_file())
        self.assertTrue(Path(top.openocd_exe).is_file())
        if Path(r"E:\Tools\hpm_sdk_env\hpm_sdk").is_dir():
            self.assertIn("hpm_sdk_env", top.root_dir.lower())
            self.assertTrue(top.version.startswith("1.13"))

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = tmp / "hpm_demo"
            proj.mkdir()
            mgr = BackupManager(tmp / "backups")
            files = generate_hpm_vscode_project_config(
                project_dir=proj,
                sdk=top,
                chip_key="HPM6750 (单核 / EVK2)",
                probe_label="CMSIS-DAP / DAPLink",
                backup_mgr=mgr,
            )
            ws = json.loads(Path(files["settings"]).read_text(encoding="utf-8"))
            self.assertEqual(ws["cmake.configureSettings"]["BOARD"], "hpm6750evk2")
            self.assertIn("riscv32-unknown-elf-gcc", " ".join(ws["clangd.arguments"]))
            self.assertIn("--target=riscv32-unknown-elf", Path(files["clangd"]).read_text(encoding="utf-8"))
            launch_obj = json.loads(Path(files["launch"]).read_text(encoding="utf-8"))
            self.assertEqual(launch_obj["configurations"][0]["type"], "gdbtarget")

    def test_ses_emproject_parse_and_plan1_generation(self) -> None:
        sample_emp = Path(r"E:\W.PIE-project\RM\rm2027---sentry\rm2025_hpm\core0.emProject")
        if not sample_emp.is_file():
            self.skipTest("样本 SES 工程 core0.emProject 不存在")

        info = parse_emproject(sample_emp)
        self.assertEqual(info.project_name, "core0")
        self.assertTrue(info.is_andes)
        self.assertGreater(len(info.source_files), 50)
        self.assertGreater(len(info.include_dirs), 20)
        self.assertIn("CONFIG_FREERTOS=1", info.defines)

        # 在临时目录隔离测试方案 1 生成，不触碰真实工程
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            fake_proj = tmp / "fake_ses"
            fake_proj.mkdir()
            (fake_proj / "main.c").write_text("int main(void){return 0;}\n", encoding="utf-8")
            (fake_proj / "inc").mkdir()
            emp_file = fake_proj / "demo.emProject"
            emp_file.write_text(
                '<!DOCTYPE CrossStudio_Project_File>\n'
                '<solution Name="demo" version="2">\n'
                '  <configuration Name="Common" c_preprocessor_definitions="FLASH_XIP=1;TEST_MACRO=2;" />\n'
                '  <project Name="demo">\n'
                '    <configuration Name="Common" c_user_include_directories="inc" target_device_name="HPM6750xVMx" />\n'
                '    <folder Name="src"><file file_name="main.c" /></folder>\n'
                '  </project>\n'
                '</solution>\n',
                encoding="utf-8",
            )
            mgr = BackupManager(tmp / "backups")
            res = generate_ses_clangd_and_compile_commands(emp_file, ensure_gitignore=True, backup_mgr=mgr)
            cc = json.loads(Path(res["compile_commands"]).read_text(encoding="utf-8"))
            self.assertEqual(len(cc), 1)
            self.assertIn("-D__SES_RISCV", cc[0]["arguments"])
            self.assertIn("-DFLASH_XIP=1", cc[0]["arguments"])
            self.assertIn("CompilationDatabase: .", Path(res["clangd"]).read_text(encoding="utf-8"))
            self.assertIn("compile_commands.json", (fake_proj / ".gitignore").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
