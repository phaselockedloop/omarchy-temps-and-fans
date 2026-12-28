# Omarchy Thermals & Fans

An Omarchy bar widget for direct Linux `hwmon` telemetry and optional CPU-temperature fan control. It displays CPU state, GPU temperatures and fan RPM, memory-module temperatures, NVMe temperatures, motherboard sensors, and CPU/case fan state.

The widget is useful immediately after installation: read-only telemetry needs no daemon, account, network access, or elevated privileges. Fan controls become available when the small companion service is installed.

<div align="center">
  <table>
    <tr>
      <td align="center" valign="top">
        <img src="./assets/telemetry-panel.png" alt="Detailed hardware telemetry" width="380">
        <br><sub>CPU, GPU, memory, NVMe, and board telemetry</sub>
      </td>
      <td align="center" valign="top">
        <img src="./assets/thermals-panel.png" alt="Thermals and fan controls" width="380">
        <br><sub>Fan control and editable profiles</sub>
      </td>
    </tr>
  </table>
</div>

## Install the plugin

```bash
omarchy plugin add https://github.com/stevemcqueenz/omarchy-temps-and-fans.git --enable
omarchy bar move thermals.fans --after omarchy.agents
```

Omarchy deliberately does not execute plugin install hooks or privileged commands. Review the companion service, then install it explicitly if fan control is wanted:

```bash
cd ~/.config/omarchy/plugins/thermals.fans
sudo ./install-service
```

If CoolerControl is already managing the same fans, use the explicit handover option so two controllers never write the same PWM channels:

```bash
sudo ./install-service --replace-coolercontrol
```

## Configuration

`install-service` probes standard in-tree Super I/O hwmon modules (`nct6775`, `nct6683`, `it87`) if no motherboard PWM controller is already loaded, persists a working module to `/etc/modules-load.d/omarchy-thermals.conf`, and detects active fan channels when creating `/etc/omarchy-thermals/config.json`. Pass `--detect-config` to re-detect the controller and active fan channels on an existing install, or `--no-probe-driver` to skip module probing.

The service discovers changing `/sys/class/hwmon/hwmon*` numbers by driver name on every update. Edit `/etc/omarchy-thermals/config.json` when the defaults do not match the motherboard. `fans.cpu` and `fans.case` accept a channel number (`2`), a list of channels (`[3, 4]`) for multiple case fans, or `"auto"`.

Manual duties range from 5–100% and persist until **Restore selected** is selected. At 85°C, manual mode is cancelled and the selected CPU-temperature curves take over. If the CPU sensor disappears, both configured fans are forced to 100%. On service shutdown, firmware fan control (`pwmN_enable`) is restored when captured, otherwise fans fall back to 100%.

## Fan profiles

The panel exposes four editable presets: **Default**, **Full speed**, **Silent**, and **Custom**. The names are labels rather than fixed policies—rename any preset to match your system. Select a profile, adjust the temperature/duty points for the CPU and case fans, and save it. Between points the daemon interpolates a smooth ramp, so you can make a flat quiet base and add gradual or stepped cooling above it. The selected profile is also the one used automatically after the 85°C safety hand-off.

The profile editor is stored in `/var/lib/omarchy-thermals/state.json`, allowing each machine to tune its own curves without changing the plugin. The GPU is monitored (temperatures, load, and any exposed fan RPM/duty), but GPU fan control is intentionally not attempted.

## Remove

```bash
cd ~/.config/omarchy/plugins/thermals.fans
sudo ./uninstall-service
omarchy plugin remove thermals.fans --yes
```

The removal script deliberately retains `/etc/omarchy-thermals/config.json` and `/var/lib/omarchy-thermals/state.json` so local tuning is not destroyed accidentally.

## Compatibility

- CPU sensors: `k10temp`, `coretemp`, or `zenpower`
- GPU details: DRM-linked `amdgpu` hwmon devices
- Memory: `spd5118`
- Storage: NVMe hwmon
- Fan control: motherboard hwmon drivers exposing writable `pwmN` and `pwmN_enable`

### If no fans are detected

The kernel hardware driver remains a prerequisite. If the panel shows telemetry but no controllable fans, users can install the appropriate motherboard hwmon driver themselves or ask their local coding/system agent to help:

1. Identify the motherboard and fan-controller chip (`lspci`, `sensors-detect`, and `/sys/class/hwmon`).
2. Install the matching in-tree package/module or, where necessary, a reviewed DKMS driver.
3. Load the module and confirm that `/sys/class/hwmon` exposes `fanN_input`, `pwmN`, and `pwmN_enable`.
4. Set the controller driver and fan channel numbers in `/etc/omarchy-thermals/config.json` using `config.example.json`.
5. Restart `omarchy-thermals.service` and test the readings before enabling curves.

Because drivers and DKMS modules run with kernel privileges, the plugin does not install them automatically. An agent can perform the hardware identification and prepare the exact commands, but users should review and approve any driver installation before it runs.
