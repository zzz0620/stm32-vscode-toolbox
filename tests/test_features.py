"""v1.8 新功能与重构的测试：串口曲线解析、OpenOCD 诊断与命令、SES 调试脚本提取、一键识别工程、HPM 公共常量。"""

from __future__ import annotations

import math
import os
import struct
import tempfile
import unittest
from pathlib import Path

from core.flash_ops import build_openocd_command, diagnose_openocd_output, is_hpm_config, list_hpm_scripts, test_connection
from core.hpm.common import SKIP_DIRS, copy_ignore, is_build_dir, is_sdk_header
from core.hpm.ses import ses_openocd_cfgs
from core.project_detect import ROUTE_FLASH, ROUTE_HPM_CMAKE, ROUTE_HPM_SES, ROUTE_STM32_CMAKE, ROUTE_STM32_KEIL, detect_project
from core.serial_plot import JUSTFLOAT_TAIL, ChannelStore, StreamParser, parse_text_line, rtt_openocd_command


class TestSerialPlotParsing(unittest.TestCase):
    def test_text_formats(self) -> None:
        cases = {
            "1.0,2.5,-3": {"ch0": 1.0, "ch1": 2.5, "ch2": -3.0},
            "1 2 3e2": {"ch0": 1.0, "ch1": 2.0, "ch2": 300.0},
            "data:1.0,2.5,-3": {"ch0": 1.0, "ch1": 2.5, "ch2": -3.0},  # VOFA+ FireWater
            "yaw=12.3, pitch:-4.5 speed=100": {"yaw": 12.3, "pitch": -4.5, "speed": 100.0},
            "yaw:12.3": {"yaw": 12.3},
        }
        for line, want in cases.items():
            with self.subTest(line=line):
                self.assertEqual(parse_text_line(line).values, want)
        for log in ("[INFO] boot ok", "motor 3 ok", "temp=25.5C", ""):
            with self.subTest(line=log):
                self.assertIsNone(parse_text_line(log))

    def test_stream_split_across_chunks(self) -> None:
        sp = StreamParser()
        lines, samples = sp.feed(b"a=1,b=2\r\nhello\nx=3")
        self.assertEqual(lines, ["a=1,b=2", "hello"])
        self.assertEqual([s.values for s in samples], [{"a": 1.0, "b": 2.0}])
        lines, samples = sp.feed(b"\n")
        self.assertEqual((lines, [s.values for s in samples]), (["x=3"], [{"x": 3.0}]))
        sp.feed(b"x" * 5000)  # 没有换行的超长垃圾数据被丢弃，不会无限增长
        self.assertGreater(sp.dropped_bytes, 0)

    def test_justfloat(self) -> None:
        sp = StreamParser("justfloat")
        data = struct.pack("<3f", 1, 2, 3) + JUSTFLOAT_TAIL + struct.pack("<2f", 4, 5)
        _, samples = sp.feed(data)
        self.assertEqual(samples[0].values, {"ch0": 1.0, "ch1": 2.0, "ch2": 3.0})
        _, samples = sp.feed(JUSTFLOAT_TAIL)
        self.assertEqual(samples[0].values, {"ch0": 4.0, "ch1": 5.0})
        with self.assertRaises(ValueError):
            StreamParser("hex")

    def test_channel_store_alignment_and_csv(self) -> None:
        cs = ChannelStore(5)
        cs.add([parse_text_line("a=1"), parse_text_line("a=2,b=3")])
        self.assertEqual(list(cs.channels["a"].values), [1.0, 2.0])
        b = list(cs.channels["b"].values)
        self.assertTrue(math.isnan(b[0]) and b[1] == 3.0)  # 后出现的通道前面补 NaN，曲线不会错位
        self.assertEqual(cs.y_range(), (0.9, 3.1))
        cs.add([parse_text_line(f"a={i}") for i in range(10)])
        self.assertEqual(len(cs.channels["a"].values), 5)  # 环形缓存
        cs.set_capacity(3)
        self.assertEqual(list(cs.channels["a"].values), [7.0, 8.0, 9.0])
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "d.csv"
            self.assertEqual(cs.export_csv(out), 3)
            self.assertTrue(out.read_text(encoding="utf-8-sig").startswith("index,a,b"))

    def test_rtt_command(self) -> None:
        cmd = rtt_openocd_command(["openocd", "-f", "x.cfg"], 0x20001234, 0x78, 19021, 0, riscv=True)
        tail = cmd[-1]
        self.assertIn("gdb_port disabled", tail)
        self.assertIn("riscv set_mem_access sysbus", tail)
        self.assertIn('rtt setup 0x20001234 120 "SEGGER RTT"', tail)
        self.assertTrue(tail.endswith("rtt server start 19021 0"))
        self.assertNotIn("riscv", rtt_openocd_command(["o"], 1, 24)[-1])


