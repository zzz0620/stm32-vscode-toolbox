"""STM32 VS Code Toolbox 核心模块非破坏性自动化测试。

安全约束：
- 只读查询本机环境，绝不修改真实 User/Machine PATH、注册表或 VS Code 配置；
- 绝不修改样本工程，所有写操作都在临时目录副本上执行。

本机依赖（缺失时会以 skipped 明确显示，而不是静默通过）：
- 样本工程：环境变量 TOOLBOX_SAMPLE_KEIL / TOOLBOX_SAMPLE_H7 / TOOLBOX_SAMPLE_SES，
  未设置时默认查找与本项目同级的 project_003_* / project_004_* 目录；
- Arm GCC：TOOLBOX_ARM_GCC_BIN，或 PATH / 常见目录中的 arm-none-eabi-gcc；
- ARM.CMSIS-DSP Pack：%LOCALAPPDATA%\\Arm\\Packs 或 TOOLBOX_PACKS_DIR。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from core.backup import BackupManager
from core.chip_db import guess_mcpu, guess_openocd_target, profile_from_flags
from core.cmake_ops import (
    CMakeParseError,
    append_link_library,
    detect_project_name_and_chip,
    inject_cmake_lists,
    inject_items_into_cmake_text,
    parse_cmake_commands,
    scan_user_sources,
)
from core.downloader import (
    KEIL_PACK_REPOS,
    TOOLCHAIN_CATALOG,
    USER_PATH_SAFE_LIMIT,
    ToolDownloadSpec,
    _safe_extract_zip,
    build_prepended_user_path,
    download_and_install_tool,
    expand_download_candidates,
    install_keil_pack_to_keil,
    prepend_dirs_to_user_path,
)
from core.elf_audit import (
    analyze_elf_dma_risks,
    analyze_elf_memory_usage,
    inspect_h7_linker_script,
    parse_ld_memory_regions,
    patch_h7_linker_script,
    pick_linker_script,
    read_elf_header,
    resolve_binutils_for_elf,
)
from core.env_scanner import (
    KeilInstallation,
    _extra_local_candidates,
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
from core.flash_ops import build_openocd_command, run_openocd_firmware_op
from core.hpm_support import (
    HpmSdkInstallation,
    detect_hpm_sdks,
    generate_hpm_vscode_project_config,
    generate_ses_clangd_and_compile_commands,
    generate_ses_vscode_tasks_and_launch,
    parse_emproject,
)
from core.jsonc import merge_jsonc_array_text, merge_jsonc_object_text, parse_jsonc, read_jsonc_file
from core.keil_migrate import (
    build_cmsis_dsp_gcc_static_lib,
    generate_clangd_for_keil_mode_a,
    migrate_keil_to_cmake_mode_b,
    parse_uvprojx,
    scan_keil_gcc_compatibility,
    strip_c_comments,
)
from core.paths import default_tools_root, local_appdata
from core.proc import CancelToken, TaskCancelled, run_process
from core.project_verify import verify_project_build_and_clangd
from core.stm32_workspace import (
    configure_shared_lib_clangd,
    detect_freertos_and_rtt,
    find_svd_for_chip,
    generate_clangd_for_cmake,
    generate_stm32_workspace_settings,
    generate_vscode_tasks_and_launch,
    inspect_project_health,
    read_shared_lib_clangd_target,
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
from core.vscode_workspace import ps_quote, resolve_layout, tcl_brace
from core.winenv import REG_EXPAND_SZ, REG_SZ, choose_value_type

PROJECT_ROOT = Path(__file__).resolve().parents[1]
_SIBLINGS = PROJECT_ROOT.parent


def _sample(env: str, default: Path) -> Path:
    raw = os.environ.get(env, "").strip()
    return Path(raw) if raw else default


SAMPLE_KEIL_DIR = _sample("TOOLBOX_SAMPLE_KEIL", _SIBLINGS / "project_003_stm32_tb6612_motor")
SAMPLE_KEIL_UVPROJX = SAMPLE_KEIL_DIR / "MDK-ARM" / "project_003_stm32_tb6612_motor.uvprojx"
SAMPLE_H7_DIR = _sample("TOOLBOX_SAMPLE_H7", _SIBLINGS / "project_004_H743_LCD_ST7796_CubeMX")
SAMPLE_H7_LD = SAMPLE_H7_DIR / "STM32H743XX_FLASH.ld"
SAMPLE_H7_ELF = SAMPLE_H7_DIR / "build" / "Debug" / "H743_LCD_ST7796.elf"
SAMPLE_SES_EMP = Path(os.environ["TOOLBOX_SAMPLE_SES"]) if os.environ.get("TOOLBOX_SAMPLE_SES") else None


def find_arm_gcc_bin() -> Path | None:
    raw = os.environ.get("TOOLBOX_ARM_GCC_BIN", "").strip()
    if raw and (Path(raw) / "arm-none-eabi-gcc.exe").is_file():
        return Path(raw)
    which = shutil.which("arm-none-eabi-gcc")
    if which:
        return Path(which).parent
    hits = _extra_local_candidates("arm-none-eabi-gcc.exe")
    return hits[0].parent if hits else None


def find_packs_dir() -> Path | None:
    raw = os.environ.get("TOOLBOX_PACKS_DIR", "").strip()
    for cand in ([Path(raw)] if raw else []) + [local_appdata() / "Arm" / "Packs"]:
        if (cand / "ARM" / "CMSIS-DSP").is_dir():
            return cand
    return None


def no_drive_letters(text: str) -> list[str]:
    return re.findall(r"[A-Za-z]:[/\\]", text)


# ======================================================================
class TestJsonc(unittest.TestCase):
    def test_comments_urls_escapes_and_trailing_commas(self) -> None:
        raw = r"""
        {
            // 单行注释，URL 内双斜杠不得被误删
            "claudeCode.apiBaseUrl": "https://example.internal/v1",
            "pattern": "/* keep */ // keep",
            "escaped": "a\"//b\\",
            /* 多行块注释
               第二行 */
            "arr": [1, 2, 3,],
        }
        """
        data = parse_jsonc(raw)
        self.assertEqual(data["claudeCode.apiBaseUrl"], "https://example.internal/v1")
        self.assertEqual(data["pattern"], "/* keep */ // keep")
        self.assertEqual(data["escaped"], 'a"//b\\')
        self.assertEqual(data["arr"], [1, 2, 3])

    def test_merge_preserves_comments_and_line_comments(self) -> None:
        src = '{\n    // 我的注释\n    "editor.fontSize": 14, // 行尾\n    "keep": true,\n}\n'
        res = merge_jsonc_object_text(src, {"editor.fontSize": 16, "new.key": {"a": 1}})
        self.assertTrue(res.preserved_format)
        self.assertIn("// 我的注释", res.text)
        self.assertIn('"editor.fontSize": 16, // 行尾', res.text)
        self.assertEqual(parse_jsonc(res.text), {"editor.fontSize": 16, "keep": True, "new.key": {"a": 1}})

        arr = merge_jsonc_array_text('// kb\n[\n  {"key": "f7"}, // c\n]\n', {}, [{"key": "f8"}])
        self.assertTrue(arr.preserved_format)
        self.assertIn('{"key": "f7"}, // c', arr.text)
        self.assertEqual(len(parse_jsonc(arr.text)), 2)

    def test_merge_empty_and_comment_only_files(self) -> None:
        self.assertEqual(parse_jsonc(merge_jsonc_object_text("", {"a": 1}).text), {"a": 1})
        r = merge_jsonc_object_text("// only comment\n", {"a": 1})
        self.assertIn("// only comment", r.text)
        self.assertEqual(parse_jsonc(r.text), {"a": 1})


# ======================================================================
class TestBackupAndUserPath(unittest.TestCase):
    def test_settings_keep_unrelated_keys_comments_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sfile = tmp / "settings.json"
            original = '{\n    // 保留注释\n    "claudeCode.secretToken": "MUST_NOT_BE_LOST",\n    "cmake.configureSettings": {"EXISTING_VAR": "1"},\n}\n'
            sfile.write_text(original, encoding="utf-8")
            mgr = BackupManager(tmp / "backups")
            snap_id, keys, kept = apply_vscode_settings(
                sfile,
                SettingsOptions(),
                ToolchainPathHints(clangd_path=r"X:\t\clangd.exe", ninja_path=r"X:\t\ninja.exe", openocd_path=r"X:\t\openocd.exe"),
                mgr,
            )
            self.assertTrue(kept)
            self.assertIn("clangd.path", keys)
            text = sfile.read_text(encoding="utf-8")
            self.assertIn("// 保留注释", text)
            after = parse_jsonc(text)
            self.assertEqual(after["claudeCode.secretToken"], "MUST_NOT_BE_LOST")
            self.assertEqual(after["cmake.configureSettings"], {"EXISTING_VAR": "1", "CMAKE_MAKE_PROGRAM": "X:/t/ninja.exe"})
            self.assertFalse(any("**/*gcc*" == a.split("=", 1)[-1] for a in after["clangd.arguments"]))

            msg = mgr.restore_snapshot(snap_id)
            self.assertIn("已还原文件", msg)
            self.assertEqual(sfile.read_text(encoding="utf-8"), original)
            # 还原前自动为当前状态拍了快照，可以撤销还原
            self.assertTrue(any(s.tag == "pre_restore_vscode_settings" for s in mgr.list_snapshots()))

    def test_restore_of_created_file_deletes_with_pre_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            mgr = BackupManager(tmp / "backups")
            proj = tmp / "p"
            proj.mkdir()
            clangd = generate_clangd_for_cmake(proj, backup_mgr=mgr)
            snap = next(s for s in mgr.list_snapshots() if s.tag == "clangd_cmake")
            self.assertFalse(snap.existed)
            self.assertEqual(mgr.describe_restore(snap.snapshot_id).action, "delete")
            clangd.write_text("user edit\n", encoding="utf-8")
            mgr.restore_snapshot(snap.snapshot_id)
            self.assertFalse(clangd.exists())
            pre = next(s for s in mgr.list_snapshots() if s.tag == "pre_restore_clangd_cmake")
            mgr.restore_snapshot(pre.snapshot_id)
            self.assertEqual(clangd.read_text(encoding="utf-8"), "user edit\n")
            with self.assertRaises(ValueError):
                mgr.restore_snapshot("../outside")

    def test_legacy_backup_root_is_listed_and_restorable(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            target = tmp / "f.txt"
            target.write_text("old", encoding="utf-8")
            legacy = BackupManager(tmp / "legacy")
            snap = legacy.backup_file(target, tag="t")
            target.write_text("new", encoding="utf-8")
            mgr = BackupManager(tmp / "new", legacy_roots=[tmp / "legacy"])
            self.assertIn(snap.snapshot_id, [s.snapshot_id for s in mgr.list_snapshots()])
            mgr.restore_snapshot(snap.snapshot_id)
            self.assertEqual(target.read_text(encoding="utf-8"), "old")

    def test_user_path_prepend_keeps_expand_type_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = BackupManager(Path(td) / "backups")
            reg = {"value": r"%USERPROFILE%\AppData\Local\Microsoft\WindowsApps;C:\Existing\bin", "type": REG_EXPAND_SZ}
            writes = []

            def writer(v: str, t: int) -> None:
                writes.append(t)
                reg.update(value=v, type=t)

            snap_id, new_val = prepend_dirs_to_user_path(
                [r"D:\Tools\openocd\bin", r"C:\Existing\bin"], mgr, current_path_reader=lambda: (reg["value"], reg["type"]), user_path_writer=writer
            )
            self.assertTrue(new_val.startswith("D:\\Tools\\openocd\\bin;"))
            self.assertIn(r"%USERPROFILE%\AppData\Local\Microsoft\WindowsApps", new_val)
            self.assertEqual(len(new_val.split(";")), 3)
            self.assertEqual(writes[-1], REG_EXPAND_SZ)

            mgr.restore_snapshot(snap_id, user_path_writer=writer, user_path_reader=lambda: (reg["value"], reg["type"]))
            self.assertEqual(reg["value"], r"%USERPROFILE%\AppData\Local\Microsoft\WindowsApps;C:\Existing\bin")
            self.assertEqual(reg["type"], REG_EXPAND_SZ)
            self.assertTrue(any(s.tag == "pre_restore_user_path" for s in mgr.list_snapshots()))

    def test_user_path_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = BackupManager(Path(td) / "backups")
            long_path = ";".join(f"C:\\ToolDir_{i:03d}\\bin" for i in range(USER_PATH_SAFE_LIMIT // 16))
            with self.assertRaises(ValueError):
                prepend_dirs_to_user_path([r"C:\Extra\bin"], mgr, current_path_reader=lambda: (long_path, REG_SZ), user_path_writer=lambda v, t: None)

            def failing_reader():
                raise PermissionError("denied")

            called = []
            with self.assertRaises(PermissionError):
                prepend_dirs_to_user_path([r"C:\X"], mgr, current_path_reader=failing_reader, user_path_writer=lambda v, t: called.append(v))
            self.assertEqual(called, [])
            self.assertEqual(mgr.list_snapshots(), [])

        self.assertEqual(choose_value_type(r"%A%\b", REG_SZ), REG_EXPAND_SZ)
        self.assertEqual(choose_value_type(r"C:\b", REG_SZ), REG_SZ)
        self.assertEqual(build_prepended_user_path(r"C:\a;%X%\b", [r"C:\a\\"]), r"C:\a;%X%\b")


# ======================================================================
class TestDownloader(unittest.TestCase):
    def test_catalog_has_pinned_hashes(self) -> None:
        for spec in TOOLCHAIN_CATALOG:
            self.assertRegex(spec.sha256, r"^[0-9a-f]{64}$", spec.key)
        self.assertGreaterEqual(len(KEIL_PACK_REPOS), 25)
        for name, meta in KEIL_PACK_REPOS.items():
            self.assertRegex(meta.get("fallback_sha256", ""), r"^[0-9a-f]{64}$", name)

    def test_mirrors_only_with_hash(self) -> None:
        url = "https://github.com/ninja-build/ninja/releases/download/v1.13.2/ninja-win.zip"
        self.assertEqual(expand_download_candidates(url, "", expected_sha256=""), [url])
        no_proxy = expand_download_candidates(url, "", expected_sha256="a" * 64)
        self.assertTrue(no_proxy[0].startswith("https://gh-proxy.com/"))
        self.assertEqual(expand_download_candidates(url, "http://127.0.0.1:7890", "a" * 64)[0], url)

    def test_zip_slip_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            z = Path(td) / "evil.zip"
            with zipfile.ZipFile(z, "w") as zf:
                zf.writestr("../evil.txt", "x")
            with self.assertRaises(ValueError):
                _safe_extract_zip(z, Path(td) / "out")
            self.assertFalse((Path(td) / "evil.txt").exists())

    def test_failed_install_keeps_old_version(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            old = root / "ninja"
            old.mkdir()
            (old / "ninja.exe").write_bytes(b"old")
            (root / "_downloads").mkdir()
            bad_zip = root / "_downloads" / "ninja-win.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("README.txt", "no exe here")
            import hashlib

            sha = hashlib.sha256(bad_zip.read_bytes()).hexdigest()
            spec = ToolDownloadSpec("ninja", "Ninja", "t", "https://example.invalid/ninja-win.zip", "ninja", "ninja.exe", sha256=sha)
            with self.assertRaises(FileNotFoundError):
                download_and_install_tool(spec, root)
            self.assertEqual((old / "ninja.exe").read_bytes(), b"old")

    def test_keil_pack_rejected_for_c251(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pack = Path(td) / "dummy.pack"
            pack.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
            with self.assertRaises(ValueError):
                install_keil_pack_to_keil(pack, keil_install=KeilInstallation("C251", td, supports_arm_pack=False))


# ======================================================================
class TestVSCodeConfig(unittest.TestCase):
    def test_keybindings_conflict_protection_and_comment_only_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            mgr = BackupManager(tmp / "backups")
            kb = tmp / "keybindings.json"
            kb.write_text('[\n  // 已有自定义 f7\n  {"key": "f7", "command": "my.custom.action"},\n]\n', encoding="utf-8")
            _, applied, conflicts, kept = apply_keil_keybindings(kb, "cmsis-dap", mgr)
            self.assertTrue(kept)
            self.assertEqual(len(conflicts), 1)
            self.assertEqual(len(applied), 1)
            self.assertIn("// 已有自定义 f7", kb.read_text(encoding="utf-8"))
            loaded = read_jsonc_file(kb)
            self.assertEqual([x for x in loaded if x["key"] == "f7"][0]["command"], "my.custom.action")
            self.assertEqual([x for x in loaded if x["key"] == "f8"][0]["args"], "Flash (OpenOCD DAP-Link)")

            kb2 = tmp / "kb2.json"
            kb2.write_text("// Place your key bindings in this file\n", encoding="utf-8")
            _, applied2, conflicts2, _ = apply_keil_keybindings(kb2, "stlink", mgr)
            self.assertEqual((len(applied2), conflicts2), (2, []))

    def test_preset_roundtrip_and_missing_tools_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "preset.json"
            export_team_preset(TeamPreset(preset_name="RM-H7", tools_root=r"D:\Tools", proxy_enabled=True, proxy_url="http://127.0.0.1:7890"), dest)
            loaded = import_team_preset(dest)
            self.assertEqual((loaded.preset_name, loaded.tools_root, loaded.proxy_enabled), ("RM-H7", r"D:\Tools", True))
            bare = Path(td) / "bare.json"
            bare.write_text('{"preset_name": "x"}', encoding="utf-8")
            self.assertEqual(import_team_preset(bare).tools_root, default_tools_root())

    def test_status_and_preview(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sfile = tmp / "settings.json"
            sfile.write_text('{"claudeCode.token": "keep", "files.autoGuessEncoding": false}', encoding="utf-8")
            hints = ToolchainPathHints(clangd_path=r"X:\clangd.exe")
            st = inspect_settings_status(sfile, hints)
            self.assertEqual(st["apply_disable_auto_guess_encoding"][0], "applied")
            self.assertEqual(st["apply_clangd"][0], "unset")
            joined = "\n".join(preview_settings_changes(sfile, SettingsOptions(), hints))
            self.assertIn("[新增] clangd.path", joined)
            self.assertIn("claudeCode.*", joined)
            kb = tmp / "kb.json"
            kb.write_text('[{"key": "f7", "command": "workbench.action.tasks.build"}]', encoding="utf-8")
            self.assertIn("已生效", inspect_keybindings_status(kb)["f7"])


# ======================================================================
class TestExtensions(unittest.TestCase):
    def test_orphans_with_profiles_and_recheck_before_delete(self) -> None:
        self.assertEqual(classify_extension("ms-vscode.cpptools")[0], "conflict")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "exts"
            root.mkdir()
            (root / "llvm.clangd-1").mkdir()
            (root / "profile.only-1").mkdir()
            orphan = root / "old.orphan-1"
            orphan.mkdir()
            (root / "extensions.json").write_text(json.dumps([{"relativeLocation": "llvm.clangd-1"}]), encoding="utf-8")
            prof = Path(td) / "profile_ext.json"
            prof.write_text(json.dumps([{"relativeLocation": "profile.only-1"}]), encoding="utf-8")

            found = find_orphan_extension_dirs(root, profile_manifests=[prof])
            self.assertEqual([o.ext_id for o in found], ["old.orphan-1"])
            # Profile 清单损坏时拒绝判定
            bad = Path(td) / "bad.json"
            bad.write_text("{", encoding="utf-8")
            self.assertEqual(find_orphan_extension_dirs(root, profile_manifests=[bad]), [])
            # 空清单保护
            (Path(td) / "e2").mkdir()
            (Path(td) / "e2" / "x").mkdir()
            (Path(td) / "e2" / "extensions.json").write_text("[]", encoding="utf-8")
            self.assertEqual(find_orphan_extension_dirs(Path(td) / "e2", profile_manifests=[]), [])

            # 扫描后被重新登记的目录不会被删
            (root / "extensions.json").write_text(json.dumps([{"relativeLocation": "llvm.clangd-1"}, {"relativeLocation": "old.orphan-1"}]), encoding="utf-8")
            res = clean_orphan_dirs(root, [found[0].location], profile_manifests=[prof])
            self.assertFalse(res[0][1])
            self.assertTrue(orphan.exists())
            (root / "extensions.json").write_text(json.dumps([{"relativeLocation": "llvm.clangd-1"}]), encoding="utf-8")
            res = clean_orphan_dirs(root, [found[0].location, str(Path(td))], profile_manifests=[prof])
            self.assertTrue(res[0][1])
            self.assertFalse(res[1][1])
            self.assertFalse(orphan.exists())

            summary = compute_extensions_summary([ExtensionItem("llvm-vs-code-extensions.vscode-clangd", "1", "recommended", "")])
            self.assertEqual(summary["bundle_installed"], 1)


# ======================================================================
class TestCMakeOps(unittest.TestCase):
    CM = (
        "cmake_minimum_required(VERSION 3.22)\n"
        "set(CMAKE_PROJECT_NAME demo)\n"
        "add_executable(${CMAKE_PROJECT_NAME}\n    Core/Src/main.c   # comment with ) paren\n)\n"
        "target_sources(${CMAKE_PROJECT_NAME} PRIVATE\n    # user sources (keep paren)\n    User/a.c User/b.c\n    $<$<CONFIG:Debug>:User/dbg.c>\n)\n"
        "#[[ block ) comment ]]\n"
        "target_link_libraries(${CMAKE_PROJECT_NAME}\n    stm32cubemx\n)\n"
    )

    def test_inject_dedup_and_keep_comments(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cm = Path(td) / "CMakeLists.txt"
            cm.write_bytes(self.CM.replace("\n", "\r\n").encode("utf-8"))
            mgr = BackupManager(Path(td) / "backups")
            inj = inject_cmake_lists(cm, ["User/a.c", "User/c.c", "My Dir/d.c"], ["User"], ["MY_DEF=1"], backup_mgr=mgr)
            self.assertEqual(inj["added_sources"], ["User/c.c", "My Dir/d.c"])
            raw = cm.read_bytes()
            self.assertIn(b"\r\n", raw)
            self.assertNotIn(b"\r\r", raw)
            text = raw.decode("utf-8").replace("\r\n", "\n")
            self.assertEqual(text.count("User/a.c"), 1)
            self.assertIn("# comment with ) paren", text)
            self.assertIn('"My Dir/d.c"', text)
            parse_cmake_commands(text)
            again = inject_cmake_lists(cm, ["User/c.c"], ["User"], ["MY_DEF=1"], backup_mgr=mgr)
            self.assertEqual((again["added_sources"], again["added_includes"], again["added_defines"]), ([], [], []))

    def test_multiline_add_executable_anchor(self) -> None:
        cm = "set(CMAKE_PROJECT_NAME d)\nadd_executable(${CMAKE_PROJECT_NAME}\n  main.c\n)\n"
        out, added = inject_items_into_cmake_text(cm, "target_sources", ["User/x.c"])
        self.assertEqual(added, ["User/x.c"])
        cmds = parse_cmake_commands(out)
        self.assertEqual([c.lname for c in cmds], ["set", "add_executable", "target_sources"])

    def test_link_library_idempotent_and_parse_error(self) -> None:
        out, changed = append_link_library(self.CM, "${CMAKE_CURRENT_SOURCE_DIR}/lib/libx.a")
        out2, changed2 = append_link_library(out, "${CMAKE_CURRENT_SOURCE_DIR}/lib/libx.a")
        self.assertTrue(changed)
        self.assertFalse(changed2)
        self.assertEqual(out, out2)
        with self.assertRaises(CMakeParseError):
            parse_cmake_commands("target_sources(${CMAKE_PROJECT_NAME} PRIVATE a.c\n")

    def test_name_chip_and_sources(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "CMakeLists.txt").write_text("set(CMAKE_PROJECT_NAME  my_proj)\n", encoding="utf-8")
            (p / "a.ioc").write_text("Mcu.CPN=STM32G431CBU6\n", encoding="utf-8")
            (p / "User" / "build").mkdir(parents=True)
            (p / "User" / "x.c").write_text("", encoding="utf-8")
            (p / "User" / "x.h").write_text("", encoding="utf-8")
            (p / "User" / "build" / "gen.c").write_text("", encoding="utf-8")
            self.assertEqual(detect_project_name_and_chip(p), ("my_proj", "STM32G431CBU6"))
            srcs, incs = scan_user_sources(p)
            self.assertEqual(srcs, ["User/x.c"])
            self.assertEqual(incs, ["User"])

    def test_chip_db(self) -> None:
        self.assertEqual((guess_mcpu("STM32H743VIT6"), guess_openocd_target("STM32H743VIT6")), ("cortex-m7", "target/stm32h7x.cfg"))
        self.assertEqual(guess_openocd_target("STM32WBA55"), "target/stm32wbax.cfg")
        self.assertEqual(guess_mcpu("STM32C031"), "cortex-m0plus")
        self.assertEqual(guess_mcpu("TOTALLY_UNKNOWN"), "")
        self.assertEqual(profile_from_flags("cortex-m4", "", "soft").lib_suffix, "M4l")
        self.assertEqual(profile_from_flags("cortex-m7", "fpv5-sp-d16", "hard").lib_suffix, "M7lfsp")


# ======================================================================
class TestWorkspaceGeneration(unittest.TestCase):
    def test_single_project_merge_keeps_user_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "p"
            (proj / ".vscode").mkdir(parents=True)
            (proj / "CMakePresets.json").write_text(json.dumps({"buildPresets": [{"name": "Debug", "configurePreset": "Debug"}]}), encoding="utf-8")
            (proj / ".vscode" / "tasks.json").write_text(
                '{\n  // 我的任务\n  "version": "2.0.0",\n  "tasks": [{"label": "my task", "type": "shell", "command": "echo hi", "group": {"kind": "build", "isDefault": true}}]\n}\n',
                encoding="utf-8",
            )
            mgr = BackupManager(Path(td) / "backups")
            t, l = generate_vscode_tasks_and_launch(proj, "demo", r"X:\o\openocd.exe", "target/stm32f4x.cfg", backup_mgr=mgr)
            text = t.read_text(encoding="utf-8")
            self.assertIn("// 我的任务", text)
            tasks = {x["label"]: x for x in parse_jsonc(text)["tasks"]}
            self.assertEqual(tasks["my task"]["group"], {"kind": "build", "isDefault": True})
            self.assertEqual(tasks["CMake: Build Debug"]["group"], "build")
            self.assertEqual(tasks["CMake: Build Debug"]["options"]["shell"]["executable"], "powershell.exe")
            self.assertIn("cmake --build --preset Debug", tasks["CMake: Build Debug"]["command"])
            self.assertNotIn("|", tasks["CMake: Build Debug"]["command"])
            flash = tasks["Flash (OpenOCD DAP-Link)"]
            self.assertEqual(flash["type"], "process")
            self.assertIn("program {build/Debug/demo.elf} verify reset exit", flash["args"])
            # 再次生成保持幂等
            generate_vscode_tasks_and_launch(proj, "demo", r"X:\o\openocd.exe", "target/stm32f4x.cfg", backup_mgr=mgr)
            # 用户任务 + Build / Rebuild / 两个 Flash + 「编译并烧录」
            self.assertEqual(len(parse_jsonc(t.read_text(encoding="utf-8"))["tasks"]), 6)
            with self.assertRaises(ValueError):
                generate_vscode_tasks_and_launch(proj, "demo", "", "", backup_mgr=mgr)

    def test_monorepo_merge_and_portable(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            mono = tmp / "mono"
            f4, h7, hpm = mono / "board_f4", mono / "board_h7", mono / "board_hpm"
            for d in (f4, h7, hpm):
                d.mkdir(parents=True)
            (hpm / "main.c").write_text("int main(void){return 0;}\n", encoding="utf-8")
            emp = hpm / "core0.emProject"
            emp.write_text('<solution Name="core0"><project Name="core0"><folder Name="src"><file file_name="main.c" /></folder></project></solution>', encoding="utf-8")
            (mono / ".vscode").mkdir()
            (mono / ".vscode" / "launch.json").write_text(json.dumps({"version": "0.2.0", "configurations": [], "compounds": [{"name": "Dual", "configurations": []}]}), encoding="utf-8")
            mgr = BackupManager(tmp / "backups")

            s1 = generate_stm32_workspace_settings(f4, openocd_path=r"X:\o.exe", workspace_root=mono, portable_mode=True, backup_mgr=mgr)
            t1, l1 = generate_vscode_tasks_and_launch(f4, "board_f4", r"X:\o.exe", "target/stm32f4x.cfg", svd_path=r"X:\svd\STM32F407.svd", workspace_root=mono, portable_mode=True, backup_mgr=mgr)
            generate_stm32_workspace_settings(h7, workspace_root=mono, portable_mode=True, backup_mgr=mgr)
            generate_vscode_tasks_and_launch(h7, "board_h7", r"X:\o.exe", "target/stm32h7x.cfg", workspace_root=mono, portable_mode=True, backup_mgr=mgr)
            fake_sdk = HpmSdkInstallation(r"X:\sdk", "1.13.0", r"X:\sdk\hpm_sdk", r"X:\sdk\tc", r"X:\g.exe", r"X:\gdb.exe", "", "", r"X:\ocd.exe", r"X:\scripts", r"X:\ninja.exe")
            generate_ses_vscode_tasks_and_launch(emp, sdk=fake_sdk, workspace_dir=mono, portable_mode=True, backup_mgr=mgr)

            for p in (s1, t1, l1):
                self.assertEqual(no_drive_letters(p.read_text(encoding="utf-8")), [], p.name)
            ws = parse_jsonc(s1.read_text(encoding="utf-8"))
            self.assertEqual(ws["cmake.sourceDirectory"], ["${workspaceFolder}/board_f4", "${workspaceFolder}/board_h7"])
            tasks = parse_jsonc(t1.read_text(encoding="utf-8"))["tasks"]
            labels = [t["label"] for t in tasks]
            for lbl in ("board_f4: Build Debug", "board_h7: Build Debug", "HPM: Build core0 (Debug)"):
                self.assertIn(lbl, labels)
            builds = [t for t in tasks if t.get("group") == "build" or isinstance(t.get("group"), dict)]
            self.assertEqual(len(builds), 3)
            self.assertTrue(all(t["group"] == "build" for t in builds))
            launch = parse_jsonc(l1.read_text(encoding="utf-8"))
            self.assertIn("compounds", launch)
            self.assertEqual(launch["configurations"][0]["svdFile"], "${config:embedded.svdDir}/STM32F407.svd")

    def test_project_outside_monorepo_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            a, b = Path(td) / "a", Path(td) / "b"
            a.mkdir()
            b.mkdir()
            with self.assertRaises(ValueError):
                resolve_layout(a, b)

    def test_hpm_cmake_generator_portable_and_merge(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "hpm"
            (proj / ".vscode").mkdir(parents=True)
            (proj / ".vscode" / "tasks.json").write_text(json.dumps({"version": "2.0.0", "tasks": [{"label": "keep me", "type": "shell", "command": "x"}]}), encoding="utf-8")
            sdk = HpmSdkInstallation(r"X:\sdk", "1.13.0", r"X:\sdk\hpm_sdk", r"X:\sdk\tc", r"X:\g.exe", r"X:\gdb.exe", "", "", r"X:\ocd.exe", r"X:\scripts", r"X:\ninja.exe")
            mgr = BackupManager(Path(td) / "backups")
            files = generate_hpm_vscode_project_config(proj, sdk, "HPM6750 (单核 / EVK2)", portable_mode=True, backup_mgr=mgr)
            for key in ("settings", "tasks", "launch", "clangd"):
                self.assertEqual(no_drive_letters(Path(files[key]).read_text(encoding="utf-8")), [], key)
            tasks = parse_jsonc(Path(files["tasks"]).read_text(encoding="utf-8"))["tasks"]
            self.assertIn("keep me", [t["label"] for t in tasks])
            self.assertEqual(parse_jsonc(Path(files["launch"]).read_text(encoding="utf-8"))["configurations"][0]["type"], "gdbtarget")
            self.assertIn("--target=riscv32-unknown-elf", Path(files["clangd"]).read_text(encoding="utf-8"))

    def test_quoting_helpers(self) -> None:
        self.assertEqual(ps_quote("C:/My Dir/it's.exe"), "'C:/My Dir/it''s.exe'")
        self.assertEqual(tcl_brace("C:/a b/c.elf"), "{C:/a b/c.elf}")
        with self.assertRaises(ValueError):
            tcl_brace("bad{name}")
        cmd = build_openocd_command(r"X:\o.exe", "mass_erase", "interface/cmsis-dap.cfg", "target/stm32h7x.cfg")
        self.assertIn("flash list", cmd[-1])

    def test_shared_lib_clangd(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            lib, db = tmp / "lib", tmp / "board" / "build" / "Debug"
            lib.mkdir()
            db.mkdir(parents=True)
            mgr = BackupManager(tmp / "backups")
            with self.assertRaises(FileNotFoundError):
                configure_shared_lib_clangd(lib, db, backup_mgr=mgr)
            (db / "compile_commands.json").write_text("[]", encoding="utf-8")
            r = configure_shared_lib_clangd(lib, db, arch="arm", backup_mgr=mgr)
            self.assertEqual(r["compilation_database"], "../board/build/Debug")
            self.assertEqual(read_shared_lib_clangd_target(lib), "../board/build/Debug")


# ======================================================================
class TestSesParsing(unittest.TestCase):
    def test_macros_exclusions_cpp_and_unresolved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "ses"
            (proj / "inc").mkdir(parents=True)
            (proj / "lib").mkdir()
            for f in ("main.c", "algo.cpp", "ignored.c"):
                (proj / f).write_text("int x;\n", encoding="utf-8")
            (proj / "lib" / "l.c").write_text("int y;\n", encoding="utf-8")
            emp = proj / "core0.emProject"
            emp.write_text(
                '<solution Name="core0"><configuration Name="Common" c_preprocessor_definitions="A=1;B=&quot;x y&quot;" />'
                '<project Name="core0">'
                '<configuration Name="Common" macros="LibDir=lib" c_user_include_directories="$(ProjectDir)/inc;$(Unknown)/x" />'
                '<folder Name="src">'
                '<file file_name="$(ProjectDir)/main.c" /><file file_name="algo.cpp" /><file file_name="$(LibDir)/l.c" />'
                '<file file_name="ignored.c"><configuration Name="Common" build_exclude_from_build="Yes" /></file>'
                "</folder></project></solution>",
                encoding="utf-8",
            )
            info = parse_emproject(emp)
            names = sorted(Path(s).name for s in info.source_files)
            self.assertEqual(names, ["algo.cpp", "l.c", "main.c"])
            self.assertIn('B="x y"', info.defines)
            self.assertTrue(any("Unknown" in u for u in info.unresolved_entries))

            mgr = BackupManager(Path(td) / "backups")
            res = generate_ses_clangd_and_compile_commands(emp, ensure_gitignore=True, backup_mgr=mgr)
            cc = json.loads(Path(str(res["compile_commands"])).read_text(encoding="utf-8"))
            by = {Path(e["file"]).name: e["arguments"] for e in cc}
            self.assertEqual(by["algo.cpp"][0], "riscv32-unknown-elf-g++")
            self.assertIn("-std=gnu99", by["main.c"])
            self.assertIn("compile_commands.json", (proj / ".gitignore").read_text(encoding="utf-8"))
            tl = generate_ses_vscode_tasks_and_launch(emp, backup_mgr=mgr)
            task = parse_jsonc(Path(tl["tasks"]).read_text(encoding="utf-8"))["tasks"][0]
            self.assertEqual(task["options"]["shell"]["executable"], "powershell.exe")
            self.assertIn("'core0.emProject'", task["command"])


# ======================================================================
class TestKeilAndElf(unittest.TestCase):
    def test_compat_scan_ignores_comments(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            (proj / "bsp").mkdir()
            (proj / "bsp" / "types.h").write_text(
                "/* typedef unsigned int uint32_t; __packed */\n// __packed comment\ntypedef int int32_t;\ntypedef __packed struct { int a; } p_t;\n",
                encoding="utf-8",
            )
            (proj / "bsp" / "algo.c").write_text('#include "arm_math.h"\n', encoding="utf-8")
            rep = scan_keil_gcc_compatibility(proj)
            std = [i for i in rep.issues if i.category == "stdint_conflict"]
            kw = [i for i in rep.issues if i.category == "keil_keyword"]
            self.assertEqual([i.line_no for i in std], [3])
            self.assertEqual([i.line_no for i in kw], [4])
            self.assertTrue(rep.needs_cmsis_dsp)
            self.assertIn("__PACKED_STRUCT", kw[0].suggestion)
        self.assertEqual(strip_c_comments('a /* x\ny */ b "// s" // c\n'), 'a \n b "// s" \n')

    def test_elf_header_and_binutils_errors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            riscv = Path(td) / "r.elf"
            riscv.write_bytes(b"\x7fELF\x01\x01\x01" + b"\x00" * 11 + b"\xf3\x00" + b"\x00" * 40)
            big = Path(td) / "b.elf"
            big.write_bytes(b"\x7fELF\x01\x02\x01" + b"\x00" * 11 + b"\x00\x28" + b"\x00" * 40)
            self.assertEqual(read_elf_header(riscv).arch, "RISC-V")
            self.assertEqual(read_elf_header(big).arch, "ARM")
            with mock.patch("shutil.which", return_value=None):
                with self.assertRaises(FileNotFoundError):
                    resolve_binutils_for_elf(riscv, [], [])
            bad = Path(td) / "x.elf"
            bad.write_bytes(b"MZ")
            with self.assertRaises(ValueError):
                read_elf_header(bad)

    def test_linker_script_comments_and_flash_ld_choice(self) -> None:
        ld = """/* .ram_d2 : { } >RAM_D2  (comment only) */
