# Device Batteries

A [DankMaterialShell](https://github.com/AvengeMedia/DankMaterialShell) plugin
that shows the battery levels of all your wireless peripherals in one place.

DMS's own battery popout already lists Bluetooth peripherals that UPower knows.
This plugin adds what UPower cannot see – Razer devices (OpenRazer), USB
wireless headsets (HeadsetControl), Logitech devices on a Bolt or Unifying
receiver (Solaar), the iPhone via BlueFerry, and AirPods (left, right, case)
and the Apple Watch via BlueFerry plugins – plus a bar pill for the lowest
battery and
a low-battery warning. Other registry plugins cover a single device (one mouse
model, controllers, ZMK keyboards, a phone). It is meant for external hardware
only; the laptop battery has its own DMS widget.

![popout](assets/popout.png)

![bar widget](assets/bar.png)

- **Bar pill** shows the device with the lowest battery (icon + percent),
  orange at or below the warning level, red at 10 % or less, accent color
  while charging; hidden when no device reports a battery
- **Popout** lists every device with its level
- **Low battery warning**: one desktop notification per device, re-armed after
  charging
- **Setup hints**: if a Razer device is plugged in but the OpenRazer kernel
  driver is not bound (e.g. after a kernel update without a module rebuild), or
  the driver is there but `openrazer-daemon` does not answer, the popout says so
  and one notification is sent – instead of the device silently missing

## Sources

| Source | Devices | Needs |
|---|---|---|
| UPower | phones (iPhone/Android over Bluetooth), Bluetooth mice, keyboards, headphones, controllers | `upower` (already used by DMS) |
| [OpenRazer](https://openrazer.github.io/) | Razer wireless mice, keyboards, headsets | `openrazer-daemon` running |
| [HeadsetControl](https://github.com/Sapd/HeadsetControl) | USB wireless headsets (Logitech/Astro, SteelSeries, HyperX, Corsair, …) | `headsetcontrol` ≥ 4.2 for the Astro A50 Gen 5 |
| [Solaar](https://github.com/pwr-Solaar/Solaar) | Logitech mice and keyboards on a Unifying or Bolt receiver (or over Bluetooth) whose battery the kernel does not hand to UPower, e.g. an MX Master 3S on a Bolt receiver | `solaar` installed (its library and udev rule); the Solaar window does not need to run |
| [BlueFerry](https://github.com/erikwb/blueferry) | iPhone over Bluetooth (BlueZ does not hand its battery to UPower) | `blueferry` daemon running |
| [blueferry-plugin-iphone-charging](https://github.com/joshii-h/blueferry-plugin-iphone-charging) | whether the iPhone charges, over the cable or the Wi-Fi (optional; BlueFerry's own **Show Charging over USB** works as well) | the BlueFerry plugin installed, enabled and linked to the iPhone |
| [blueferry-plugin-airpods](https://github.com/joshii-h/blueferry-plugin-airpods) | AirPods and Beats: left, right and case (AirPods Max: one level), from their Bluetooth adverts, also when they are paired with the iPhone only | the BlueFerry plugin installed and enabled |
| [blueferry-plugin-watch](https://github.com/joshii-h/blueferry-plugin-watch) | Apple Watch paired with this computer over Bluetooth: one level in 20 % steps (its Hands-Free battery indicator); the exact level and whether it charges once the plugin is linked to the iPhone | the BlueFerry plugin installed and enabled, oFono |

UPower devices update live. OpenRazer, HeadsetControl, Solaar, BlueFerry and its AirPods and Watch plugins are read by the
bundled helper `device-batteries.py`, which keeps running and re-reads at once
when a device is plugged in or docked (udev, needs `pyudev`), otherwise at the
configured interval. A plugin daemon runs the helper and the warnings exactly
once; the bar widgets on all monitors only display the shared result. Every
source is optional – whatever is not installed is skipped. A sleeping wireless
mouse (reporting 0 %) is left out until it wakes up. BlueFerry has its own
low-battery warning for the iPhone; while it is on, this plugin does not warn a
second time. Bluetooth carries no charging flag for the iPhone: it is shown
as charging when BlueFerry's **Show Charging over USB** reports it (iPhone on
this computer's cable) or the iPhone charging plugin does (cable or Wi-Fi,
asked only while it runs); otherwise the plugin cannot tell. The Watch is
shown as charging only while its plugin has a current exact level from the
iPhone. AirPods levels come in 10 % steps; they are left out once the
AirPods have been silent for 10 minutes (closed case, out of range). AirPods
connected to this computer may also appear once through UPower (one combined
level). The AirPods plugin is started (D-Bus activation) only once when the
helper starts and never while it is disabled in BlueFerry; after that the
helper asks it only while it runs, and re-reads at once when the plugin
signals `Changed` (needs PyGObject; without it, at the refresh interval).
The same holds for the Watch plugin; the iPhone charging plugin is only
followed, never started.
Logitech devices that the kernel already reports
to UPower (its `hidpp_battery` entry) are not listed a second time; devices
that are asleep or switched off are left out until they answer again.
The helper needs `dbus-python` for BlueFerry and its plugins and
`pyudev` for instant updates.

## Installation

```sh
cd ~/.config/dms/plugins
git clone https://github.com/joshii-h/dms-device-batteries deviceBatteries
```

Requires DMS 2.0 or newer. Then enable **Device Batteries** in DMS Settings → Plugins and add it to a bar
section in Settings → DankBar Layout.

## Settings

| Setting | Default |
|---|---|
| Low battery warning | 20 % |
| Desktop notification (`dms notify`) | on |
| Refresh interval for OpenRazer/HeadsetControl/Solaar/BlueFerry and its plugins (plug-in events update at once) | 1 minute |

## Translations

English, French (`translations/fr.json`) and German (`translations/de.json`). Contributions welcome.

## License

MIT