class TestFlashOps(unittest.TestCase):
    def test_hpm_needs_board_cfg_and_speed_override(self) -> None:
        self.assertTrue(is_hpm_config("soc/hpm6750-single-core.cfg"))
        self.assertFalse(is_hpm_config("target/stm32f4x.cfg"))
        with self.assertRaises(ValueError):
            build_openocd_command("o.exe", "chip_info", "probes/cmsis_dap.cfg", "soc/hpm6750-single-core.cfg")
        cmd = build_openocd_command("o.exe", "chip_info", "probes/cmsis_dap.cfg", "soc/hpm6750-single-core.cfg", board_cfg="boards/hpm6750evkmini.cfg", adapter_khz=1000)
        # 速率覆盖必须在所有 -f 之后，才能盖过 probes/cmsis_dap.cfg 里的 adapter speed 8000
        self.assertLess(cmd.index("boards/hpm6750evkmini.cfg"), cmd.index("adapter speed 1000"))
        self.assertEqual(build_openocd_command("o.exe", "connect_under_reset", "p.cfg", "soc/hpm5300.cfg")[-1], "init; reset halt; targets; shutdown")

    def test_diagnosis(self) -> None:
        jtag = diagnose_openocd_output("Error: JTAG scan chain interrogation failed: all ones", hpm=True)
        self.assertIn("TCK、TMS、TDI、TDO", jtag)
        self.assertIn("1000 kHz", diagnose_openocd_output("Error: JTAG tap: hpm6750.cpu  tap/device found: 0x00000000 (UNEXPECTED: 0x1000563d)", hpm=True))
        self.assertIn("板卡脚本", diagnose_openocd_output("Error: no flash bank found for address 0x80000000", hpm=True))
        self.assertIn("占用", diagnose_openocd_output("Error: unable to find a matching CMSIS-DAP device"))
        # 平台专属规则只对对应平台生效
        self.assertEqual(diagnose_openocd_output("Error connecting DP: cannot read IDR", hpm=True), "")
        self.assertIn("SWDIO", diagnose_openocd_output("Error connecting DP: cannot read IDR", hpm=False))
        self.assertEqual(diagnose_openocd_output("Info : all good"), "")
        # 回归：真实 OpenOCD（hpm_sdk 1.13，未插下载器）的输出，启动时的 srst_only 配置回显不能触发「复位线」建议
        real = (
            "Open On-Chip Debugger 0.12.0+dev-00003-g02cebd827 (2026-05-25-03:00)\n"
            "srst_only separate srst_gates_jtag srst_open_drain connect_deassert_srst\nreset_soc\n"
            "Error: unable to find a matching CMSIS-DAP device\n\n"
            "Error: [hpm6750.cpu0] Unsupported DTM version: -1\nError: [hpm6750.cpu0] Could not identify target type.\n"
        )
        hint = diagnose_openocd_output(real, hpm=True)
        self.assertIn("没打开下载器", hint)
        self.assertNotIn("复位相关", hint)
        self.assertIn("nRST", diagnose_openocd_output("Error: timed out while waiting for target to reset", hpm=True))

    def test_connection_bad_path_and_script_listing(self) -> None:
        self.assertEqual(test_connection(r"Z:\nope\openocd.exe").status, "ERROR")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for rel in ("probes/cmsis_dap.cfg", "soc/hpm5300.cfg", "soc/hpm_common.cfg", "soc/hpm_reset.cfg", "boards/hpm5300evk.cfg"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text("#", encoding="utf-8")
            self.assertEqual(list_hpm_scripts(root), (["probes/cmsis_dap.cfg"], ["soc/hpm5300.cfg"], ["boards/hpm5300evk.cfg"]))


class TestSesOpenocdCfgs(unittest.TestCase):
    def test_extract_three_scripts(self) -> None:
        cmd = (
            "$(ProjectDir)/SDK_Support/tools/openocd/openocd.exe -f $(ProjectDir)/SDK_Support/boards/openocd/probes/cmsis_dap.cfg "
            "-f $(ProjectDir)/SDK_Support/boards/openocd/soc/hpm6750-dual-core.cfg -f $(ProjectDir)/SDK_Support/boards/openocd/boards/hpm6750evkmini.cfg"
        )
        # 路径中间的 boards/openocd/ 不能被当成板卡脚本
        self.assertEqual(ses_openocd_cfgs(cmd), ("probes/cmsis_dap.cfg", "soc/hpm6750-dual-core.cfg", "boards/hpm6750evkmini.cfg"))
        self.assertEqual(ses_openocd_cfgs('openocd -f "C:\\a b\\soc\\hpm5300.cfg"'), ("", "soc/hpm5300.cfg", ""))
        self.assertEqual(ses_openocd_cfgs(""), ("", "", ""))


class TestProjectDetect(unittest.TestCase):
    def test_routes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            hpm = root / "hpm"
            hpm.mkdir()
            (hpm / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.13)\nfind_package(hpm-sdk REQUIRED HINTS $ENV{HPM_SDK_BASE})\n", encoding="utf-8")
            (hpm / "boards" / "my_board").mkdir(parents=True)
            (hpm / "boards" / "my_board" / "my_board.yaml").write_text("board: {}\n", encoding="utf-8")
            r = detect_project(hpm)
            self.assertEqual(r.route, ROUTE_HPM_CMAKE)
            self.assertIn("my_board", r.details[0])

            ses = root / "ses"
            ses.mkdir()
            (ses / "core0.emProject").write_text('<!DOCTYPE CrossStudio_Project_File><solution Name="x"><project Name="core0"/></solution>', encoding="utf-8")
            self.assertEqual(detect_project(ses).route, ROUTE_HPM_SES)
            self.assertEqual(detect_project(ses / "core0.emProject").route, ROUTE_HPM_SES)

            stm = root / "stm"
            (stm / "cmake" / "stm32cubemx").mkdir(parents=True)
            (stm / "cmake" / "stm32cubemx" / "CMakeLists.txt").write_text("", encoding="utf-8")
            (stm / "CMakeLists.txt").write_text("project(x)\n", encoding="utf-8")
            (stm / "MDK-ARM").mkdir()
            (stm / "MDK-ARM" / "x.uvprojx").write_text("<Project/>", encoding="utf-8")
            r = detect_project(stm)
            self.assertEqual(r.route, ROUTE_STM32_CMAKE)
            self.assertEqual(r.alternatives[0][0], ROUTE_STM32_KEIL)  # 同一目录的 Keil 工程作为备选

            keil = root / "keil"
            (keil / "MDK-ARM").mkdir(parents=True)
            (keil / "MDK-ARM" / "k.uvprojx").write_text("<Project/>", encoding="utf-8")
            self.assertEqual(detect_project(keil).route, ROUTE_STM32_KEIL)

            fw = root / "fw"
            (fw / "build").mkdir(parents=True)
            (fw / "out.hex").write_text(":00000001FF\n", encoding="utf-8")
            self.assertEqual(detect_project(fw).route, ROUTE_FLASH)

            empty = root / "empty"
            empty.mkdir()
            self.assertIsNone(detect_project(empty))
            self.assertIsNone(detect_project(root / "missing"))


class TestHpmCommon(unittest.TestCase):
    def test_shared_constants(self) -> None:
        self.assertTrue(is_build_dir("hpm6750evkmini_flash_xip_debug"))
        self.assertTrue(is_build_dir("Output"))
        self.assertFalse(is_build_dir("src"))
        self.assertTrue(is_sdk_header("hpm_gpio_drv.h"))
        self.assertTrue(is_sdk_header("FreeRTOS.h"))
        self.assertFalse(is_sdk_header("referee.h"))
        ign = copy_ignore()
        self.assertEqual(ign("x", [".git", "src", "build", "a_ram_release"]), {".git", "build", "a_ram_release"})
        self.assertEqual(copy_ignore(keep_git=True)("x", [".git", "src"]), set())
        self.assertIn(".vscode", SKIP_DIRS)


class TestHpmUiStructure(unittest.TestCase):
    """HPM 页面拆分后：三个子页各自独立，不再跨子页读取控件。"""

    def test_tabs_independent(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        os.environ.setdefault("STM32_TOOLBOX_HOME", tempfile.mkdtemp(prefix="tbx_feat_home_"))
        import sys

        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication(sys.argv)
        from ui.main_window import MainWindow

        from PySide6.QtCore import QEventLoop, QTimer

        def wait(runner) -> None:
            # 关窗前等后台任务（SES 探测等）结束，否则会弹出「任务仍在运行」的模态框把测试卡住
            if runner.has_running():
                loop = QEventLoop()
                runner.all_finished.connect(loop.quit)
                QTimer.singleShot(15000, loop.quit)
                loop.exec()

        with tempfile.TemporaryDirectory() as td:
            w = MainWindow(auto_scan=False, backup_root=os.path.join(td, "b"))
            wait(w.runner)
            hpm = w.page_hpm
            self.assertFalse(hasattr(hpm.new, "ed_proj"))
            self.assertFalse(hasattr(hpm.new, "ed_emp"))
            self.assertTrue(hasattr(hpm.existing, "cb_board"))
            hpm.new.project_created.emit(td)
            self.assertEqual(hpm.existing.ed_proj.text(), td)
            # 一键识别：HPM CMake 工程跳到「先楫 HPM 工程 / 已有 CMake 工程」并填好路径
            proj = Path(td) / "p"
            proj.mkdir()
            (proj / "CMakeLists.txt").write_text("find_package(hpm-sdk)\n", encoding="utf-8")
            w.ed_detect.setText(str(proj))
            w._detect()
            self.assertIs(w.pages.currentWidget(), hpm)
            self.assertEqual(hpm.tabs.currentIndex(), hpm.TAB_EXISTING)
            self.assertEqual(hpm.existing.ed_proj.text(), str(proj))
            wait(w.runner)
            w.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
