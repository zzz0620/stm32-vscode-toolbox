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
    generate_newcomer_acceptance_report,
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
    HpmSdkInstallation,
    detect_hpm_sdks,
    detect_ses_installations,
    generate_hpm_vscode_project_config,
    generate_ses_clangd_and_compile_commands,
    generate_ses_vscode_tasks_and_launch,
    parse_emproject,
)
from core.project_migrator import (
    analyze_elf_dma_risks,
    analyze_elf_memory_usage,
    build_cmsis_dsp_gcc_static_lib,
    configure_shared_lib_clangd,
    detect_freertos_and_rtt,
    detect_project_name_and_chip,
    find_svd_for_chip,
    generate_clangd_for_cmake,
    generate_clangd_for_keil_mode_a,
    generate_stm32_workspace_settings,
    generate_vscode_tasks_and_launch,
    inject_cmake_lists,
    inspect_h7_linker_script,
    inspect_project_health,
    migrate_keil_to_cmake_mode_b,
    parse_uvprojx,
    patch_h7_linker_script,
    read_shared_lib_clangd_target,
    run_openocd_firmware_op,
    scan_keil_gcc_compatibility,
    scan_user_sources,
    verify_project_build_and_clangd,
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
            self.assertEqual(after["editor.inlayHints.enabled"], "offUnlessPressed")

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
        tool_map = {t.name: t for t in report.tools}
        for key in ("arm-none-eabi-gcc", "cmake", "ninja", "openocd", "clangd"):
            self.assertIn(key, tool_map)

        # 核验串口名称中文无乱码
        for com in report.com_ports:
            self.assertNotIn("\ufffd", com.name, f"串口名称不应出现编码乱码：{com.name}")

        # 核验 5 项环境就绪总览与 User PATH 字符长度统计
        readiness = compute_readiness_summary(report)
        self.assertEqual(len(readiness), 5)
        self.assertGreaterEqual(report.user_path_length, 0)
        if report.keil.packs_dir and Path(report.keil.packs_dir).is_dir():
            packs = list_installed_keil_packs(report.keil.packs_dir)
            self.assertIsInstance(packs, list)

        # 隔离验证裁剪版 OpenOCD 冲突检测能力（跨机不依赖特定盘符）
        with tempfile.TemporaryDirectory() as td:
            fake_trimmed = Path(td) / "openocd.exe"
            fake_trimmed.write_bytes(b"MZ")
            st, _ = inspect_openocd_integrity(fake_trimmed)
            self.assertEqual(st, "conflict")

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
            s_path = generate_stm32_workspace_settings(
                project_dir=proj_copy,
                ninja_path=r"E:\Tools\hpm_sdk_env\tools\ninja\ninja.exe",
                openocd_path=r"E:\Tools\openocd\bin\openocd.exe",
                arm_gcc_bin_dir=r"C:\ArmGNU\14.3.Rel1\bin",
                backup_mgr=mgr,
            )
            ws_obj = json.loads(s_path.read_text(encoding="utf-8"))
            self.assertTrue(ws_obj["cmake.configureOnOpen"])
            self.assertEqual(ws_obj["editor.inlayHints.enabled"], "offUnlessPressed")
            self.assertEqual(ws_obj["cortex-debug.openocdPath"], "E:/Tools/openocd/bin/openocd.exe")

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
            tasks_obj = json.loads(t_path.read_text(encoding="utf-8"))
            self.assertFalse(tasks_obj["tasks"][0]["presentation"]["echo"])
            self.assertNotIn("|", tasks_obj["tasks"][0]["command"])
            self.assertTrue(any(t["label"] == "CMake: Rebuild Debug" for t in tasks_obj["tasks"]))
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

            tl = generate_ses_vscode_tasks_and_launch(emp_file, backup_mgr=mgr)
            tasks_obj = json.loads(Path(tl["tasks"]).read_text(encoding="utf-8"))
            self.assertFalse(tasks_obj["tasks"][0]["presentation"]["echo"])
            self.assertNotIn("|", tasks_obj["tasks"][0]["command"])
            launch_obj = json.loads(Path(tl["launch"]).read_text(encoding="utf-8"))
            self.assertEqual(launch_obj["configurations"][0]["type"], "gdbtarget")

    def test_monorepo_merge_and_portable_config(self) -> None:
        """测试 P0-1/P0-2：多板 Monorepo 追加合并、数组 sourceDirectory、零盘符硬编码及隐藏 CMake 底栏运行按钮。"""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            mono = tmp / "sentry_mono"
            board_f4 = mono / "board_f4"
            board_h7 = mono / "board_h7"
            board_hpm = mono / "board_hpm"
            for d in (board_f4, board_h7, board_hpm):
                d.mkdir(parents=True)
            (board_hpm / "main.c").write_text("int main(void){return 0;}\n", encoding="utf-8")
            emp = board_hpm / "core0.emProject"
            emp.write_text(
                '<solution Name="core0"><project Name="core0">'
                '<folder Name="src"><file file_name="main.c" /></folder>'
                '</project></solution>',
                encoding="utf-8",
            )
            mgr = BackupManager(tmp / "backups")

            # 1. 第 1 块 STM32 (F4) 写入总仓（团队共享模式）
            s1 = generate_stm32_workspace_settings(
                project_dir=board_f4,
                openocd_path=r"E:\Tools\openocd\bin\openocd.exe",
                workspace_root=mono,
                portable_mode=True,
                backup_mgr=mgr,
            )
            t1, l1 = generate_vscode_tasks_and_launch(
                project_dir=board_f4,
                project_name="board_f4",
                openocd_path=r"E:\Tools\openocd\bin\openocd.exe",
                target_cfg="target/stm32f4x.cfg",
                svd_path=r"C:\Users\1\STM32F407.svd",
                workspace_root=mono,
                portable_mode=True,
                backup_mgr=mgr,
            )
            # 2. 第 2 块 STM32 (H7) 追加到同一总仓
            generate_stm32_workspace_settings(
                project_dir=board_h7,
                workspace_root=mono,
                portable_mode=True,
                backup_mgr=mgr,
            )
            generate_vscode_tasks_and_launch(
                project_dir=board_h7,
                project_name="board_h7",
                openocd_path=r"E:\Tools\openocd\bin\openocd.exe",
                target_cfg="target/stm32h7x.cfg",
                workspace_root=mono,
                portable_mode=True,
                backup_mgr=mgr,
            )
            # 3. 第 3 块 HPM SES 追加到同一总仓
            generate_ses_vscode_tasks_and_launch(
                emproject_path=emp,
                workspace_dir=mono,
                portable_mode=True,
                backup_mgr=mgr,
            )

            # 校验零盘符硬编码
            for p in (s1, t1, l1):
                txt = p.read_text(encoding="utf-8")
                self.assertEqual(re.findall(r"[A-Za-z]:[/\\]", txt), [], f"{p.name} 含硬编码盘符")

            ws = json.loads(s1.read_text(encoding="utf-8"))
            self.assertEqual(
                ws["cmake.sourceDirectory"],
                ["${workspaceFolder}/board_f4", "${workspaceFolder}/board_h7"],
            )
            self.assertEqual(ws["cmake.statusbar.advanced"]["launch"]["visibility"], "hidden")

            tasks_list = json.loads(t1.read_text(encoding="utf-8"))["tasks"]
            labels = [t["label"] for t in tasks_list]
            self.assertIn("board_f4: Build Debug", labels)
            self.assertIn("board_h7: Build Debug", labels)
            self.assertIn("HPM: Build core0 (Debug)", labels)
            # 多板 build 组不强抢 isDefault
            build_tasks = [t for t in tasks_list if t.get("group") == "build" or isinstance(t.get("group"), dict)]
            self.assertEqual(len(build_tasks), 3)
            self.assertTrue(all(t["group"] == "build" for t in build_tasks))

            launch_names = [c["name"] for c in json.loads(l1.read_text(encoding="utf-8"))["configurations"]]
            self.assertTrue(any("board_f4" in n for n in launch_names))
            self.assertTrue(any("board_h7" in n for n in launch_names))
            self.assertTrue(any("core0" in n for n in launch_names))

            # 校验全局 settings.json 补丁去掉了 --compile-commands-dir 且包含隐藏底栏运行按钮与 embedded.* 变量
            user_settings = tmp / "user_settings.json"
            user_settings.write_text('{"claudeCode.selectedModel": "keep-me"}\n', encoding="utf-8")
            apply_vscode_settings(
                user_settings,
                SettingsOptions(),
                ToolchainPathHints(
                    clangd_path=r"C:\clangd.exe",
                    openocd_path=r"E:\Tools\openocd\bin\openocd.exe",
                    segger_embuild_path=r"E:\SEGGER\bin\emBuild.exe",
                    riscv_gdb_path=r"E:\Tools\hpm_sdk_env\gdb.exe",
                    default_svd_path=r"E:\Tools\svd\STM32F407.svd",
                ),
                mgr,
            )
            u_obj = read_jsonc_file(user_settings)
            self.assertEqual(u_obj["claudeCode.selectedModel"], "keep-me")
            self.assertFalse(any(a.startswith("--compile-commands-dir") for a in u_obj["clangd.arguments"]))
            self.assertEqual(u_obj["cmake.statusbar.advanced"]["launch"]["visibility"], "hidden")
            self.assertEqual(u_obj["embedded.seggerEmBuildPath"], "E:/SEGGER/bin/emBuild.exe")

    def test_keil_gcc_compat_scan_and_cmsis_dsp_build(self) -> None:
        """测试 P0-3：Keil->GCC 兼容性扫描与本地 CMSIS-DSP 静态库自动编译链接。"""
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "demo_keil_proj"
            (proj / "bsp").mkdir(parents=True)
            (proj / "bsp" / "struct_typedef.h").write_text(
                "typedef signed int int32_t;\ntypedef __packed struct { int a; } pkg_t;\n",
                encoding="utf-8",
            )
            (proj / "bsp" / "algo.c").write_text(
                '#include "arm_math.h"\nfloat f(float x){ return arm_sin_f32(x); }\n',
                encoding="utf-8",
            )
            (proj / "CMakeLists.txt").write_text(
                "cmake_minimum_required(VERSION 3.22)\n"
                "set(CMAKE_PROJECT_NAME demo_keil)\n"
                "add_executable(${CMAKE_PROJECT_NAME})\n"
                "target_link_libraries(${CMAKE_PROJECT_NAME} stm32cubemx)\n",
                encoding="utf-8",
            )

            rep = scan_keil_gcc_compatibility(proj)
            self.assertTrue(rep.has_manual_stdint)
            self.assertTrue(rep.has_packed_usage)
            self.assertTrue(rep.needs_cmsis_dsp)
            self.assertFalse(rep.has_gcc_dsp_lib)
            cats = {it.category for it in rep.issues}
            self.assertEqual(cats, {"stdint_conflict", "keil_keyword", "cmsis_dsp"})

            # 若本机具备 arm-none-eabi-gcc 和 ARM.CMSIS-DSP Pack，则端到端实测编出 .a 并链接
            gcc_bin = Path(r"C:\ArmGNU\14.3.Rel1\bin")
            packs_dir = Path(r"C:\Users\1\AppData\Local\Arm\Packs")
            if (gcc_bin / "arm-none-eabi-gcc.exe").is_file() and (packs_dir / "ARM" / "CMSIS-DSP").is_dir():
                mgr = BackupManager(Path(td) / "backups")
                built = build_cmsis_dsp_gcc_static_lib(
                    project_dir=proj,
                    arm_gcc_bin_dir=str(gcc_bin),
                    mcpu="cortex-m4",
                    packs_dir=str(packs_dir),
                    link_to_cmake=True,
                    backup_mgr=mgr,
                )
                self.assertTrue(Path(str(built["lib_path"])).is_file())
                self.assertGreater(int(built["size_bytes"]), 10000)
                self.assertTrue(built["cmake_linked"])
                self.assertIn("libarm_cortexM4lf_math_gcc.a", (proj / "CMakeLists.txt").read_text(encoding="utf-8"))
                # 重新体检：已链接 DSP 库不再报缺库
                rep2 = scan_keil_gcc_compatibility(proj)
                self.assertTrue(rep2.has_gcc_dsp_lib)

    def test_shared_lib_clangd_and_project_verify(self) -> None:
        """测试 P1-6 共享库上下文切换 + P1-4 只读试编与 clangd 验收。"""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            lib_dir = tmp / "robofusionlib"
            c_db = tmp / "rm2025_c_board" / "build" / "Debug"
            h_db = tmp / "rm2025_hpm"
            for d in (lib_dir, c_db, h_db):
                d.mkdir(parents=True)
            mgr = BackupManager(tmp / "backups")

            r1 = configure_shared_lib_clangd(lib_dir, c_db, arch="arm", backup_mgr=mgr)
            self.assertEqual(r1["compilation_database"], "../rm2025_c_board/build/Debug")
            self.assertEqual(read_shared_lib_clangd_target(lib_dir), "../rm2025_c_board/build/Debug")

            r2 = configure_shared_lib_clangd(lib_dir, h_db, arch="riscv", backup_mgr=mgr)
            self.assertEqual(r2["compilation_database"], "../rm2025_hpm")
            self.assertEqual(read_shared_lib_clangd_target(lib_dir), "../rm2025_hpm")

        # 严格在临时目录内测试 verify_project_build_and_clangd（绝不对真实工程目录执行 cmake --build）
        with tempfile.TemporaryDirectory() as td:
            empty_proj = Path(td) / "empty_proj"
            empty_proj.mkdir()
            vres = verify_project_build_and_clangd(project_dir=empty_proj)
            self.assertFalse(vres.ok)
            self.assertEqual(vres.build_mode, "none")

    def test_audit_regression_fixes_p0_and_p1(self) -> None:
        """集中回归测试独立审计定位的全部 P0/P1/P2 边界缺陷。"""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            mgr = BackupManager(tmp / "backups")

            # 1. P0-2: 纯注释 keybindings.json 必须返回 [] 并成功绑定 F7/F8
            kb = tmp / "keybindings.json"
            kb.write_text("// Place your key bindings in this file\n/* comment */\n", encoding="utf-8")
            self.assertEqual(read_jsonc_file(kb, default=[]), [])
            _, applied, conflicts = apply_keil_keybindings(kb, "cmsis-dap", mgr)
            self.assertEqual(len(applied), 2)
            self.assertEqual(conflicts, [])

            # 2. P0-3: CMakeLists 注释含 )、生成器表达式与单行多文件名不得破坏语法
            cm = tmp / "CMakeLists.txt"
            cm.write_text(
                "cmake_minimum_required(VERSION 3.22)\n"
                "set(CMAKE_PROJECT_NAME demo)\n"
                "add_executable(${CMAKE_PROJECT_NAME})\n"
                "target_sources(${CMAKE_PROJECT_NAME} PRIVATE\n"
                "    # user sources (keep paren)\n"
                "    User/a.c User/b.c\n"
                "    $<$<CONFIG:Debug>:User/dbg.c>\n"
                ")\n",
                encoding="utf-8",
            )
            inj = inject_cmake_lists(cm, ["User/a.c", "User/c.c"], [], backup_mgr=mgr)
            self.assertEqual(inj["added_sources"], ["User/c.c"])
            cm_txt = cm.read_text(encoding="utf-8")
            self.assertEqual(cm_txt.count("User/a.c"), 1)
            self.assertIn("# user sources (keep paren)\n", cm_txt)
            self.assertIn("User/c.c\n)", cm_txt)

            # 3. P0-5 + P1-2 + P1-4: HPM SES 团队模式不泄漏盘符 + 合并保留 compounds/inputs + 展开 $(ProjectDir) & C++ 区分
            mono = tmp / "mono"
            ses_proj = mono / "hpm_sub"
            (ses_proj / "inc").mkdir(parents=True)
            (ses_proj / "main.c").write_text("int main(void){return 0;}\n", encoding="utf-8")
            (ses_proj / "algo.cpp").write_text("int foo(){return 1;}\n", encoding="utf-8")
            (ses_proj / "ignored.c").write_text("int bad(){return 0;}\n", encoding="utf-8")
            emp = ses_proj / "core0.emProject"
            emp.write_text(
                '<solution Name="core0"><project Name="core0">'
                '<configuration Name="Common" c_user_include_directories="$(ProjectDir)/inc" />'
                '<folder Name="src">'
                '  <file file_name="$(ProjectDir)/main.c" />'
                '  <file file_name="algo.cpp" />'
                '  <file file_name="ignored.c"><configuration Name="Common" build_exclude_from_build="Yes" /></file>'
                '</folder>'
                '</project></solution>',
                encoding="utf-8",
            )
            cc_res = generate_ses_clangd_and_compile_commands(emp, ensure_gitignore=True, backup_mgr=mgr)
            cc_entries = json.loads(Path(str(cc_res["compile_commands"])).read_text(encoding="utf-8"))
            self.assertEqual(len(cc_entries), 2)
            by_name = {Path(e["file"]).name: e["arguments"] for e in cc_entries}
            self.assertNotIn("ignored.c", by_name)
            self.assertEqual(by_name["main.c"][0], "riscv32-unknown-elf-gcc")
            self.assertIn("-std=gnu99", by_name["main.c"])
            self.assertEqual(by_name["algo.cpp"][0], "riscv32-unknown-elf-g++")
            self.assertIn("-std=gnu++17", by_name["algo.cpp"])

            # 预先写入带 compounds 的 launch.json，检验合并保留
            (mono / ".vscode").mkdir(parents=True)
            (mono / ".vscode" / "launch.json").write_text(
                json.dumps({"version": "0.2.0", "configurations": [], "compounds": [{"name": "Dual", "configurations": []}]}),
                encoding="utf-8",
            )
            fake_sdk = HpmSdkInstallation(
                root_dir=r"E:\Tools\hpm_sdk_env",
                hpm_sdk_base=r"E:\Tools\hpm_sdk_env\hpm_sdk",
                version="1.13.0",
                toolchain_dir=r"E:\Tools\hpm_sdk_env\toolchains",
                gcc_exe=r"E:\Tools\hpm_sdk_env\toolchains\gcc.exe",
                gdb_exe=r"E:\Tools\hpm_sdk_env\toolchains\gdb.exe",
                nm_exe=r"E:\Tools\hpm_sdk_env\toolchains\nm.exe",
                size_exe=r"E:\Tools\hpm_sdk_env\toolchains\size.exe",
                openocd_exe=r"E:\Tools\hpm_sdk_env\tools\openocd\openocd.exe",
                openocd_scripts_dir=r"E:\Tools\hpm_sdk_env\hpm_sdk\boards\openocd",
                ninja_exe=r"E:\Tools\hpm_sdk_env\tools\ninja\ninja.exe",
            )
            tl = generate_ses_vscode_tasks_and_launch(
                emproject_path=emp,
                sdk=fake_sdk,
                workspace_dir=mono,
                portable_mode=True,
                backup_mgr=mgr,
            )
            self.assertEqual(re.findall(r"[A-Za-z]:[/\\]", Path(tl["tasks"]).read_text(encoding="utf-8")), [])
            launch_txt = Path(tl["launch"]).read_text(encoding="utf-8")
            self.assertEqual(re.findall(r"[A-Za-z]:[/\\]", launch_txt), [])
            self.assertIn("compounds", json.loads(launch_txt))

            # 4. P1-1 + P2-5: 新建文件记录 existed=False 可回滚删除 + 同毫秒不覆盖 + 路径穿越拦截
            fresh_proj = tmp / "fresh"
            fresh_proj.mkdir()
            clangd_new = generate_clangd_for_cmake(fresh_proj, backup_mgr=mgr)
            self.assertTrue(clangd_new.is_file())
            snaps = [s for s in mgr.list_snapshots() if s.tag == "clangd_cmake"]
            self.assertEqual(len(snaps), 1)
            self.assertFalse(snaps[0].existed)
            mgr.restore_snapshot(snaps[0].snapshot_id)
            self.assertFalse(clangd_new.exists())
            with self.assertRaises(ValueError):
                mgr.restore_snapshot("../outside")

            # 5. P0-7: __packed 体检不得建议定义为空宏 __packed=
            p_proj = tmp / "packed_proj"
            p_proj.mkdir()
            (p_proj / "frame.h").write_text("typedef __packed struct { int x; } f_t;\n", encoding="utf-8")
            crep = scan_keil_gcc_compatibility(p_proj)
            kw_issues = [i for i in crep.issues if i.category == "keil_keyword"]
            self.assertTrue(kw_issues)
            self.assertIn("__PACKED_STRUCT", kw_issues[0].suggestion)

            # 6. P1-6: User PATH 超 1950 字符拦截
            long_path = ";".join(f"C:\\ToolDir_{i:03d}\\bin" for i in range(130))
            with self.assertRaises(ValueError):
                prepend_dirs_to_user_path(
                    [r"C:\Extra\bin"],
                    mgr,
                    current_path_reader=lambda: long_path,
                    user_path_writer=lambda _v: None,
                )

            # 7. P2-3: extensions.json 为空数组 [] 时不误判孤儿目录
            ext_root = tmp / "exts_empty"
            (ext_root / "ms-vscode.cmake-tools-1.0.0").mkdir(parents=True)
            (ext_root / "extensions.json").write_text("[]", encoding="utf-8")
            self.assertEqual(find_orphan_extension_dirs(ext_root), [])

    def test_newcomer_acceptance_report_generation(self) -> None:
        """测试 P2-7：战队新人环境一键验收单 Markdown 生成。"""
        rep = scan_environment()
        md = generate_newcomer_acceptance_report(
            env_report=rep,
            ext_summary={"bundle_installed": 4, "bundle_total": 4, "missing_bundle": [], "conflict_count": 0, "redundant_count": 0, "orphan_count": 0},
            member_tag="1241002026 赵荣安康",
        )
        self.assertIn("STM32 / 嵌入式 VS Code 开发环境验收单", md)
        self.assertIn("1241002026 赵荣安康", md)
        self.assertIn("五项就绪总览", md)
        self.assertIn("核心工具链与 PATH 检测", md)
        self.assertIn("验收结论", md)


if __name__ == "__main__":
    unittest.main(verbosity=2)