MEMORY
{
  DTCMRAM (xrw) : ORIGIN = 0x20000000, LENGTH = 128K
  RAM_D2 (xrw)  : ORIGIN = 0x30000000, LENGTH = 256K - 32K
  FLASH (rx)    : ORIGIN = 0x08000000, LENGTH = 2048K
}
SECTIONS
{
  .text : { *(.text*) } >FLASH
  /DISCARD/ : { libc.a ( * ) }
}
"""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "STM32H743XX_RAM.ld").write_text(ld, encoding="utf-8")
            f = p / "STM32H743XX_FLASH.ld"
            f.write_text(ld, encoding="utf-8")
            self.assertEqual(pick_linker_script(p), f)
            chk = inspect_h7_linker_script(f)
            self.assertTrue(chk.is_h7 and chk.has_ram_d2_memory)
            self.assertFalse(chk.has_ram_d2_section)
            self.assertIn(("RAM_D2", 0x30000000, 224 * 1024), parse_ld_memory_regions(f))
            ok, _ = patch_h7_linker_script(f, backup_mgr=BackupManager(p / "b"))
            self.assertTrue(ok)
            text = f.read_text(encoding="utf-8")
            self.assertLess(text.index(".ram_d2 (NOLOAD)"), text.index("/DISCARD/"))
            self.assertFalse(patch_h7_linker_script(f)[0])

    def test_flash_op_bad_paths(self) -> None:
        self.assertFalse(run_openocd_firmware_op(r"Z:\nonexistent\openocd.exe", "chip_info", "interface/cmsis-dap.cfg", "target/stm32h7x.cfg").ok)
        with tempfile.TemporaryDirectory() as td:
            fake = Path(td) / "openocd.exe"
            fake.write_bytes(b"MZ")
            res = run_openocd_firmware_op(str(fake), "flash", "i.cfg", "t.cfg", firmware_path=str(Path(td) / "missing.bin"))
            self.assertFalse(res.ok)
            self.assertIn("未找到固件文件", res.summary)

    def test_cancel_kills_child_process(self) -> None:
        tok = CancelToken()
        import threading

        threading.Timer(0.5, tok.cancel).start()
        with self.assertRaises(TaskCancelled):
            run_process(["powershell", "-NoProfile", "-Command", "Start-Sleep -Seconds 30"], timeout=60, cancel=tok)

    def test_verify_empty_project(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            res = verify_project_build_and_clangd(Path(td))
            self.assertFalse(res.ok)
            self.assertEqual(res.build_mode, "none")


# ======================================================================
class TestLocalToolchain(unittest.TestCase):
    """依赖本机 Arm GCC / CMSIS-DSP Pack 的端到端测试（缺失时显示为 skipped）。"""

    def test_cmsis_dsp_group_build_links_fft(self) -> None:
        gcc_bin, packs = find_arm_gcc_bin(), find_packs_dir()
        if gcc_bin is None:
            self.skipTest("未找到 arm-none-eabi-gcc（设置 TOOLBOX_ARM_GCC_BIN）")
        if packs is None:
            self.skipTest("未找到 ARM.CMSIS-DSP Pack（设置 TOOLBOX_PACKS_DIR）")
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "p"
            proj.mkdir()
            (proj / "CMakeLists.txt").write_text("set(CMAKE_PROJECT_NAME d)\nadd_executable(${CMAKE_PROJECT_NAME})\ntarget_link_libraries(${CMAKE_PROJECT_NAME} stm32cubemx)\n", encoding="utf-8")
            (proj / "cmake").mkdir()
            (proj / "cmake" / "gcc-arm-none-eabi.cmake").write_text('set(TARGET_FLAGS "-mcpu=cortex-m0plus")\n', encoding="utf-8")
            built = build_cmsis_dsp_gcc_static_lib(proj, str(gcc_bin), packs_dir=str(packs), backup_mgr=BackupManager(Path(td) / "b"))
            self.assertEqual(built["lib_rel"], "lib/libarm_cortexM0plusl_math_gcc.a")
            self.assertIn("-mfloat-abi=soft", built["gcc_flags"])
            nm = run_process([str(gcc_bin / "arm-none-eabi-nm.exe"), "--defined-only", str(built["lib_path"])], timeout=60)
            for sym in ("arm_rfft_fast_f32", "arm_cfft_f32", "arm_bitreversal_32", "arm_mat_inverse_f32"):
                self.assertIn(f" {sym}", nm.stdout)
            self.assertTrue(built["cmake_linked"])
            rep = scan_keil_gcc_compatibility(proj)
            self.assertTrue(rep.has_gcc_dsp_lib)
            again = build_cmsis_dsp_gcc_static_lib(proj, str(gcc_bin), packs_dir=str(packs))
            self.assertFalse(again["cmake_linked"])


class TestLocalReadonlyEnvironment(unittest.TestCase):
    def test_scan_environment_readonly(self) -> None:
        report = scan_environment()
        names = {t.name for t in report.tools}
        for key in ("arm-none-eabi-gcc", "cmake", "ninja", "openocd", "clangd"):
            self.assertIn(key, names)
        for com in report.com_ports:
            self.assertNotIn("\ufffd", com.name)
        self.assertEqual(len(compute_readiness_summary(report)), 5)
        if report.keil.packs_dir and Path(report.keil.packs_dir).is_dir():
            self.assertIsInstance(list_installed_keil_packs(report.keil.packs_dir), list)
        md = generate_newcomer_acceptance_report(report, member_tag="测试成员")
        self.assertIn("验收结论", md)
        self.assertIn("测试成员", md)
        with tempfile.TemporaryDirectory() as td:
            fake = Path(td) / "openocd.exe"
            fake.write_bytes(b"MZ")
            self.assertEqual(inspect_openocd_integrity(fake)[0], "conflict")

    def test_keil_and_hpm_detection_readonly(self) -> None:
        installs = detect_keil_installations()
        if not installs:
            self.skipTest("本机未安装 Keil")
        for inst in installs:
            if inst.product_type == "MDK-ARM":
                self.assertTrue(inst.supports_arm_pack)
            else:
                self.assertFalse(inst.supports_arm_pack)

    def test_hpm_detection_readonly(self) -> None:
        sdks = detect_hpm_sdks()
        if not sdks:
            self.skipTest("本机未检测到先楫 HPM sdk_env")
        self.assertTrue(Path(sdks[0].hpm_sdk_base).is_dir())


class TestRealSamples(unittest.TestCase):
    """基于真实样本工程的只读解析 + 临时副本写入测试（样本缺失时 skipped）。"""

    def test_keil_sample_parse_and_modes(self) -> None:
        if not SAMPLE_KEIL_UVPROJX.is_file():
            self.skipTest(f"Keil 样本不存在：{SAMPLE_KEIL_UVPROJX}")
        info = parse_uvprojx(SAMPLE_KEIL_UVPROJX)
        self.assertIn("STM32F103", info.device)
        self.assertEqual((info.mcpu, info.openocd_target), ("cortex-m3", "target/stm32f1x.cfg"))
        self.assertTrue(info.user_sources)
        self.assertTrue(any("startup_stm32f103xb.s" in s for s in info.skipped_files))
        self.assertTrue(detect_freertos_and_rtt(SAMPLE_KEIL_DIR)[0])
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            mgr = BackupManager(tmp / "b")
            info.project_root = str(tmp / "keil_copy")
            Path(info.project_root).mkdir()
            text = generate_clangd_for_keil_mode_a(info, backup_mgr=mgr).read_text(encoding="utf-8")
            self.assertIn("-mcpu=cortex-m3", text)
            if (SAMPLE_H7_DIR / "CMakeLists.txt").is_file():
                info2 = parse_uvprojx(SAMPLE_KEIL_UVPROJX)
                cm = tmp / "new" / "CMakeLists.txt"
                cm.parent.mkdir()
                shutil.copy2(SAMPLE_H7_DIR / "CMakeLists.txt", cm)
                res = migrate_keil_to_cmake_mode_b(info2, cm, backup_mgr=mgr)
                self.assertTrue(res["added_sources"])
                parse_cmake_commands(cm.read_text(encoding="utf-8"))
                self.assertTrue(all(s.startswith("..") or (cm.parent / s).exists() for s in res["added_sources"]))

    def test_h7_sample_health_ld_and_elf(self) -> None:
        if not SAMPLE_H7_DIR.is_dir():
            self.skipTest(f"H7 样本不存在：{SAMPLE_H7_DIR}")
        chk = inspect_h7_linker_script(SAMPLE_H7_LD)
        self.assertTrue(chk.is_h7 and chk.has_ram_d2_section)
        health = {h.name: h.status for h in inspect_project_health(SAMPLE_H7_DIR)}
        self.assertEqual(health["CMakeLists.txt"], "ok")
        self.assertEqual(health["STM32H7 .ram_d2"], "ok")
        self.assertEqual(detect_project_name_and_chip(SAMPLE_H7_DIR)[0], "H743_LCD_ST7796")
        gcc_bin = find_arm_gcc_bin()
        if not SAMPLE_H7_ELF.is_file() or gcc_bin is None:
            self.skipTest("缺少 H7 样本 ELF 或 arm-none-eabi-nm，跳过 ELF 审计部分")
        nm, size, arch = resolve_binutils_for_elf(SAMPLE_H7_ELF, [str(gcc_bin)], [])
        self.assertEqual(arch, "ARM")
        mem = analyze_elf_memory_usage(SAMPLE_H7_ELF, nm, size)
        self.assertTrue(mem.is_h7_layout)
        self.assertTrue(mem.ld_path.upper().endswith("_FLASH.LD"))
        self.assertGreater(mem.text_bytes, 0)
        audit = analyze_elf_dma_risks(SAMPLE_H7_ELF, nm)
        self.assertGreater(audit.total_symbols, 10)
        svd = find_svd_for_chip("STM32H743", [local_appdata() / "Arm" / "Packs"])
        if svd:
            self.assertTrue(svd.lower().endswith(".svd"))

    def test_ses_sample_parse(self) -> None:
        if SAMPLE_SES_EMP is None or not SAMPLE_SES_EMP.is_file():
            self.skipTest("未设置 TOOLBOX_SAMPLE_SES 或样本不存在")
        info = parse_emproject(SAMPLE_SES_EMP)
        self.assertGreater(len(info.source_files), 10)
        self.assertGreater(len(info.include_dirs), 5)


class TestReviewRegressions(unittest.TestCase):
    """独立复审发现问题的回归测试。"""

    def test_f8_user_runtask_binding_is_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            kb = Path(td) / "kb.json"
            user = {"key": "f8", "command": "workbench.action.tasks.runTask", "args": "My Deploy", "when": "editorTextFocus"}
            kb.write_text(json.dumps([user]), encoding="utf-8")
            _, applied, conflicts, _ = apply_keil_keybindings(kb, "cmsis-dap", BackupManager(Path(td) / "b"))
            self.assertTrue(any("F8" in c for c in conflicts))
            loaded = read_jsonc_file(kb)
            self.assertIn(user, loaded)
            # 工具箱自己的旧绑定可以更新，并保留 when
            kb.write_text(json.dumps([{"key": "f8", "command": "workbench.action.tasks.runTask", "args": "Flash (OpenOCD DAP-Link)", "when": "x"}]), encoding="utf-8")
            _, applied, conflicts, _ = apply_keil_keybindings(kb, "stlink", BackupManager(Path(td) / "b"), task_prefix="board_f4:")
            self.assertEqual(conflicts, [])
            f8 = [x for x in read_jsonc_file(kb) if x["key"] == "f8"][0]
            self.assertEqual((f8["args"], f8["when"]), ("board_f4: Flash (OpenOCD ST-Link)", "x"))

    def test_cmake_defines_case_sensitive_and_literal_target(self) -> None:
        out, added = inject_items_into_cmake_text(
            "add_executable(${CMAKE_PROJECT_NAME})\ntarget_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE debug)\n",
            "target_compile_definitions",
            ["DEBUG", "debug"],
        )
        self.assertEqual(added, ["DEBUG"])
        cm = "project(foo C)\nadd_executable(foo main.c)\ntarget_sources(foo PRIVATE b.c)\n"
        out, added = inject_items_into_cmake_text(cm, "target_sources", ["b.c", "c.c"])
        self.assertEqual(added, ["c.c"])
        self.assertNotIn("${CMAKE_PROJECT_NAME}", out)
        self.assertEqual(sum(1 for c in parse_cmake_commands(out) if c.lname == "target_sources"), 1)
        out2, _ = inject_items_into_cmake_text("add_executable(bar main.c)\n", "target_include_directories", ["inc"])
        self.assertIn("target_include_directories(bar PRIVATE", out2)

    def test_float_abi_defaults_and_wl(self) -> None:
        from core.keil_migrate import resolve_dsp_core_profile

        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "cmake").mkdir()
            (p / "cmake" / "tc.cmake").write_text('set(TARGET_FLAGS "-mcpu=cortex-m4")\n', encoding="utf-8")
            self.assertEqual(resolve_dsp_core_profile(p).float_abi, "soft")
            (p / "cmake" / "tc.cmake").write_text('set(TARGET_FLAGS "-mcpu=cortex-m4 -mfpu=fpv4-sp-d16 -mfloat-abi=hard")\n', encoding="utf-8")
            self.assertEqual(resolve_dsp_core_profile(p).lib_suffix, "M4lf")
        from core.chip_db import guess_core_profile

        self.assertEqual(guess_core_profile("STM32WL55JC").float_abi, "soft")

    def test_dsp_library_lands_next_to_project_not_temp(self) -> None:
        """静态库在输出目录旁打包再替换，工程与 %TEMP% 不在同一盘时也不会失败。"""
        gcc_bin, packs = find_arm_gcc_bin(), find_packs_dir()
        if gcc_bin is None or packs is None:
            self.skipTest("缺少 arm-none-eabi-gcc 或 CMSIS-DSP Pack")
        base = PROJECT_ROOT / ".test_tmp"
        base.mkdir(exist_ok=True)
        try:
            with tempfile.TemporaryDirectory(dir=base) as td:
                proj = Path(td)
                (proj / "CMakeLists.txt").write_text("set(CMAKE_PROJECT_NAME d)\nadd_executable(${CMAKE_PROJECT_NAME})\n", encoding="utf-8")
                (proj / "x.ioc").write_text("Mcu.CPN=STM32F407VGT6\n", encoding="utf-8")
                built = build_cmsis_dsp_gcc_static_lib(proj, str(gcc_bin), packs_dir=str(packs))
                self.assertTrue(Path(str(built["lib_path"])).is_file())
                self.assertFalse(any(proj.rglob("*.tmp")))
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def test_locked_tool_dir_is_not_half_deleted(self) -> None:
        import hashlib

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            old = root / "ninja"
            old.mkdir()
            (old / "ninja.exe").write_bytes(b"old")
            (root / "_downloads").mkdir()
            z = root / "_downloads" / "ninja-win.zip"
            with zipfile.ZipFile(z, "w") as zf:
                zf.writestr("ninja.exe", "new")
            spec = ToolDownloadSpec("ninja", "Ninja", "t", "https://example.invalid/ninja-win.zip", "ninja", "ninja.exe", sha256=hashlib.sha256(z.read_bytes()).hexdigest())
            with mock.patch("core.downloader.os.rename", side_effect=PermissionError("in use")):
                with self.assertRaises(RuntimeError):
                    download_and_install_tool(spec, root)
            self.assertEqual((old / "ninja.exe").read_bytes(), b"old")
            out = download_and_install_tool(spec, root)
            self.assertEqual((Path(out) / "ninja.exe").read_bytes(), b"new")
            self.assertFalse(any(p.name.startswith("_old_") for p in root.iterdir()))


def _make_fake_hpm_sdk(root: Path) -> HpmSdkInstallation:
    """最小 sdk_env：两块板卡（一块带 SDRAM 双核、一块不带）+ 三个例程 + cmd_params.yaml。"""
    sdk = root / "hpm_sdk"
    for name, soc, series, ocd_soc, probe, ram, feats in (
        ("evk_big", "HPMBIG", "HPMB", "hpmbig-dual-core", "cmsis_dap", "sdram", ["board_sdram", "board_lcd"]),
        ("evk_small", "HPMSMALL", "HPMS", "hpmsmall", "ft2232", "", []),
    ):
        b = sdk / "boards" / name
        b.mkdir(parents=True)
        (b / "CMakeLists.txt").write_text("", encoding="utf-8")
        ram_blk = f"    on-board-ram:\n      type: {ram}\n      size: 32M\n" if ram else ""
        feat_blk = "    feature:\n" + "".join(f"      - {f}\n" for f in feats) if feats else ""
        (b / f"{name}.yaml").write_text(
            f"board:\n    soc: {soc}\n    openocd-soc: {ocd_soc}\n    openocd-probe: {probe}\n{ram_blk}{feat_blk}"
            "    excluded_samples:\n      - samples/excluded_one\n",
            encoding="utf-8",
        )
        s = sdk / "soc" / series / soc
        s.mkdir(parents=True)
        (s / "soc_modules.list").write_text("HPMSOC_HAS_HPMSDK_GPIO=y\n" + ("HPMSOC_HAS_HPMSDK_MULTICORE=y\n" if ram else ""), encoding="utf-8")
    scripts = sdk / "boards" / "openocd" / "soc"
    scripts.mkdir(parents=True)
    for cfg in ("hpmbig-dual-core", "hpmbig-single-core", "hpmsmall"):
        (scripts / f"{cfg}.cfg").write_text("", encoding="utf-8")
    app_cmake = "find_package(hpm-sdk REQUIRED HINTS $ENV{HPM_SDK_BASE})\nproject(x)\n"
    for rel, app_yaml, extra in (
        ("hello_world", "", {}),
        ("lcd_demo", "dependency:\n  - board_lcd || board_lcd_rgb\nexcluded_targets:\n  - flash_xip\n", {}),
        ("excluded_one", "", {}),
        ("mc/core0", "linked_project:\n  project_path: ../core1\n  build_type: sec_core_img\n", {"sdk_app_src(../common/c.c)": True}),
        ("mc/core1", "", {}),
    ):
        d = sdk / "samples" / rel
        d.mkdir(parents=True)
        (d / "CMakeLists.txt").write_text(app_cmake + "".join(f"{k}\n" for k in extra), encoding="utf-8")
        if app_yaml:
            (d / "app.yaml").write_text(app_yaml, encoding="utf-8")
    (sdk / "samples" / "mc" / "common").mkdir(parents=True)
    (sdk / "samples" / "mc" / "common" / "c.c").write_text("", encoding="utf-8")
    (sdk / "samples" / "mc" / "unrelated").mkdir()
    (root / "cmd_params.yaml").write_text(
        "hpm-build-type:\n  ram: ~\n  flash_xip: ~\n  flash_sdram_xip:\n    on-board-ram: [sdram]\n"
        "  sec_core_img:\n    feature: [multicore]\ndefault-type:\n  default: [flash_sdram_xip, flash_xip]\n",
        encoding="utf-8",
    )
    return HpmSdkInstallation(str(root), "1.13.0", str(sdk), r"X:\tc", "", "", "", "", r"X:\ocd.exe", str(sdk / "boards" / "openocd"), r"X:\ninja.exe")


class TestHpmBoardsAndBuildType(unittest.TestCase):
    """回归：HPM 配置必须显式传 HPM_BUILD_TYPE（否则 SDK 默认 ram，掉电重启程序丢失）；板卡来自 SDK。"""

    def test_boards_build_types_and_samples(self) -> None:
        from core.hpm_board import available_build_types, default_build_type, list_hpm_boards, list_hpm_samples, load_build_type_rules

        with tempfile.TemporaryDirectory() as td:
            sdk = _make_fake_hpm_sdk(Path(td))
            boards = {b.name: b for b in list_hpm_boards(sdk.hpm_sdk_base)}
            self.assertEqual(set(boards), {"evk_big", "evk_small"})
            rules = load_build_type_rules(sdk.root_dir)
            big, small = boards["evk_big"], boards["evk_small"]
            self.assertEqual(available_build_types(big, rules, sdk.hpm_sdk_base), ["ram", "flash_xip", "flash_sdram_xip"])
            self.assertEqual(default_build_type(big, rules, available_build_types(big, rules, sdk.hpm_sdk_base)), "flash_sdram_xip")
            # 无 SDRAM 的板卡不能选 flash_sdram_xip，默认回落 flash_xip
            self.assertEqual(default_build_type(small, rules, available_build_types(small, rules, sdk.hpm_sdk_base)), "flash_xip")
            # app.yaml excluded_targets 生效
            self.assertNotIn("flash_xip", available_build_types(big, rules, sdk.hpm_sdk_base, ["flash_xip"]))

            by_big = {s.name: s for s in list_hpm_samples(sdk.hpm_sdk_base, big)}
            by_small = {s.name: s for s in list_hpm_samples(sdk.hpm_sdk_base, small)}
            self.assertNotIn("mc/core1", by_big)  # 第二核工程默认隐藏
            self.assertTrue(by_big["lcd_demo"].supported)
            self.assertFalse(by_small["lcd_demo"].supported)  # 缺 board_lcd
            self.assertFalse(by_big["excluded_one"].supported)

    def test_generated_tasks_pass_build_type(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdk = _make_fake_hpm_sdk(Path(td) / "env")
            proj = Path(td) / "proj"
            proj.mkdir()
            files = generate_hpm_vscode_project_config(proj, sdk, "evk_big")
            self.assertEqual(files["build_type"], "flash_sdram_xip")
            settings = parse_jsonc(Path(files["settings"]).read_text(encoding="utf-8"))
            self.assertEqual(settings["cmake.configureSettings"]["HPM_BUILD_TYPE"], "flash_sdram_xip")
            self.assertEqual(settings["cmake.configureSettings"]["BOARD"], "evk_big")
            tasks = parse_jsonc(Path(files["tasks"]).read_text(encoding="utf-8"))["tasks"]
            cfg = next(t for t in tasks if "Configure" in t["label"])
            build = next(t for t in tasks if t["label"] == "HPM: Build")
            flash = next(t for t in tasks if "Flash" in t["label"])
            for t in (cfg, build):
                self.assertIn("'-DHPM_BUILD_TYPE=flash_sdram_xip'", t["command"])
            self.assertIn("build.ninja", build["command"])  # 首次编译自动配置
            # 单核调试优先用 single-core 脚本，下载器默认取板卡 yaml
            self.assertIn("soc/hpmbig-single-core.cfg", flash["args"])
            self.assertIn("probes/cmsis_dap.cfg", flash["args"])
            # 显式指定编译类型与下载器
            files = generate_hpm_vscode_project_config(proj, sdk, "evk_small", probe_label="J-Link", build_type="ram")
            tasks = parse_jsonc(Path(files["tasks"]).read_text(encoding="utf-8"))["tasks"]
            flash = next(t for t in tasks if "Flash" in t["label"])
            self.assertIn("probes/jlink.cfg", flash["args"])
            self.assertIn("soc/hpmsmall.cfg", flash["args"])
            # 旧版 chip_key 仍可用，且不再落到 ram
            self.assertEqual(generate_hpm_vscode_project_config(proj, sdk, "HPM6750 (单核 / EVK2)")["build_type"], "flash_xip")

    def test_create_project_copies_referenced_dirs(self) -> None:
        from core.hpm_board import create_hpm_project, list_hpm_boards, list_hpm_samples

        with tempfile.TemporaryDirectory() as td:
            sdk = _make_fake_hpm_sdk(Path(td) / "env")
            big = next(b for b in list_hpm_boards(sdk.hpm_sdk_base) if b.name == "evk_big")
            mc = next(s for s in list_hpm_samples(sdk.hpm_sdk_base, big) if s.name == "mc/core0")
            out = Path(td) / "out"
            proj = create_hpm_project(sdk.hpm_sdk_base, out, "my_mc", mc)
            self.assertEqual(proj, out / "my_mc" / "core0")
            self.assertTrue((out / "my_mc" / "common" / "c.c").is_file())
            self.assertTrue((out / "my_mc" / "core1" / "CMakeLists.txt").is_file())
            self.assertFalse((out / "my_mc" / "unrelated").exists())
            with self.assertRaises(FileExistsError):
                create_hpm_project(sdk.hpm_sdk_base, out, "my_mc", mc)
            blank = create_hpm_project(sdk.hpm_sdk_base, out, "blank", None)
            self.assertIn("find_package(hpm-sdk", (blank / "CMakeLists.txt").read_text(encoding="utf-8"))
            with self.assertRaises(ValueError):
                create_hpm_project(sdk.hpm_sdk_base, out, "../escape", None)
            # 双核例程强制使用 dual-core 脚本
            files = generate_hpm_vscode_project_config(proj, sdk, big)
            flash = next(t for t in parse_jsonc(Path(files["tasks"]).read_text(encoding="utf-8"))["tasks"] if "Flash" in t["label"])
            self.assertIn("soc/hpmbig-dual-core.cfg", flash["args"])


class TestHpmPinsAndProjectFlow(unittest.TestCase):
    """引脚文件 → pinmux.c、板卡方案导入、新建工程（板卡复制 + 中间件 + 战队模板）。"""

    def _fake_soc(self, sdk: Path) -> None:
        d = sdk / "soc" / "HPMB" / "HPMBIG"
        (d / "hpm_iomux.h").write_text(
            "#define IOC_PB15_FUNC_CTL_CAN0_TXD 7\n#define IOC_PB17_FUNC_CTL_CAN0_RXD 7\n"
            "#define IOC_PD27_FUNC_CTL_SPI0_SCLK 5\n#define IOC_PD26_FUNC_CTL_SPI0_MISO 5\n#define IOC_PD22_FUNC_CTL_SPI0_CSN 5\n"
            "#define IOC_PA05_FUNC_CTL_I2C0_SDA 3\n#define IOC_PA06_FUNC_CTL_I2C0_SCL 3\n#define IOC_PC01_FUNC_CTL_PWM0_P_0 16\n"
            "#define IOC_PZ04_FUNC_CTL_UART0_TXD 2\n#define BIOC_PZ04_FUNC_CTL_SOC_PZ_04 3\n",
            encoding="utf-8",
        )
        (d / "hpm_soc_ip.h").write_text(
            "#define HPM_CAN0 ((CAN_Type *) 1)\n#define HPM_SPI0 ((SPI_Type *) 1)\n#define HPM_I2C0 ((I2C_Type *) 1)\n"
            "#define HPM_PWM0 ((PWM_Type *) 1)\n#define HPM_UART0 ((UART_Type *) 1)\n#define HPM_BIOC ((IOC_Type *) 1)\n",
            encoding="utf-8",
        )

    def _board(self, root: Path) -> Path:
        b = root / "teamboard"
        b.mkdir(parents=True)
        (b / "board.h").write_text('#include "pinmux.h"\n#define BOARD_CONSOLE_BASE HPM_UART0\n', encoding="utf-8")
        (b / "board.c").write_text('#include "board.h"\nvoid board_init(void) { init_led_pins(); }\n', encoding="utf-8")
        (b / "pinmux.h").write_text(
            '#include "board.h"\n#define SPI0_SCLK IOC_PAD_PD27\n#define LED_R IOC_PAD_PA03\n'
            "void init_spi_pins(SPI_Type *ptr);\nvoid init_led_pins(void);\n",
            encoding="utf-8",
        )
        (b / "pinmux.c").write_text(
            '#include "pinmux.h"\n'
            "void init_spi_pins(SPI_Type *ptr)\n{\n    if (ptr == HPM_SPI0)\n    {\n"
            "        // HPM_IOC->PAD[IOC_PAD_PD22].FUNC_CTL = IOC_PD22_FUNC_CTL_SPI0_CSN;\n"
            "        HPM_IOC->PAD[SPI0_SCLK].FUNC_CTL = IOC_PD27_FUNC_CTL_SPI0_SCLK | IOC_PAD_FUNC_CTL_LOOP_BACK_SET(1);\n"
            "        HPM_IOC->PAD[SPI0_SCLK].PAD_CTL = IOC_PAD_PAD_CTL_DS_SET(6);\n    }\n}\n\n"
            "/* LED { 不由引脚文件生成 } */\nvoid init_led_pins(void)\n{\n    HPM_IOC->PAD[LED_R].FUNC_CTL = 0; /* } */\n}\n",
            encoding="utf-8",
        )
        return b

    def test_signal_formats(self) -> None:
        from core.hpm_pinmux import _split_signal

        for raw, want in (
            ("I2C.I2C0.SDA", ("I2C", "I2C0", "I2C0_SDA")),
            ("PWM.PWM0.P[0]", ("PWM", "PWM0", "PWM0_P_0")),
            ("GPIO.GPIO.A[00]", ("GPIO", "GPIO", "GPIO_A_00")),
            ("MCAN3.D.RXD", ("MCAN", "MCAN3", "MCAN3_RXD")),
            ("SPI1.A.CS[1]", ("SPI", "SPI1", "SPI1_CS_1")),
            ("GPIO.A.E[30]", ("GPIO", "GPIO", "GPIO_E_30")),
            ("UART13.A.TXD", ("UART", "UART13", "UART13_TXD")),
        ):
            self.assertEqual(_split_signal(raw), want, raw)

    def test_generate_pinmux_keeps_handwritten_parts(self) -> None:
        from core.hpm_pinmux import generate_pinmux, parse_hpmpc

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sdk = _make_fake_hpm_sdk(root / "env")
            self._fake_soc(Path(sdk.hpm_sdk_base))
            b = self._board(root)
            hp = root / "pins.hpmpc"
            hp.write_text(json.dumps({
                "socName": "HPMBIG", "packageName": "BGA", "selectFunctionName": "init_pins",
                "functions": {"init_pins": {"selectPins": {
                    "PB15": {"signal": "CAN.CAN0.TXD"}, "PB17": {"signal": "CAN.CAN0.RXD"},
                    "PD22": {"signal": "SPI.SPI0.CSN"}, "PD27": {"signal": "SPI.SPI0.SCLK"},
                    "PA05": {"signal": "I2C.I2C0.SDA"}, "PA06": {"signal": "I2C.I2C0.SCL"},
                    "PZ04": {"signal": "UART.UART0.TXD"}, "PA03": {"signal": "GPIO.GPIO.A[03]"},
                }}},
                "userLabels": {"PB15": "CAN0_TXD", "PA03": "LED_R"},
            }), encoding="utf-8")
            r = generate_pinmux(parse_hpmpc(hp), b, sdk.hpm_sdk_base, "HPMBIG")
            c = r.pinmux_c
            self.assertEqual(r.generated_functions, ["init_can_pins", "init_uart_pins", "init_spi_pins", "init_i2c_pins"])
            self.assertIn("init_led_pins", r.kept_functions)
            self.assertIn("HPM_IOC->PAD[LED_R].FUNC_CTL = 0; /* } */", c)  # 注释里的大括号不影响截取
            self.assertIn("// HPM_IOC->PAD[IOC_PAD_PD22].FUNC_CTL = IOC_PD22_FUNC_CTL_SPI0_CSN;", c)  # 注释掉的片选保持
            self.assertIn("IOC_PD27_FUNC_CTL_SPI0_SCLK | IOC_PAD_FUNC_CTL_LOOP_BACK_SET(1);", c)  # 手改标志保留
            self.assertIn("HPM_IOC->PAD[SPI0_SCLK].PAD_CTL = IOC_PAD_PAD_CTL_DS_SET(6);", c)
            self.assertIn("HPM_IOC->PAD[CAN0_TXD].FUNC_CTL = IOC_PB15_FUNC_CTL_CAN0_TXD;", c)
            self.assertIn("IOC_PA06_FUNC_CTL_I2C0_SCL | IOC_PAD_FUNC_CTL_LOOP_BACK_MASK", c)
            self.assertIn("HPM_BIOC->PAD[IOC_PAD_PZ04].FUNC_CTL = BIOC_PZ04_FUNC_CTL_SOC_PZ_04;", c)
            self.assertNotIn("while (1)", c)
            self.assertIn("#define CAN0_TXD IOC_PAD_PB15", r.pinmux_h)
            self.assertIn("#define LED_R IOC_PAD_PA03", r.pinmux_h)
            self.assertIn("void init_can_pins(CAN_Type *ptr);", r.pinmux_h)
            # SDK 里没有的引脚功能直接报错，不生成编不过的代码
            bad = json.loads(hp.read_text(encoding="utf-8"))
            bad["functions"]["init_pins"]["selectPins"]["PA05"] = {"signal": "I2C.I2C0.SCL"}
            hp.write_text(json.dumps(bad), encoding="utf-8")
            with self.assertRaises(ValueError):
                generate_pinmux(parse_hpmpc(hp), b, sdk.hpm_sdk_base, "HPMBIG")
            with self.assertRaises(ValueError):
                generate_pinmux(parse_hpmpc(root / "pins.hpmpc"), b, sdk.hpm_sdk_base, "HPM5361")

    def test_board_import_and_project_flow(self) -> None:
        import core.hpm_board_lib as L
        from core.hpm_project import create_project, plan_team_template

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sdk = _make_fake_hpm_sdk(root / "env")
            b = self._board(root / "src")
            (b / "hpm.hpmpc").write_text(json.dumps({"socName": "HPMBIG", "functions": {"init_pins": {"selectPins": {}}}}), encoding="utf-8")
            cfg = Path(sdk.hpm_sdk_base) / "samples/rtos/freertos/freertos_hello/src"
            cfg.mkdir(parents=True)
            (cfg / "FreeRTOSConfig.h").write_text("#define configTOTAL_HEAP_SIZE 8192\n", encoding="utf-8")
            lib_root = root / "lib"
            res = L.import_board_dir(b, sdk.hpm_sdk_base, name="wpie_big", dest_root=lib_root)
            d = Path(res.board.board_dir)
            for f in ("wpie_big.yaml", "CMakeLists.txt", "pinmux.c", "hpm.hpmpc"):
                self.assertTrue((d / f).is_file(), f)
            self.assertEqual(res.board.soc, "HPMBIG")
            self.assertTrue(any("补齐" in n for n in res.notes))
            with self.assertRaises(FileExistsError):
                L.import_board_dir(b, sdk.hpm_sdk_base, name="wpie_big", dest_root=lib_root)
            with self.assertRaises(ValueError):
                L.validate_board_name("1bad")
            found = L.find_board_dirs(root / "src")
            self.assertEqual([c.name for c in found], ["teamboard"])

            out = root / "out"
            pr = create_project(sdk.hpm_sdk_base, res.board, out, "app1", source="blank", middleware=["freertos"])
            cm = (pr.project_dir / "CMakeLists.txt").read_text(encoding="utf-8")
            self.assertTrue((pr.project_dir / "boards" / "wpie_big" / "wpie_big.yaml").is_file())
            self.assertLess(cm.index("set(BOARD wpie_big)"), cm.index("find_package(hpm-sdk"))
            self.assertLess(cm.index("set(CONFIG_FREERTOS 1)"), cm.index("find_package(hpm-sdk"))
            self.assertIn("sdk_inc(inc)", cm)
            self.assertTrue((pr.project_dir / "inc" / "FreeRTOSConfig.h").is_file())
            self.assertIn("vTaskStartScheduler", (pr.project_dir / "src" / "main.c").read_text(encoding="utf-8"))
            # 战队模板：缺子模块时报错；补上库目录后复制兄弟目录
            repo = root / "team"
            (repo / "app").mkdir(parents=True)
            (repo / "app" / "CMakeLists.txt").write_text(
                "set(CONFIG_FREERTOS 1)\nfind_package(hpm-sdk REQUIRED HINTS $ENV{HPM_SDK_BASE})\nproject(x)\nsdk_app_src(../teamlib/a.c)\n", encoding="utf-8"
            )
            (repo / "teamlib").mkdir()  # 子模块没拉取：空目录
            self.assertIn("teamlib", plan_team_template(repo / "app").missing)
            other = root / "other" / "teamlib"
            other.mkdir(parents=True)
            (other / "a.c").write_text("int a;\n", encoding="utf-8")
            plan = plan_team_template(repo / "app", [root / "other"])
            self.assertEqual(plan.sibling_sources["teamlib"], other)
            pr2 = create_project(sdk.hpm_sdk_base, res.board, out, "team1", source="template", template_dir=repo / "app", lib_dirs=[root / "other"], middleware=["freertos"])
            self.assertTrue((out / "team1" / "teamlib" / "a.c").is_file())
            cm2 = (pr2.project_dir / "CMakeLists.txt").read_text(encoding="utf-8")
            self.assertEqual(cm2.count("set(CONFIG_FREERTOS 1)"), 1)  # 模板已开启的中间件不重复添加
            with self.assertRaises(FileExistsError):
                create_project(sdk.hpm_sdk_base, res.board, out, "team1", source="blank")


class TestSesToCmakeConversion(unittest.TestCase):
    """老 SES 双核工程（.emProject + 工程内 sdk_support）→ CMake 工程。"""

    def _ses_repo(self, root: Path) -> Path:
        repo = root / "team"
        proj = repo / "fw"
        for d in ("app/core0", "app/core1", "task", "sdk_support/boards/myboard", "sdk_support/middleware/FreeRTOS/Source",
                  "sdk_support/middleware/cherryusb/core", "sdk_support/config"):
            (proj / d).mkdir(parents=True, exist_ok=True)
        (repo / "teamlib").mkdir()
        (repo / "teamlib" / "lib.c").write_text("int lib;\n", encoding="utf-8")
        for f, body in (("app/core0/main.c", "int main(void){return hpm_dsp_cos_f32(0.0f) > 0;}\n"), ("app/core0/sec_core_img.c", "const unsigned char sec_core_img[1];\n"),
                        ("app/core1/main.c", "int main(void){return 0;}\n"), ("task/t.c", "int t;\n"),
                        ("sdk_support/middleware/FreeRTOS/Source/tasks.c", ""), ("sdk_support/middleware/cherryusb/core/usbd_core.c", ""),
                        ("sdk_support/middleware/cherryusb/core/usbd_core.h", "old api\n"), ("sdk_support/config/FreeRTOSConfig.h", ""),
                        ("sdk_support/boards/myboard/board.c", ""), ("sdk_support/boards/myboard/board.h", ""), ("sdk_support/boards/myboard/pinmux.c", "")):
            (proj / f).write_text(body, encoding="utf-8")

        def emp(name: str, files: list[str], ld: str, defs: str, post: str = "") -> None:
            items = "".join(f'<file file_name="{f}" />' for f in files)
            (proj / f"{name}.emProject").write_text(
                f'<solution Name="{name}"><configuration Name="Common" link_symbol_definitions="_flash_size=8M" />'
                f'<project Name="{name}"><configuration Name="Common" c_preprocessor_definitions="{defs}" '
                f'c_user_include_directories="app/{name};task;../teamlib;sdk_support/config" heap_size="0x4000" stack_size="0x2000" '
                f'rv_architecture="rv32gc" rv_abi="ilp32d" c_additional_options="-Wall;-g" post_build_command="{post}" '
                f'gdb_server_command_line="openocd -f $(ProjectDir)/SDK_Support/boards/openocd/probes/cmsis_dap.cfg" '
                f'link_linker_script_file="$(ProjectDir)/SDK_Support/soc/X/toolchains/segger/{ld}.icf" />'
                f'<folder Name="src">{items}</folder></project></solution>',
                encoding="utf-8",
            )

        common = ["task/t.c", "../teamlib/lib.c", "sdk_support/middleware/FreeRTOS/Source/tasks.c", "sdk_support/boards/myboard/board.c"]
        emp("core0", ["app/core0/main.c", "app/core0/sec_core_img.c", "sdk_support/middleware/cherryusb/core/usbd_core.c", *common], "flash_xip",
            "CONFIG_FREERTOS=1;FLASH_XIP=1;HPM_EN_MATH_DSP_LIB=1;MY_DEF=2")
        emp("core1", ["app/core1/main.c", *common], "ram_core1", "CONFIG_FREERTOS=1;BOARD_RUNNING_CORE=HPM_CORE1",
            "python bin2c.py core1.bin sec_core_img &gt; $(ProjectDir)/App/core0/sec_core_img.c")
        return proj

    def test_plan_and_convert(self) -> None:
        from core.hpm_project import find_ses_main_project
        from core.hpm_ses_convert import convert_ses_project, plan_ses_project

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sdk = _make_fake_hpm_sdk(root / "env")
            (Path(sdk.hpm_sdk_base) / "middleware/cherryusb/core").mkdir(parents=True)
            (Path(sdk.hpm_sdk_base) / "middleware/cherryusb/core/usbd_core.h").write_text("new api\n", encoding="utf-8")
            proj = self._ses_repo(root)
            self.assertEqual(find_ses_main_project(proj), proj / "core0.emProject")
            with self.assertRaises(ValueError):
                plan_ses_project(proj / "core1.emProject", sdk.hpm_sdk_base)
            plan = plan_ses_project(proj / "core0.emProject", sdk.hpm_sdk_base)
            self.assertEqual(plan.core0.build_type, "flash_xip")
            self.assertEqual(plan.core1.build_type, "sec_core_img")
            self.assertEqual(plan.board_dir.name, "myboard")
            self.assertIn("FreeRTOS", plan.sdk_switches)
            self.assertIn("middleware/cherryusb", plan.vendor)  # 工程自带 CherryUSB 与 SDK 不同 → 沿用
            self.assertEqual(plan.dsp_fallback, ["riscv_dsp_cos_f32"])
            self.assertEqual(sorted(d.name for d in plan.copy_dirs), ["fw", "teamlib"])

            out = root / "out"
            p0, notes = convert_ses_project(plan, out)
            cm = (p0 / "CMakeLists.txt").read_text(encoding="utf-8")
            self.assertIn("set(CONFIG_FREERTOS 1)", cm)
            self.assertNotIn("CONFIG_CHERRYUSB", cm)
            self.assertIn("sdk_app_src(ses_sdk/middleware/cherryusb/core/usbd_core.c)", cm)
            self.assertIn("sdk_app_src(../teamlib/lib.c)", cm)
            self.assertIn("sdk_app_src(app/core0/sec_core_img.c)", cm)
            self.assertIn("sdk_compile_definitions(-DMY_DEF=2)", cm)
            self.assertNotIn("-DFLASH_XIP", cm)  # SDK 自己会加
            self.assertIn("set(RV_ARCH rv32imafdc)", cm)
            self.assertIn("set(STACK_SIZE 0x2000)", cm)
            self.assertIn("sdk_app_src(ses_sdk/toolbox_dsp_compat.c)", cm)
            self.assertNotIn("tasks.c", cm)  # FreeRTOS 改用 SDK
            self.assertFalse([ln for ln in cm.splitlines() if ln.startswith("sdk_app_src") and "board.c" in ln])  # 板卡由板卡方案提供
            self.assertTrue((p0 / "ses_sdk/config/FreeRTOSConfig.h").is_file())
            self.assertFalse((p0 / "sdk_support").exists())
            self.assertFalse((p0 / "app.yaml").exists())  # 不登记 linked_project：core1 编不过时不拖累 core0
            c1 = (p0 / "core1" / "CMakeLists.txt").read_text(encoding="utf-8")
            self.assertIn('set(HPM_BUILD_TYPE "sec_core_img")', c1)
            self.assertIn("../app/core0/sec_core_img.c", c1)
            self.assertNotIn("BOARD_RUNNING_CORE", c1)  # 板卡 CMakeLists 按 BUILD_FOR_SECONDARY_CORE 设置
            self.assertTrue((out / "teamlib" / "lib.c").is_file())
            self.assertTrue(any("第二核" in n for n in notes))


class TestUnifiedKeybindings(unittest.TestCase):
    """统一快捷键：编译 / 编译并烧录 / 编译+烧录+调试，可改键、查冲突、保留注释。"""

    def test_conflicts_and_apply(self) -> None:
        from core.keybind import FLASH_TASK_LABEL, apply_keys, current_keys, find_conflicts, normalize_key, validate_key_format

        self.assertEqual(normalize_key("Shift+Ctrl+F5"), "ctrl+shift+f5")
        for bad in ("a", "shift+a", "ctrl", "ctrl+k ctrl+s", ""):
            with self.assertRaises(ValueError):
                validate_key_format(bad)
        with tempfile.TemporaryDirectory() as td:
            kb = Path(td) / "keybindings.json"
            ext = Path(td) / "ext" / "pub.myext-1.0.0"
            ext.mkdir(parents=True)
            (ext / "package.json").write_text(json.dumps({"displayName": "MyExt", "contributes": {"keybindings": [{"key": "f9", "command": "myext.go"}]}}), encoding="utf-8")
            kb.write_text(
                '// 我的快捷键\n[\n    {"key": "ctrl+alt+a", "command": "editor.action.formatDocument"}, // 格式化\n'
                '    {"key": "f8", "command": "workbench.action.tasks.runTask", "args": "Flash (OpenOCD DAP-Link)"},\n'
                '    {"key": "f7", "command": "workbench.action.tasks.build"}\n]\n',
                encoding="utf-8",
            )
            mgr = BackupManager(Path(td) / "b")
            levels = lambda key, act, others=None: [c.level for c in find_conflicts(key, act, kb, ext.parent, others)]  # noqa: E731
            self.assertEqual(levels("ctrl+alt+a", "build"), ["block"])  # 用户自己的绑定
            self.assertEqual(levels("ctrl+s", "flash"), ["block"])  # 系统常用键
            self.assertIn("override", levels("f9", "flash"))  # VS Code 默认 + 插件
            self.assertEqual(levels("f8", "flash"), ["override"])  # 工具箱旧绑定不算冲突，只剩 VS Code 默认
            self.assertEqual(levels("f5", "debug"), [])  # VS Code 自带同功能键
            self.assertEqual(levels("f7", "flash", {"build": "f7"}), ["block", "override"])  # 与另一功能重复

            self.assertEqual(current_keys(kb)["flash"], "f8")  # 旧版 F8 绑定被识别
            _, msgs, kept = apply_keys(kb, {"build": "ctrl+shift+b", "flash": "ctrl+alt+f9", "debug": "f5"}, mgr, ext.parent)
            self.assertTrue(kept)
            text = kb.read_text(encoding="utf-8")
            self.assertIn("// 我的快捷键", text)
            self.assertIn("// 格式化", text)
            data = read_jsonc_file(kb)
            self.assertIn({"key": "ctrl+alt+a", "command": "editor.action.formatDocument"}, data)
            self.assertFalse([x for x in data if x.get("key") in ("f7", "f8")])  # 旧绑定已移除
            self.assertIn({"key": "ctrl+alt+f9", "command": "workbench.action.tasks.runTask", "args": FLASH_TASK_LABEL}, data)
            self.assertFalse([x for x in data if x.get("command") in ("workbench.action.tasks.build", "workbench.action.debug.start")])  # 自带键不写
            self.assertEqual(current_keys(kb), {"build": "ctrl+shift+b", "flash": "ctrl+alt+f9", "debug": "f5"})
            # 再改回默认：只留一套，不重复
            apply_keys(kb, {"build": "f7", "flash": "f8", "debug": "f5"}, mgr, ext.parent)
            data = read_jsonc_file(kb)
            self.assertEqual(sum(1 for x in data if x.get("args") == FLASH_TASK_LABEL), 1)
            self.assertEqual([x["key"] for x in data if x.get("command") == "workbench.action.tasks.build"], ["f7"])
            with self.assertRaises(ValueError):
                apply_keys(kb, {"build": "ctrl+alt+a", "flash": "f8", "debug": "f5"}, mgr, ext.parent)

    def test_generated_projects_have_flash_task_and_hpm_download(self) -> None:
        from core.keybind import FLASH_TASK_LABEL

        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "stm"
            proj.mkdir()
            (proj / "CMakeLists.txt").write_text("project(x)\n", encoding="utf-8")
            t, _ = generate_vscode_tasks_and_launch(proj, "x", r"X:\o.exe", "target/stm32f4x.cfg", probe_type="stlink")
            tasks = {x["label"]: x for x in parse_jsonc(t.read_text(encoding="utf-8"))["tasks"]}
            self.assertEqual(tasks[FLASH_TASK_LABEL]["dependsOn"], "Flash (OpenOCD ST-Link)")

            sdk = _make_fake_hpm_sdk(Path(td) / "env")
            hp = Path(td) / "hpm"
            hp.mkdir()
            files = generate_hpm_vscode_project_config(hp, sdk, "evk_big")
            tasks = {x["label"]: x for x in parse_jsonc(Path(files["tasks"]).read_text(encoding="utf-8"))["tasks"]}
            self.assertEqual(tasks[FLASH_TASK_LABEL]["dependsOn"], "HPM: Flash (OpenOCD)")
            cfg = parse_jsonc(Path(files["launch"]).read_text(encoding="utf-8"))["configurations"][0]
            self.assertEqual(cfg["imageAndSymbols"]["imageFileName"], cfg["program"])  # F5 下载程序
            self.assertEqual(cfg["preLaunchTask"], "HPM: Build")


class TestPinTable(unittest.TestCase):
    """工具箱内置引脚表：可选引脚来自 SDK，冲突检查，改引脚后生成 pinmux.c。"""

    def test_options_conflicts_and_apply(self) -> None:
        from core.hpm_pintable import apply_pin_table, check_selection, load_pin_table, selection_differs

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sdk = _make_fake_hpm_sdk(root / "env")
            TestHpmPinsAndProjectFlow._fake_soc(self, Path(sdk.hpm_sdk_base))
            # 让 CAN0_TXD 有两个可选引脚
            iom = Path(sdk.hpm_sdk_base) / "soc/HPMB/HPMBIG/hpm_iomux.h"
            iom.write_text(iom.read_text(encoding="utf-8") + "#define IOC_PA17_FUNC_CTL_CAN0_TXD 7\n", encoding="utf-8")
            b = TestHpmPinsAndProjectFlow._board(self, root / "src")
            pm = b / "pinmux.c"
            pm.write_text(pm.read_text(encoding="utf-8").replace(
                "void init_spi_pins",
                "void init_can_pins(CAN_Type *ptr)\n{\n    if (ptr == HPM_CAN0)\n    {\n"
                "        HPM_IOC->PAD[IOC_PAD_PB15].FUNC_CTL = IOC_PB15_FUNC_CTL_CAN0_TXD;\n"
                "        HPM_IOC->PAD[IOC_PAD_PB17].FUNC_CTL = IOC_PB17_FUNC_CTL_CAN0_RXD;\n    }\n}\n\nvoid init_spi_pins", 1), encoding="utf-8")
            t = load_pin_table(b, sdk.hpm_sdk_base, "HPMBIG")
            self.assertEqual(t.options["CAN0"]["TXD"], ["PA17", "PB15"])
            self.assertEqual(t.assigned[("CAN0", "TXD")], "PB15")
            self.assertIn(("SPI0", "CSN"), t.commented)
            self.assertEqual(t.other_use.get("PA03"), "init_led_pins")
            sel = dict(t.assigned)
            self.assertEqual([x for x in check_selection(t, sel) if x.level == "error"], [])
            self.assertFalse(selection_differs(t, sel))
            bad = dict(sel)
            bad[("SPI0", "SCLK")] = "PB15"  # 不是 SPI 能用的引脚，且与 CAN0 重复
            self.assertTrue([x for x in check_selection(t, bad) if x.level == "error"])
            sel[("CAN0", "TXD")] = "PA17"
            self.assertTrue(selection_differs(t, sel))
            res = apply_pin_table(t, sel, sdk.hpm_sdk_base)
            c = (b / "pinmux.c").read_text(encoding="utf-8")
            self.assertIn("IOC_PA17_FUNC_CTL_CAN0_TXD", c)
            self.assertNotIn("IOC_PB15_FUNC_CTL_CAN0_TXD", c)
            self.assertIn("// HPM_IOC->PAD[IOC_PAD_PD22].FUNC_CTL = IOC_PD22_FUNC_CTL_SPI0_CSN;", c)  # 注释掉的片选保持
            self.assertIn("IOC_PAD_FUNC_CTL_LOOP_BACK_SET(1)", c)  # SPI SCLK 手改标志保留
            self.assertIn("init_led_pins", c)
            self.assertTrue(any("PB15 → PA17" in a for a in res.added))
            self.assertEqual(res.removed, [])

    def test_new_project_writes_pins_only_into_project(self) -> None:
        import core.hpm_board_lib as L
        from core.hpm_pintable import load_pin_table
        from core.hpm_project import create_project, find_project_board

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sdk = _make_fake_hpm_sdk(root / "env")
            TestHpmPinsAndProjectFlow._fake_soc(self, Path(sdk.hpm_sdk_base))
            b = TestHpmPinsAndProjectFlow._board(self, root / "src")
            lib = L.import_board_dir(b, sdk.hpm_sdk_base, name="wpie_big", soc="HPMBIG", dest_root=root / "lib").board
            self.assertEqual(L.board_source_hash(b), L.read_board_note(lib.board_dir)["source_hash"])
            t = load_pin_table(lib.board_dir, sdk.hpm_sdk_base, "HPMBIG")
            sel = dict(t.assigned)
            sel[("I2C0", "SCL")] = "PA06"
            sel[("I2C0", "SDA")] = "PA05"
            before = (Path(lib.board_dir) / "pinmux.c").read_text(encoding="utf-8")
            pr = create_project(sdk.hpm_sdk_base, lib, root / "out", "p1", source="blank", pin_table=t, pin_selection=sel)
            proj_pm = (pr.project_dir / "boards/wpie_big/pinmux.c").read_text(encoding="utf-8")
            self.assertIn("IOC_PA06_FUNC_CTL_I2C0_SCL", proj_pm)
            self.assertEqual((Path(lib.board_dir) / "pinmux.c").read_text(encoding="utf-8"), before)  # 板卡方案不被改动
            self.assertEqual(find_project_board(pr.project_dir), pr.project_dir / "boards/wpie_big")


class TestReadinessHonorsVSCodeSettings(unittest.TestCase):
    """回归：clangd.path / cortex-debug.openocdPath 已在 VS Code 指定时，卡片不应再报「注意」。"""

    def _report(self, tools):
        from core.env_scanner import CubeMXInfo, EnvironmentReport, KeilInfo, ProxyConfig, VSCodePaths

        return EnvironmentReport(
            vscode=VSCodePaths(found=True), keil=KeilInfo(found=False), proxy=ProxyConfig(),
            user_path_entries=[], machine_path_entries=[], tools=tools, probes=[], com_ports=[],
            cubemx=CubeMXInfo(found=False),
        )

    def test_settings_path_makes_ready(self) -> None:
        from core.env_scanner import ToolCandidate, ToolCheckResult

        cl_path = r"C:\x\clangd.exe"
        good_ocd, hpm_ocd = r"E:\Tools\openocd\bin\openocd.exe", r"E:\sdk_env\tools\openocd\openocd.exe"
        tools = [
            ToolCheckResult("clangd", "clangd.exe", True, cl_path, "clangd 23", "warning", ["未加入 PATH"],
                            [ToolCandidate(cl_path, "VS Code Settings", "clangd 23")]),
            ToolCheckResult("openocd", "openocd.exe", True, hpm_ocd, "", "conflict", ["裁剪版冲突"],
                            [ToolCandidate(hpm_ocd, "Machine PATH", status="conflict", active=True),
                             ToolCandidate(good_ocd, "User PATH", status="ok")]),
        ]
        rows = {n: (s, d) for n, s, d in compute_readiness_summary(self._report(tools))}
        self.assertEqual(rows["代码补全"][0], "warn")
        self.assertEqual(rows["OpenOCD"][0], "warn")

        tools[0].settings_path = cl_path
        tools[1].settings_path = good_ocd
        rows = {n: (s, d) for n, s, d in compute_readiness_summary(self._report(tools))}
        self.assertEqual(rows["代码补全"][0], "ok")
        self.assertEqual(rows["OpenOCD"][0], "ok")

        # VS Code 指定的是裁剪版时仍然要提示
        tools[1].settings_path = hpm_ocd
        rows = {n: (s, d) for n, s, d in compute_readiness_summary(self._report(tools))}
        self.assertEqual(rows["OpenOCD"][0], "warn")


def _git_ok() -> bool:
    return shutil.which("git") is not None


def _g(cwd: Path, *args: str) -> str:
    import subprocess

    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    r = subprocess.run(["git", "-c", "protocol.file.allow=always", *args], cwd=cwd, capture_output=True, text=True, env=env)
    if r.returncode != 0:
        raise RuntimeError(r.stderr)
    return r.stdout.strip()


class TestTeamLibsAndBoardGuards(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="tbx_teamlib_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_guard_external_includes(self) -> None:
        from core.hpm_board_lib import guard_external_includes

        d = self.tmp / "b"
        d.mkdir()
        (d / "board.c").write_text('#include "board.h"\n#include "hpm_uart_drv.h"\n#include "referee.h"\nint x;\n', encoding="utf-8")
        (d / "board.h").write_text("#pragma once\n", encoding="utf-8")
        notes = guard_external_includes(d)
        text = (d / "board.c").read_text(encoding="utf-8")
        self.assertIn('#if __has_include("referee.h")', text)
        self.assertNotIn('__has_include("hpm_uart_drv.h")', text)
        self.assertTrue(notes)
        self.assertEqual(guard_external_includes(d), [])  # 幂等
        self.assertEqual(text.count("__has_include"), 1)

    def test_eval_copy_detection(self) -> None:
        from core.hpm_board_lib import looks_like_eval_copy

        for name, board_name, want in (("hpm6750evk", "hpm6750evk", True), ("hpm6750new", "hpm6750evkmini", False), ("wpie_hpm6750evk", "hpm6750evk", True)):
            d = self.tmp / name
            d.mkdir()
            (d / "board.h").write_text(f'#define BOARD_NAME "{board_name}"\n', encoding="utf-8")
            self.assertEqual(looks_like_eval_copy(d), want, name)

    @unittest.skipUnless(_git_ok(), "需要 git")
    def test_plan_and_attach_as_submodule(self) -> None:
        from core.hpm_teamlib import attach_team_libs, plan_team_libs

        # 远程库
        remote = self.tmp / "remote_lib"
        (remote / "drv").mkdir(parents=True)
        (remote / "drv" / "drv_a.c").write_text('#include "drv_a.h"\n#include "lib_config.h"\nint a;\n', encoding="utf-8")
        (remote / "drv" / "drv_a.h").write_text('#include "FreeRTOS.h"\n', encoding="utf-8")
        (remote / "drv" / "drv_unused.c").write_text("#error should not be compiled\n", encoding="utf-8")
        _g(remote, "init", "-q", "-b", "dev")
        _g(remote, "add", ".")
        _g(remote, "commit", "-qm", "init")
        # 参考仓库：子模块 mylib + CMake 工程 app/（config/lib_config.h）
        ref = self.tmp / "ref_repo"
        (ref / "app" / "config").mkdir(parents=True)
        _g(ref, "init", "-q")
        _g(ref, "submodule", "add", "-q", str(remote), "mylib")
        (ref / "app" / "config" / "lib_config.h").write_text("#define X 1\n", encoding="utf-8")
        (ref / "app" / "CMakeLists.txt").write_text(
            "find_package(hpm-sdk REQUIRED HINTS $ENV{HPM_SDK_BASE})\nproject(x)\nsdk_inc(config)\nsdk_inc(../mylib/drv)\nsdk_app_src(../mylib/drv/drv_a.c)\n",
            encoding="utf-8",
        )
        plan = plan_team_libs(ref / "app")
        self.assertEqual(list(plan.libs), ["mylib"])
        self.assertEqual(plan.sources, ["mylib/drv/drv_a.c"])
        self.assertIn("lib_config.h", plan.config_headers)
        self.assertTrue(plan.needs_freertos)
        self.assertEqual(plan.libs["mylib"].branch, "dev")
        # 新工程
        repo = self.tmp / "new"
        proj = repo
        proj.mkdir()
        (proj / "CMakeLists.txt").write_text("find_package(hpm-sdk REQUIRED HINTS $ENV{HPM_SDK_BASE})\nproject(n)\n", encoding="utf-8")
        lines, notes = attach_team_libs(plan, repo, proj)
        self.assertIn("sdk_app_src(mylib/drv/drv_a.c)", lines)
        self.assertIn("sdk_inc(team_config)", lines)
        self.assertTrue((proj / "team_config" / "lib_config.h").is_file())
        self.assertTrue((repo / "mylib" / "drv" / "drv_unused.c").is_file())  # 整个库都带上，只是不编译
        gm = (repo / ".gitmodules").read_text(encoding="utf-8")
        self.assertIn('[submodule "mylib"]', gm)
        self.assertIn("branch = dev", gm)
        status = _g(repo, "submodule", "status")
        self.assertIn(_g(remote, "rev-parse", "HEAD"), status)
        # 可以重新拉取：远程新提交后 update --remote 能拿到
        (remote / "drv" / "new.c").write_text("int n;\n", encoding="utf-8")
        _g(remote, "add", ".")
        _g(remote, "commit", "-qm", "more")
        _g(repo, "submodule", "update", "--remote", "mylib")
        self.assertTrue((repo / "mylib" / "drv" / "new.c").is_file())
        # 参考仓库的子模块没有被动过（仍指向第一次提交）
        self.assertFalse((ref / "mylib" / "drv" / "new.c").exists())


class TestBuildSummaryFormat(unittest.TestCase):
    """编译任务的固定输出格式：成功一行 0 error / N warning，失败逐行列出 error。"""

    def _run(self, inner: str) -> tuple[int, str]:
        import subprocess

        from core.vscode_workspace import ps_build_command

        d = Path(tempfile.mkdtemp(prefix="tbx_fmt_"))
        try:
            (d / "build" / "output").mkdir(parents=True)
            (d / "build" / "output" / "demo.elf").write_bytes(b"x" * 4096)
            cmd = ps_build_command(inner, "build/output/demo.elf", "T")
            self.assertNotIn("|", cmd)
            self.assertNotIn('"', cmd)
            r = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd], cwd=d, capture_output=True)
            out = r.stdout.decode("gbk", errors="replace")
            self.assertTrue((d / "build" / "last_build.log").is_file())
            return r.returncode, out
        finally:
            shutil.rmtree(d, ignore_errors=True)

    @unittest.skipUnless(os.name == "nt", "需要 Windows PowerShell")
    def test_success_one_line(self) -> None:
        rc, out = self._run("cmd /c 'echo a.c:1:1: warning: w1 & echo a.c:1:1: warning: w1 & echo b.c:2:2: warning: w2 & exit 0'")
        self.assertEqual(rc, 0)
        ok = [ln for ln in out.splitlines() if ln.startswith("[OK]")]
        self.assertEqual(len(ok), 1)
        self.assertIn("0 error，2 warning", ok[0])  # 重复的 warning 只算一次
        self.assertIn("demo.elf 4 KB", ok[0])
        self.assertNotIn("warning: w1", out)  # 成功时不刷屏

    @unittest.skipUnless(os.name == "nt", "需要 Windows PowerShell")
    def test_failure_lists_errors(self) -> None:
        rc, out = self._run(
            "cmd /c 'echo m.c:3:1: error: e1 1>&2 & echo m.c:3:1: error: e1 1>&2 & echo b.c:5:2: fatal error: x.h: No such file 1>&2 "
            "& echo ld.exe: a.o: undefined reference to foo & echo a.c:1:1: warning: w & exit 1'"
        )
        self.assertEqual(rc, 1)
        lines = out.splitlines()
        head = next(ln for ln in lines if ln.startswith("[FAIL]"))
        self.assertIn("3 error，1 warning", head)
        i = lines.index(head)
        self.assertEqual(lines[i + 1].strip(), "m.c:3:1: error: e1")
        self.assertEqual(lines[i + 2].strip(), "b.c:5:2: fatal error: x.h: No such file")
        self.assertIn("undefined reference to foo", lines[i + 3])
        self.assertNotIn("warning: w", out)

    @unittest.skipUnless(os.name == "nt", "需要 Windows PowerShell")
    def test_early_return_and_unknown_failure(self) -> None:
        rc, out = self._run("if ($true) { cmd /c 'echo CMake Error at x:1: & echo   detail line & exit 2'; if ($LASTEXITCODE -ne 0) { return } }; cmd /c 'echo NOT_RUN'")
        self.assertEqual(rc, 2)
        self.assertIn("[FAIL] T：1 error", out)
        self.assertIn("detail line", out)
        self.assertNotIn("NOT_RUN", out)
        rc, out = self._run("cmd /c 'echo weird & exit 7'")
        self.assertEqual(rc, 7)
        self.assertIn("没有识别到 error 行", out)
        self.assertIn("weird", out)

    @unittest.skipUnless(os.name == "nt", "需要 Windows PowerShell")
    def test_moved_project_resets_build_dir(self) -> None:
        import subprocess

        from core.vscode_workspace import ps_stale_build_guard

        d = Path(tempfile.mkdtemp(prefix="tbx_mv_"))
        try:
            bd = d / "build"
            bd.mkdir()
            cache = bd / "CMakeCache.txt"
            cmd = ps_stale_build_guard("build") + "Write-Host done"
            # 同一位置（大小写、斜杠不同也算同一位置）：不删
            cache.write_text(f"CMAKE_HOME_DIRECTORY:INTERNAL={d.as_posix().lower()}\n", encoding="utf-8")
            subprocess.run(["powershell.exe", "-NoProfile", "-Command", cmd], cwd=d, capture_output=True)
            self.assertTrue(cache.is_file())
            # 工程被移动过：删掉旧构建目录
            cache.write_text("CMAKE_HOME_DIRECTORY:INTERNAL=C:/old/place/proj\n", encoding="utf-8")
            r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", cmd], cwd=d, capture_output=True)
            self.assertFalse(bd.exists())
            self.assertIn("done", r.stdout.decode("gbk", errors="replace"))
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
