#!/usr/bin/env python3
"""Unit tests for thermalsd and thermalsctl."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
import thermalsd  # noqa: E402


def load_thermalsctl():
    loader = importlib.machinery.SourceFileLoader("thermalsctl_mod", str(REPO_ROOT / "thermalsctl"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


thermalsctl = load_thermalsctl()


def make_config(path: Path, fans: dict | None = None, controller: str | None = None) -> Path:
    config = {
        "controller": controller,
        "cpu_temp": {"hwmon": "k10temp", "input": "temp1_input"},
        "fans": fans if fans is not None else {"cpu": 2, "case": 3},
        "profiles": {
            "cpu": [[0, 25], [85, 25], [90, 60], [95, 100]],
            "case": [[0, 40], [85, 40], [90, 65], [95, 100]],
        },
        "poll_interval": 2,
        "socket_group": "wheel",
    }
    path.write_text(json.dumps(config))
    return path


def add_hwmon(root: Path, index: int, name: str, files: dict[str, str]) -> Path:
    directory = root / f"hwmon{index}"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "name").write_text(f"{name}\n")
    for filename, content in files.items():
        (directory / filename).write_text(f"{content}\n")
    return directory


class ControllerDiscoveryTests(unittest.TestCase):
    def test_never_falls_back_to_gpu_hwmon(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            add_hwmon(root, 0, "amdgpu", {"pwm1": "0", "pwm1_enable": "2", "fan1_input": "0"})
            add_hwmon(root, 1, "k10temp", {"temp1_input": "55000"})
            self.assertIsNone(thermalsd.discover_controller(None, root=root))

    def test_selects_motherboard_controller_over_gpu(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            add_hwmon(root, 0, "amdgpu", {"pwm1": "0"})
            add_hwmon(root, 1, "k10temp", {"temp1_input": "55000"})
            board = add_hwmon(root, 2, "nct6795", {"pwm2": "120", "pwm3": "120"})
            self.assertEqual(thermalsd.discover_controller(None, root=root), board)

    def test_explicit_missing_preferred_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            add_hwmon(root, 0, "nct6795", {"pwm2": "120"})
            self.assertIsNone(thermalsd.discover_controller("it87", root=root))


class MissingControllerBehaviorTests(unittest.TestCase):
    def test_manual_command_fails_honestly_without_controller(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            hwmon = base / "hwmon"
            add_hwmon(hwmon, 0, "amdgpu", {"pwm1": "0", "fan1_input": "0"})
            add_hwmon(hwmon, 1, "k10temp", {"temp1_input": "56500"})
            cfg = make_config(base / "config.json")
            state = base / "state.json"

            ctrl = thermalsd.Controller(cfg, state, hwmon_root=hwmon)
            ctrl.control_once()

            status = ctrl.command({"action": "status"})
            self.assertTrue(status["ok"])
            self.assertFalse(status["controllable"])
            self.assertIsNone(status["controller"])
            self.assertIn("No motherboard fan controller", status["error"])
            self.assertIsNone(status["fans"]["cpu"]["duty"])
            self.assertEqual(status["fans"]["cpu"]["mode"], "unavailable")

            res = ctrl.command({"action": "manual", "fan": "cpu", "value": 55})
            self.assertFalse(res["ok"])
            self.assertIn("No motherboard fan controller", res["error"])
            self.assertEqual(ctrl.state["modes"]["cpu"], "optimized")

            sel = ctrl.command({"action": "select", "preset": "full"})
            self.assertFalse(sel["ok"])
            self.assertIn("No motherboard fan controller", sel["error"])


class LiveHwmonControlTests(unittest.TestCase):
    def test_manual_control_safety_handoff_and_firmware_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            hwmon = base / "hwmon"
            add_hwmon(hwmon, 0, "amdgpu", {"pwm1": "0"})
            cpu_dir = add_hwmon(hwmon, 1, "k10temp", {"temp1_input": "50000"})
            board = add_hwmon(
                hwmon,
                2,
                "nct6795",
                {
                    "pwm2": "100",
                    "pwm2_enable": "5",
                    "fan2_input": "1200",
                    "pwm3": "100",
                    "pwm3_enable": "5",
                    "fan3_input": "900",
                },
            )
            cfg = make_config(base / "config.json", fans={"cpu": 2, "case": 3})
            state = base / "state.json"

            ctrl = thermalsd.Controller(cfg, state, hwmon_root=hwmon)
            ctrl.control_once()

            # Switched Smart Fan IV (5) -> manual (1) and applied silent profile duties (25%, 40%).
            self.assertEqual((board / "pwm2_enable").read_text().strip(), "1")
            self.assertEqual((board / "pwm3_enable").read_text().strip(), "1")
            self.assertEqual((board / "pwm2").read_text().strip(), str(round(25 * 255 / 100)))
            self.assertEqual((board / "pwm3").read_text().strip(), str(round(40 * 255 / 100)))

            # Manual override succeeds and writes exact duty.
            res = ctrl.command({"action": "manual", "fan": "cpu", "value": 60})
            self.assertTrue(res["ok"])
            self.assertTrue(res["controllable"])
            self.assertEqual(res["controller"], "nct6795")
            self.assertEqual((board / "pwm2").read_text().strip(), str(round(60 * 255 / 100)))
            self.assertEqual(res["fans"]["cpu"]["duty"], 60)
            self.assertEqual(res["fans"]["cpu"]["rpm"], 1200)
            self.assertEqual(res["fans"]["cpu"]["mode"], "manual")

            # At 85°C+, manual mode is cancelled and profile takes over.
            (cpu_dir / "temp1_input").write_text("90000\n")
            ctrl.control_once()
            self.assertEqual(ctrl.state["modes"]["cpu"], "optimized")
            self.assertEqual((board / "pwm2").read_text().strip(), str(round(60 * 255 / 100)))

            # Shutdown restores original firmware control (5 = Smart Fan IV).
            ctrl.restore_hardware_control()
            self.assertEqual((board / "pwm2_enable").read_text().strip(), "5")
            self.assertEqual((board / "pwm3_enable").read_text().strip(), "5")

    def test_shutdown_fails_safe_to_100_when_original_enable_was_manual(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            hwmon = base / "hwmon"
            add_hwmon(hwmon, 0, "k10temp", {"temp1_input": "50000"})
            board = add_hwmon(
                hwmon,
                1,
                "nct6795",
                {"pwm2": "80", "pwm2_enable": "1", "fan2_input": "1100", "pwm3": "80", "pwm3_enable": "1", "fan3_input": "800"},
            )
            cfg = make_config(base / "config.json")
            ctrl = thermalsd.Controller(cfg, base / "state.json", hwmon_root=hwmon)
            ctrl.control_once()
            ctrl.restore_hardware_control()
            self.assertEqual((board / "pwm2").read_text().strip(), "255")
            self.assertEqual((board / "pwm3").read_text().strip(), "255")

    def test_multichannel_and_auto_channel_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            hwmon = base / "hwmon"
            add_hwmon(hwmon, 0, "k10temp", {"temp1_input": "50000"})
            board = add_hwmon(
                hwmon,
                1,
                "nct6795",
                {
                    "pwm1": "0",
                    "fan1_input": "0",
                    "pwm2": "100",
                    "pwm2_enable": "5",
                    "fan2_input": "1350",
                    "pwm3": "0",
                    "fan3_input": "0",
                    "pwm4": "100",
                    "pwm4_enable": "5",
                    "fan4_input": "850",
                    "pwm5": "100",
                    "pwm5_enable": "5",
                    "fan5_input": "880",
                },
            )
            cfg = make_config(base / "config.json", fans={"cpu": "auto", "case": "auto"})
            ctrl = thermalsd.Controller(cfg, base / "state.json", hwmon_root=hwmon)
            ctrl.control_once()

            res = ctrl.command({"action": "manual", "fan": "case", "value": 70})
            self.assertTrue(res["ok"])
            expected = str(round(70 * 255 / 100))
            self.assertEqual((board / "pwm4").read_text().strip(), expected)
            self.assertEqual((board / "pwm5").read_text().strip(), expected)
            self.assertEqual(res["fans"]["cpu"]["channels"], [2])
            self.assertEqual(res["fans"]["case"]["channels"], [4, 5])
            self.assertEqual(res["fans"]["case"]["rpm"], 850)


class ThermalsCtlTests(unittest.TestCase):
    def test_collect_filters_bogus_board_temps_and_propagates_controllable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gpu = add_hwmon(root, 0, "amdgpu", {"pwm1": "0", "temp1_input": "45000"})
            cpu = add_hwmon(root, 1, "k10temp", {"temp1_input": "54000"})
            board = add_hwmon(
                root,
                2,
                "nct6795",
                {
                    "pwm2": "128",
                    "fan2_input": "1200",
                    "temp1_input": "0",
                    "temp2_input": "36500",
                    "temp3_input": "127000",
                    "temp4_input": "-128000",
                    "temp5_input": "42000",
                },
            )
            fake_devices = [
                {"path": gpu, "name": "amdgpu", "device": gpu},
                {"path": cpu, "name": "k10temp", "device": cpu},
                {"path": board, "name": "nct6795", "device": board},
            ]
            fake_backend = {
                "ok": True,
                "backend": "direct",
                "controllable": True,
                "controller": "nct6795",
                "error": "",
                "active_preset": "silent",
                "presets": {},
                "fans": {
                    "cpu": {"duty": 50, "rpm": 1200, "mode": "optimized", "channels": [2]},
                    "case": {"duty": 40, "rpm": 900, "mode": "optimized", "channels": [3]},
                },
            }
            with (
                mock.patch.object(thermalsctl, "hwmons", return_value=fake_devices),
                mock.patch.object(thermalsctl, "gpu_devices", return_value=[]),
                mock.patch.object(thermalsctl, "cpu_load", return_value=12.3),
                mock.patch.object(thermalsctl, "cpu_clocks", return_value=(4000, 3600, 4400)),
                mock.patch.object(thermalsctl, "backend_status", return_value=fake_backend),
            ):
                snapshot = thermalsctl.collect()

            self.assertTrue(snapshot["controllable"])
            self.assertEqual(snapshot["controller"], "nct6795")
            self.assertEqual(snapshot["board"]["temps"], [36.5, 42.0])
            self.assertEqual(snapshot["board"]["temp1"], 36.5)
            self.assertEqual(snapshot["board"]["temp2"], 42.0)


if __name__ == "__main__":
    unittest.main()
