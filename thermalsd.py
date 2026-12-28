#!/usr/bin/env python3
"""Minimal CPU-temperature fan controller with a local Unix-socket API."""

from __future__ import annotations

import argparse
import grp
import json
import os
import re
import signal
import socketserver
import threading
import time
from pathlib import Path


DEFAULT_CONFIG = Path("/etc/omarchy-thermals/config.json")
DEFAULT_STATE = Path("/var/lib/omarchy-thermals/state.json")
DEFAULT_SOCKET = Path("/run/omarchy-thermals/control.sock")
HWMON_ROOT = Path("/sys/class/hwmon")
GPU_HWMON_DRIVERS = frozenset({"amdgpu", "radeon", "nouveau", "i915", "xe"})
PWM_NAME_RE = re.compile(r"^pwm([0-9]+)$")


def read_text(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def read_number(path: Path) -> float | None:
    try:
        return float(path.read_text().strip())
    except (OSError, ValueError):
        return None


def pwm_channels(directory: Path) -> list[int]:
    channels = []
    try:
        entries = list(directory.iterdir())
    except OSError:
        return channels
    for entry in entries:
        match = PWM_NAME_RE.match(entry.name)
        if match:
            channels.append(int(match.group(1)))
    return sorted(channels)


def active_fan_channels(directory: Path) -> list[int]:
    active = []
    for channel in pwm_channels(directory):
        rpm = read_number(directory / f"fan{channel}_input")
        if rpm is not None and rpm > 0:
            active.append(channel)
    return active


def hwmon_named(name: str, root: Path = HWMON_ROOT) -> Path | None:
    for directory in sorted(root.glob("hwmon*")):
        if read_text(directory / "name") == name:
            return directory
    return None


def discover_controller(preferred: str | None, root: Path = HWMON_ROOT) -> Path | None:
    if preferred:
        match = hwmon_named(preferred, root=root)
        return match if match and pwm_channels(match) else None
    for directory in sorted(root.glob("hwmon*")):
        name = read_text(directory / "name")
        if name and name not in GPU_HWMON_DRIVERS and pwm_channels(directory):
            return directory
    return None


def interpolate(points: list[list[float]], temperature: float) -> int:
    points = sorted(points, key=lambda point: point[0])
    if temperature <= points[0][0]:
        return round(points[0][1])
    for left, right in zip(points, points[1:]):
        if temperature <= right[0]:
            span = right[0] - left[0]
            ratio = 1.0 if span <= 0 else (temperature - left[0]) / span
            return round(left[1] + ratio * (right[1] - left[1]))
    return round(points[-1][1])


class Controller:
    def __init__(self, config_path: Path, state_path: Path, hwmon_root: Path = HWMON_ROOT):
        self.config_path = config_path
        self.state_path = state_path
        self.hwmon_root = hwmon_root
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.config = json.loads(config_path.read_text())
        base_profiles = self.config["profiles"]
        default_presets = {
            "default": {
                "name": "Default",
                "cpu": [[0, 30], [60, 30], [75, 50], [85, 70], [95, 100]],
                "case": [[0, 40], [60, 40], [75, 55], [85, 70], [95, 100]],
            },
            "full": {
                "name": "Full speed",
                "cpu": [[0, 100], [60, 100], [75, 100], [85, 100], [95, 100]],
                "case": [[0, 100], [60, 100], [75, 100], [85, 100], [95, 100]],
            },
            "silent": {"name": "Silent", "cpu": base_profiles["cpu"], "case": base_profiles["case"]},
            "custom": {"name": "Custom", "cpu": base_profiles["cpu"], "case": base_profiles["case"]},
        }
        defaults = {
            "modes": {"cpu": "optimized", "case": "optimized"},
            "manual": {"cpu": 25, "case": 40},
            "presets": default_presets,
            "active_preset": "silent",
        }
        try:
            loaded = json.loads(state_path.read_text())
            if "presets" in loaded:
                defaults["presets"] = loaded["presets"]
            elif "profiles" in loaded:  # migrate the original two-curve state
                defaults["presets"]["silent"]["cpu"] = loaded["profiles"].get("cpu", base_profiles["cpu"])
                defaults["presets"]["silent"]["case"] = loaded["profiles"].get("case", base_profiles["case"])
                defaults["presets"]["custom"]["cpu"] = defaults["presets"]["silent"]["cpu"]
                defaults["presets"]["custom"]["case"] = defaults["presets"]["silent"]["case"]
            defaults.update({key: loaded[key] for key in ("modes", "manual", "active_preset") if key in loaded})
        except (OSError, ValueError, TypeError):
            pass
        self.state = defaults
        self.last_error = ""
        self.role_errors: dict[str, str] = {}
        self.last_temp: float | None = None
        self.last_power: float | None = None
        self.energy_sample: tuple[float, float, float] | None = None
        self.last_duties: dict[str, int | None] = {"cpu": None, "case": None}
        self.original_enable: dict[tuple[str, int], str] = {}
        self.persist()

    def persist(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.state, indent=2) + "\n")
        os.chmod(temporary, 0o600)
        temporary.replace(self.state_path)

    def cpu_temperature(self) -> float | None:
        source = self.config.get("cpu_temp", {})
        preferred = source.get("hwmon")
        names = [name for name in (preferred, "k10temp", "coretemp", "zenpower") if name]
        device = next((match for name in dict.fromkeys(names) if (match := hwmon_named(name, root=self.hwmon_root))), None)
        raw = read_number(device / source.get("input", "temp1_input")) if device else None
        return None if raw is None else raw / 1000.0

    def controller_path(self) -> Path | None:
        return discover_controller(self.config.get("controller"), root=self.hwmon_root)

    def update_cpu_power(self) -> None:
        package = None
        for path in Path("/sys/class/powercap").glob("*:*"):
            try:
                if path.joinpath("name").read_text().strip() == "package-0":
                    package = path
                    break
            except OSError:
                pass
        if not package:
            return
        energy = read_number(package / "energy_uj")
        maximum = read_number(package / "max_energy_range_uj")
        now = time.monotonic()
        if energy is not None and maximum is not None and self.energy_sample is not None:
            previous_energy, previous_time, _ = self.energy_sample
            delta = energy - previous_energy
            if delta < 0:
                delta += maximum
            elapsed = now - previous_time
            if elapsed > 0:
                self.last_power = round((delta / 1_000_000) / elapsed, 1)
        if energy is not None and maximum is not None:
            self.energy_sample = (energy, now, maximum)

    def resolve_channels(self, role: str, controller: Path | None) -> list[int]:
        raw = self.config.get("fans", {}).get(role)
        if isinstance(raw, list):
            return [int(channel) for channel in raw]
        if isinstance(raw, int):
            return [raw]
        if raw in (None, "auto"):
            if not controller:
                return []
            active = active_fan_channels(controller)
            if not active:
                return []
            cpu_channel = 2 if 2 in active else active[0]
            if role == "cpu":
                return [cpu_channel]
            return [channel for channel in active if channel != cpu_channel]
        return [int(raw)]

    def apply_duty(self, role: str, duty: int) -> None:
        controller = self.controller_path()
        if not controller:
            preferred = self.config.get("controller")
            if preferred:
                raise RuntimeError(f"Configured fan controller '{preferred}' not found in /sys/class/hwmon")
            raise RuntimeError("No motherboard fan controller found in /sys/class/hwmon (load the board hwmon driver, e.g. nct6775 or it87)")
        channels = self.resolve_channels(role, controller)
        if not channels:
            raise RuntimeError(f"No {role} fan channel is configured")
        controller_name = read_text(controller / "name") or controller.name
        pwm_value = round(max(0, min(100, duty)) * 255 / 100)
        for channel in channels:
            pwm = controller / f"pwm{channel}"
            enable = controller / f"pwm{channel}_enable"
            if not pwm.exists():
                raise RuntimeError(f"Missing PWM channel: {pwm}")
            if enable.exists():
                key = (controller_name, channel)
                current = read_text(enable)
                if key not in self.original_enable and current:
                    self.original_enable[key] = current
                if current != "1":
                    enable.write_text("1\n")
            pwm.write_text(f"{pwm_value}\n")

    def restore_hardware_control(self) -> None:
        controller = self.controller_path()
        if not controller:
            return
        controller_name = read_text(controller / "name") or controller.name
        for role in ("cpu", "case"):
            channels = self.resolve_channels(role, controller)
            restored_all = bool(channels)
            for channel in channels:
                original = self.original_enable.get((controller_name, channel))
                enable = controller / f"pwm{channel}_enable"
                if original and original.isdigit() and int(original) >= 2 and enable.exists():
                    try:
                        enable.write_text(f"{original}\n")
                        continue
                    except OSError:
                        pass
                restored_all = False
            if not restored_all:
                try:
                    self.apply_duty(role, 100)
                except (OSError, RuntimeError):
                    pass

    def control_once(self) -> None:
        with self.lock:
            temperature = self.cpu_temperature()
            self.last_temp = temperature
            self.update_cpu_power()
            errors: list[str] = []
            if temperature is None:
                duties = {"cpu": 100, "case": 100}
                errors.append("CPU temperature unavailable; fans forced to 100%")
            else:
                changed = False
                for role in ("cpu", "case"):
                    if temperature >= 85 and self.state["modes"].get(role) == "manual":
                        self.state["modes"][role] = "optimized"
                        changed = True
                if changed:
                    self.persist()
                duties = {}
                for role in ("cpu", "case"):
                    if self.state["modes"].get(role) == "manual":
                        duties[role] = int(self.state["manual"][role])
                    else:
                        preset = self.state["presets"].get(self.state.get("active_preset", "silent"), self.state["presets"]["silent"])
                        duties[role] = interpolate(preset[role], temperature)
            self.role_errors = {}
            for role, duty in duties.items():
                try:
                    self.apply_duty(role, duty)
                    self.last_duties[role] = duty
                except (OSError, RuntimeError) as error:
                    message = str(error)
                    self.role_errors[role] = message
                    errors.append(message)
                    self.last_duties[role] = None
            self.last_error = "; ".join(dict.fromkeys(errors))

    def fan_info(self, role: str) -> dict:
        controller = self.controller_path()
        channels = self.resolve_channels(role, controller)
        rpms = []
        hw_duties = []
        if controller:
            for channel in channels:
                rpm = read_number(controller / f"fan{channel}_input")
                if rpm is not None:
                    rpms.append(round(rpm))
                pwm = read_number(controller / f"pwm{channel}")
                if pwm is not None:
                    hw_duties.append(round(pwm * 100 / 255))
        duty = self.last_duties.get(role)
        if duty is None and hw_duties:
            duty = hw_duties[0]
        nonzero_rpms = [value for value in rpms if value > 0]
        rpm_value = nonzero_rpms[0] if nonzero_rpms else (rpms[0] if rpms else None)
        mode = self.state["modes"].get(role, "unavailable") if controller and role not in self.role_errors else "unavailable"
        return {
            "duty": duty,
            "rpm": rpm_value,
            "mode": mode,
            "channels": channels,
        }

    def status_payload(self, message: str = "", ok: bool = True, error: str | None = None) -> dict:
        controller = self.controller_path()
        controller_name = read_text(controller / "name") if controller else None
        effective_error = self.last_error if error is None else error
        controllable = controller is not None and len(self.role_errors) < 2
        return {
            "ok": ok,
            "backend": "direct",
            "controllable": controllable,
            "controller": controller_name or None,
            "message": message if ok else "",
            "cpu_temp": self.last_temp,
            "cpu_power": self.last_power,
            "fans": {"cpu": self.fan_info("cpu"), "case": self.fan_info("case")},
            "active_preset": self.state.get("active_preset", "silent"),
            "presets": self.state["presets"],
            "error": effective_error,
        }

    def command(self, request: dict) -> dict:
        action = request.get("action", "status")
        with self.lock:
            if action == "manual":
                role = request.get("fan")
                if role not in ("cpu", "case"):
                    raise ValueError("fan must be cpu or case")
                value = max(5, min(100, int(request["value"])))
                if self.last_temp is not None and self.last_temp >= 85:
                    raise ValueError("Manual control is locked at 85°C")
                previous_mode = self.state["modes"].get(role, "optimized")
                previous_manual = self.state["manual"].get(role, value)
                self.state["manual"][role] = value
                self.state["modes"][role] = "manual"
                self.control_once()
                if role in self.role_errors:
                    self.state["modes"][role] = previous_mode
                    self.state["manual"][role] = previous_manual
                    return self.status_payload(ok=False, error=self.role_errors[role])
                self.persist()
                message = f"{role.title()} fan held at {value}% until restored"
            elif action == "restore":
                self.state["modes"] = {"cpu": "optimized", "case": "optimized"}
                self.persist()
                self.control_once()
                if self.last_error:
                    return self.status_payload(ok=False, error=self.last_error)
                message = "Optimized CPU-temperature profiles restored"
            elif action == "save":
                bases = {"cpu": max(5, min(100, int(request["cpu"]))), "case": max(5, min(100, int(request["case"])))}
                ramps = {"cpu": [[90, 60], [93, 80], [95, 100]], "case": [[90, 65], [93, 82], [95, 100]]}
                preset = self.state["presets"][self.state.get("active_preset", "silent")]
                for role, base in bases.items():
                    preset[role] = [[0, base], [85, base]] + [[temp, max(base, duty)] for temp, duty in ramps[role]]
                self.state["modes"] = {"cpu": "optimized", "case": "optimized"}
                self.persist()
                self.control_once()
                if self.last_error:
                    return self.status_payload(ok=False, error=self.last_error)
                message = "Optimized profile baselines updated and restored"
            elif action == "select":
                preset_id = str(request.get("preset", ""))
                if preset_id not in self.state["presets"]:
                    raise ValueError("Unknown preset")
                self.state["active_preset"] = preset_id
                self.state["modes"] = {"cpu": "optimized", "case": "optimized"}
                self.persist()
                self.control_once()
                if self.last_error:
                    return self.status_payload(ok=False, error=self.last_error)
                message = f"{self.state['presets'][preset_id]['name']} profile applied"
            elif action == "preset_save":
                preset_id = str(request.get("preset", ""))
                if preset_id not in self.state["presets"]:
                    raise ValueError("Unknown preset")
                name = str(request.get("name", "")).strip()[:32]
                if not name:
                    raise ValueError("Preset name cannot be empty")
                curves = {}
                for role in ("cpu", "case"):
                    points = request.get(role)
                    if not isinstance(points, list) or len(points) < 2 or len(points) > 8:
                        raise ValueError(f"{role} curve needs 2–8 points")
                    normalized = []
                    previous_temp = -1
                    for point in points:
                        if not isinstance(point, list) or len(point) != 2:
                            raise ValueError("Curve points must be [temperature, duty]")
                        temperature, duty = int(point[0]), int(point[1])
                        if temperature < 0 or temperature > 100 or temperature <= previous_temp:
                            raise ValueError("Curve temperatures must be strictly increasing")
                        if duty < 5 or duty > 100:
                            raise ValueError("Curve duties must be between 5% and 100%")
                        previous_temp = temperature
                        normalized.append([temperature, duty])
                    if normalized[0][0] != 0:
                        raise ValueError("The first curve point must start at 0°C")
                    curves[role] = normalized
                self.state["presets"][preset_id] = {"name": name, "cpu": curves["cpu"], "case": curves["case"]}
                self.state["active_preset"] = preset_id
                self.state["modes"] = {"cpu": "optimized", "case": "optimized"}
                self.persist()
                self.control_once()
                if self.last_error:
                    return self.status_payload(ok=False, error=f"{name} profile saved, but fan control failed: {self.last_error}")
                message = f"{name} profile saved and applied"
            elif action == "status":
                message = ""
            else:
                raise ValueError("Unknown action")
            return self.status_payload(message=message)

    def loop(self) -> None:
        while not self.stop_event.is_set():
            self.control_once()
            self.stop_event.wait(float(self.config.get("poll_interval", 2)))


class ApiHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        try:
            request = json.loads(self.rfile.readline(16384))
            response = self.server.controller.command(request)
        except Exception as error:
            response = {"ok": False, "error": str(error)}
        self.wfile.write((json.dumps(response, separators=(",", ":")) + "\n").encode())


class ApiServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, path: Path, controller: Controller, socket_group: str):
        path.unlink(missing_ok=True)
        super().__init__(str(path), ApiHandler)
        self.controller = controller
        os.chmod(path, 0o660)
        try:
            os.chown(path, 0, grp.getgrnam(socket_group).gr_gid)
        except KeyError:
            pass


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--socket", type=Path, default=DEFAULT_SOCKET)
    args = parser.parse_args()
    args.socket.parent.mkdir(parents=True, exist_ok=True)
    controller = Controller(args.config, args.state)
    controller.control_once()
    worker = threading.Thread(target=controller.loop, daemon=True)
    worker.start()
    server = ApiServer(args.socket, controller, controller.config.get("socket_group", "wheel"))

    def stop(*_args) -> None:
        controller.stop_event.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        # Restore firmware fan control when captured, otherwise fail safe to 100%.
        controller.restore_hardware_control()
        server.server_close()
        args.socket.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
