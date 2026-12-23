#!/usr/bin/env python3
"""Battery levels of devices that UPower does not know about, as JSON.

Used by the DMS plugin "Device Batteries". Bluetooth devices with a BlueZ
battery are read directly from UPower by the plugin; this helper adds:

  - Razer devices via OpenRazer (openrazer-daemon must be running)
  - USB headsets via HeadsetControl (e.g. Logitech/Astro, SteelSeries, HyperX)
  - Logitech mice and keyboards on a Unifying/Bolt receiver or over
    Bluetooth via Solaar's library (logitech_receiver), when the kernel does
    not hand their battery to UPower (e.g. on a Bolt receiver)
  - the iPhone via BlueFerry (BlueZ does not export its battery to UPower);
    whether it charges from BlueFerry's USB charging state or from the
    plugin blueferry-plugin-iphone-charging (cable or Wi-Fi)
  - AirPods/Beats (left, right, case) via the BlueFerry plugin
    blueferry-plugin-airpods, read passively from their Bluetooth adverts
  - the Apple Watch via the BlueFerry plugin blueferry-plugin-watch (its
    Hands-Free battery indicator in 20 % steps, or the exact level and the
    charging state when the plugin is linked to the iPhone)

All sources are optional; missing tools are skipped silently.
Output: {"devices": [{"key", "name", "icon", "percent", "charging", "source",
                      "warn" (optional, false = someone else warns already)}],
         "problems": [{"key", "id"}]}
Unknown levels (-1) and sleeping Razer mice (0 % and not charging) are left out.
"problems" lists setup issues the plugin explains to the user:
  razer-driver  a Razer device is plugged in, but no OpenRazer kernel driver
                is bound to it (module missing or not loaded)
  razer-daemon  the driver is bound, but openrazer-daemon does not answer

  device-batteries.py               # print once
  device-batteries.py --watch 60    # keep running: one JSON line per change,
                                    # re-read at once on udev events (device
                                    # plugged in, mouse docked), when the
                                    # a BlueFerry plugin signals Changed, and
                                    # every 60 s
"""
import glob
import json
import os
import select
import shutil
import subprocess
import sys
import time

# Solaar's library opens the display through GDK as soon as it is imported.
# The GLib loop in accessory_events() would then dispatch Wayland events in
# its own thread while GDK is still being set up in this one, which corrupts
# memory. Nothing here needs a display.
os.environ.pop("WAYLAND_DISPLAY", None)
os.environ.pop("DISPLAY", None)


BLUEFERRY = ("io.weirdware.BlueFerry", "/io/weirdware/BlueFerry", "io.weirdware.BlueFerry.Messages1")
# blueferry-plugin-airpods and blueferry-plugin-watch: each has its own bus
# name (D-Bus activated) and the same interface, see their READMEs
ACCESSORY_PLUGINS = ("io.weirdware.blueferry.airpods", "io.weirdware.blueferry.watch")
ACCESSORY_PATH = "/io/weirdware/BlueFerry/Plugin"
ACCESSORY_IFACE = "io.github.joshii_h.BlueFerryAccessories1"
# blueferry-plugin-iphone-charging: whether the iPhone charges
CHARGING_PLUGIN = "io.weirdware.blueferry.iphonecharging"
CHARGING_IFACE = "io.github.joshii_h.BlueFerryCharging1"


def accessory_bus_name(plugin_id):
    return "io.weirdware.BlueFerry.Plugin." + plugin_id


# AirPods only advertise while out of the case or with the lid open; older
# readings are left out instead of showing a level that may be long gone.
# The Watch plugin drops an outdated level itself.
ACCESSORY_MAX_AGE = 600


def razer_hid_drivers():
    """Drivers bound to the Razer HID interfaces (vendor 1532) right now."""
    drivers = []
    for dev in glob.glob("/sys/bus/hid/devices/*:1532:*"):
        link = os.path.join(dev, "driver")
        drivers.append(os.path.basename(os.readlink(link)) if os.path.islink(link) else "")
    return drivers


def blueferry_phone():
    """The iPhone battery from the BlueFerry daemon
    (https://github.com/erikwb/blueferry). BlueZ does not export the iPhone's Battery Service to
    UPower, and BlueFerry already holds the GATT subscription, so the level is
    taken from its status instead of reading the phone a second time."""
    try:
        import dbus
        bus = dbus.SessionBus()
        status = json.loads(str(dbus.Interface(bus.get_object(*BLUEFERRY[:2]), BLUEFERRY[2])
                                .GetStatus(timeout=5)))
    except Exception:
        return []   # BlueFerry not installed or not running
    level = status.get("phone_battery_level")
    if status.get("phone_reconnect_state") != "connected" or not isinstance(level, int) \
            or isinstance(level, bool) or not 0 <= level <= 100:
        return []
    name, key = "iPhone", "blueferry:phone"
    try:
        sysbus = dbus.SystemBus()
        objects = dbus.Interface(sysbus.get_object("org.bluez", "/"),
                                 "org.freedesktop.DBus.ObjectManager").GetManagedObjects()
        for ifaces in objects.values():
            dev = ifaces.get("org.bluez.Device1")
            if dev and dev.get("Connected") and str(dev.get("Icon", "")) == "phone":
                if "org.bluez.Battery1" in ifaces:
                    return []   # BlueZ exports it after all: UPower shows it already
                name = str(dev.get("Alias") or dev.get("Name") or name)
                key = "blueferry:" + str(dev.get("Address"))
                break
    except Exception:
        pass
    return [{
        "name": name,
        "icon": "smartphone",
        "percent": level,
        "charging": phone_charging(bus, status),
        "source": "blueferry",
        "key": key,
        # BlueFerry sends its own low-battery warning; do not warn twice
        "warn": not status.get("phone_battery_warning", False),
    }]


def phone_charging(bus, status):
    """Whether the iPhone charges. Bluetooth carries no charging flag, so
    this is known only from BlueFerry's opt-in USB charging state
    (``phone_battery_charging``, iPhone on this computer's cable) or from the
    plugin blueferry-plugin-iphone-charging
    (https://github.com/joshii-h/blueferry-plugin-iphone-charging; cable or
    Wi-Fi). The plugin is never started for this, only asked while it runs."""
    if status.get("phone_battery_charging") is True:
        return True
    if blueferry_plugin_disabled(CHARGING_PLUGIN):
        return False
    name = accessory_bus_name(CHARGING_PLUGIN)
    try:
        if not bus.name_has_owner(name):
            return False
        import dbus
        data = json.loads(str(dbus.Interface(bus.get_object(name, ACCESSORY_PATH), CHARGING_IFACE)
                              .GetCharging(timeout=5)))
    except Exception:
        return False
    # the flag is null once the plugin has no current answer from the iPhone
    return isinstance(data, dict) and data.get("version") == 1 and data.get("charging") is True


def blueferry_plugin_disabled(plugin_id):
    """Whether the user disabled a plugin in BlueFerry (its plugins.json)."""
    home = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    try:
        with open(os.path.join(home, "blueferry", "plugins.json"), encoding="utf-8") as f:
            value = json.loads(f.read(1024 * 1024))
    except (OSError, ValueError):
        return False
    disabled = value.get("disabled") if isinstance(value, dict) else None
    return isinstance(disabled, list) and plugin_id in disabled


def blueferry_accessories(activate=False):
    """Accessories from the BlueFerry plugins blueferry-plugin-airpods
    (https://github.com/joshii-h/blueferry-plugin-airpods) and
    blueferry-plugin-watch. AirPods and Beats: one entry per pod and one for
    the case (headphones like the AirPods Max: one entry), levels in 10 %
    steps. Apple Watch: one entry, levels in 20 % steps (all its Hands-Free
    profile reports) or, when the plugin is linked to the iPhone, the exact
    level and whether it charges. The plugins only report the user's own
    devices.

    The plugins are D-Bus activated. One is only started when ``activate``
    is set (once per helper run) and never while it is disabled in
    BlueFerry; otherwise it is asked only while it runs anyway."""
    out = []
    for plugin_id in ACCESSORY_PLUGINS:
        out.extend(_accessories_of(plugin_id, activate))
    return out


def _accessories_of(plugin_id, activate):
    if blueferry_plugin_disabled(plugin_id):
        return []
    name = accessory_bus_name(plugin_id)
    source = "blueferry-" + plugin_id.rsplit(".", 1)[-1]
    try:
        import dbus
        bus = dbus.SessionBus()
        if not activate and not bus.name_has_owner(name):
            return []
        data = json.loads(str(dbus.Interface(bus.get_object(name, ACCESSORY_PATH), ACCESSORY_IFACE)
                              .GetBatteries(timeout=5)))
    except Exception:
        return []   # plugin not installed, disabled or not answering
    if not isinstance(data, dict) or data.get("version") != 1:
        return []
    out = []
    for dev in data.get("devices") or []:
        if not isinstance(dev, dict):
            continue
        age = dev.get("age_seconds")
        watch = dev.get("kind") == "watch"
        # the Watch plugin keeps an exact level for 15 minutes and then
        # falls back to the Bluetooth step on its own: no age limit here
        if not watch and (not isinstance(age, int) or age > ACCESSORY_MAX_AGE):
            continue
        name = str(dev.get("name") or ("Apple Watch" if watch else "AirPods"))
        ident = str(dev.get("id") or name)
        if watch:
            parts = [("battery", name, "watch")]
        elif dev.get("kind") == "headphones":
            parts = [("battery", name, "headphones")]
        else:
            parts = [("left", name + " (L)", "earbuds"), ("right", name + " (R)", "earbuds"),
                     ("case", name + " (Case)", "earbuds_battery")]
        for order, (field, label, icon) in enumerate(parts):
            b = dev.get(field)
            if not isinstance(b, dict):
                continue
            level = b.get("percent")
            if not isinstance(level, int) or isinstance(level, bool) or not 0 <= level <= 100:
                continue
            out.append({
                "name": label,
                "icon": icon,
                "percent": level,
                "charging": bool(b.get("charging")),
                "source": source,
                "key": f"{source}:{ident}:{field}",
                # pods and case stay together in the list, in this order;
                # a closed case is simply missing from the group
                "group": f"{source}:{ident}",
                "order": order,
            })
    return out


SOLAAR_ICONS = {"mouse": "mouse", "trackball": "mouse", "touchpad": "mouse",
                "keyboard": "keyboard", "numpad": "keyboard", "headset": "headphones"}


def kernel_hidpp_serials():
    """Serial numbers of Logitech devices whose battery the kernel driver
    (hid-logitech-hidpp) already exports; UPower shows those itself. The
    kernel writes them as "7b-85-07-7b", Solaar as "7B85077B"."""
    serials = set()
    for path in glob.glob("/sys/class/power_supply/hidpp_battery_*/serial_number"):
        try:
            with open(path, encoding="utf-8") as f:
                serials.add(f.read().strip().replace("-", "").upper())
        except OSError:
            pass
    return serials


class _SolaarLowLevel:
    """Solaar's hidapi layer, except that devices behind a receiver are not
    looked up as hidraw nodes of their own: that lookup spins for a second
    per device on a Bolt receiver, and the receiver's handle is enough."""

    def __init__(self, base):
        self._base = base

    def __getattr__(self, name):
        return getattr(self._base, name)

    def find_paired_node(self, *_args):
        return None


def solaar_devices():
    """Logitech HID++ devices via Solaar's library (https://github.com/pwr-Solaar/Solaar).
    Bolt receivers in particular get no battery from the kernel driver, so
    UPower never sees these devices. Asks only for the battery; works next to
    a running Solaar window. Needs read access to the receiver's hidraw node,
    which Solaar's udev rule grants.

    Every handle is closed again (the library keeps devices in a class-wide
    list, so nothing would be collected), and Solaar's config.yaml is never
    touched: each device gets a throwaway in-memory settings store instead of
    the one that writes the file the Solaar window uses."""
    try:
        import logging
        logging.disable(logging.CRITICAL)   # the library logs to stderr freely
        from logitech_receiver import base, device, receiver
    except Exception:
        return []   # Solaar not installed
    known = kernel_hidpp_serials()
    low_level = _SolaarLowLevel(base)
    out = []
    try:
        infos = list(base.receivers_and_devices())
    except Exception:
        return []
    for info in infos:
        owner, devices = None, []
        try:
            if info.isDevice:
                owner = device.create_device(low_level, info)
                devices = [owner] if owner else []
            else:
                owner = receiver.create_receiver(low_level, info)
                devices = list(owner) if owner else []
            for d in devices:
                d._persister = {"device-batteries": True}   # not empty: no config.yaml
                entry = _solaar_entry(d, known)
                if entry:
                    out.append(entry)
        except Exception:
            pass   # no access to the hidraw node, or the receiver went away
        finally:
            for d in devices:
                try:
                    d.close()
                except Exception:
                    pass
            try:
                if owner is not None:
                    owner.close()   # the receiver's own handle
            except Exception:
                pass
            # Device.close() looks itself up by equality, which can hit an
            # older equal device; drop exactly these objects from the
            # class-wide list so a long-running helper does not grow.
            gone = {id(d) for d in devices} | {id(owner)}
            device.Device.instances[:] = [
                x for x in device.Device.instances if id(x) not in gone
            ]
    return out


def _solaar_entry(d, known):
    try:
        if not d.online:
            return None   # asleep or switched off
        serial = str(d.unitId or d.serial or "")
        if serial and serial.upper() in known:
            return None   # UPower shows it already
        b = d.battery()
        if b is None or b.level is None:
            return None
        level = int(b.level)   # exact, or an approximation (5/20/50/90/100)
        if not 0 <= level <= 100:
            return None
        return {
            "name": str(d.name or d.codename or "Logitech device"),
            "icon": SOLAAR_ICONS.get(str(d.kind or "").lower(), "devices"),
            "percent": level,
            "charging": bool(b.charging()),
            "source": "solaar",
            "key": "solaar:" + (serial or str(d.name)),
        }
    except Exception:
        return None   # went to sleep while being asked


def collect(activate=False):
    out, problems = [], []

    # Razer via OpenRazer
    razer, have_openrazer, daemon_ok = [], True, True
    try:
        from openrazer.client import DeviceManager
    except Exception:
        have_openrazer = False
    if have_openrazer:
        try:
            razer = list(DeviceManager().devices)
        except Exception:
            daemon_ok = False
    # explain a Razer device without battery data – only if OpenRazer is
    # installed at all (otherwise the user does not use it on purpose)
    drivers = razer_hid_drivers() if have_openrazer and not razer else []
    if drivers:
        if not any(d.startswith("razer") for d in drivers):
            problems.append({"key": "openrazer:driver", "id": "razer-driver"})
        elif not daemon_ok:
            problems.append({"key": "openrazer:daemon", "id": "razer-daemon"})
    for d in razer:
        try:
            if not d.capabilities.get("battery"):
                continue
            level, charging = d.battery_level, bool(d.is_charging)
            # -1 = unknown; a sleeping wireless mouse reports 0 % (not charging)
            if level < 0 or (level == 0 and not charging):
                continue
            typ = str(d.type).lower()
            out.append({
                "name": d.name.replace(" (Receiver)", "").replace(" (Wireless)", ""),
                "icon": "mouse" if "mouse" in typ else ("keyboard" if "keyboard" in typ else
                                                        "headphones" if "headset" in typ else "devices"),
                "percent": round(level),
                "charging": charging,
                "source": "openrazer",
                "key": "openrazer:" + str(d.serial),   # stable per device
            })
        except Exception:
            pass  # device asleep or switched off

    # Headsets via HeadsetControl
    if shutil.which("headsetcontrol"):
        try:
            r = subprocess.run(["headsetcontrol", "-b", "-o", "json"],
                               capture_output=True, text=True, timeout=8)
            data = json.loads(r.stdout or "{}")
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
            data = {}
        for d in data.get("devices", []):
            b = d.get("battery") or {}
            status = b.get("status", "")
            level = int(b.get("level", -1))
            if status not in ("BATTERY_AVAILABLE", "BATTERY_CHARGING") or level < 0:
                continue
            out.append({
                "name": d.get("device") or d.get("product") or "Headset",
                "icon": "headphones",
                "percent": level,
                "charging": status == "BATTERY_CHARGING",
                "source": "headsetcontrol",
            })

    # Logitech (Unifying/Bolt/Bluetooth) via Solaar's library
    out.extend(solaar_devices())

    # iPhone via BlueFerry
    out.extend(blueferry_phone())

    # AirPods/Beats and Apple Watch via the BlueFerry accessory plugins
    out.extend(blueferry_accessories(activate))

    # unique keys for sources without a serial (two identical headsets must
    # not share a warning); Razer devices already have their serial as key
    seen = {}
    for d in out:
        if "key" in d:
            continue
        base = d["source"] + ":" + d["name"]
        seen[base] = seen.get(base, 0) + 1
        d["key"] = base if seen[base] == 1 else f"{base}#{seen[base]}"
    return {"devices": out, "problems": problems}


def accessory_events():
    """A pipe that becomes readable when a BlueFerry plugin (AirPods, Watch,
    iPhone charging) signals Changed or comes and goes on the bus; None
    without dbus-python and PyGObject. Listening never starts a plugin."""
    try:
        import threading
        import dbus
        from dbus.mainloop.glib import DBusGMainLoop
        from gi.repository import GLib
        bus = dbus.SessionBus(mainloop=DBusGMainLoop(), private=True)
        r, w = os.pipe()
        os.set_blocking(w, False)

        def wake(*_args):
            try:
                os.write(w, b"x")
            except BlockingIOError:
                pass   # a wake-up is pending already

        plugins = [(plugin_id, ACCESSORY_IFACE) for plugin_id in ACCESSORY_PLUGINS]
        for plugin_id, iface in plugins + [(CHARGING_PLUGIN, CHARGING_IFACE)]:
            name = accessory_bus_name(plugin_id)
            bus.add_signal_receiver(wake, "Changed", iface, name, ACCESSORY_PATH)
            bus.add_signal_receiver(wake, "NameOwnerChanged", "org.freedesktop.DBus",
                                    "org.freedesktop.DBus", "/org/freedesktop/DBus",
                                    arg0=name)
        def run():
            # holds the private connection: it would be collected otherwise
            listener = bus
            GLib.MainLoop().run()
            listener.close()

        threading.Thread(target=run, daemon=True).start()
        return r
    except Exception:
        return None   # plain polling


def watch(interval):
    """Print a JSON line whenever the result changes; wake early on udev
    events and on a BlueFerry plugin's Changed signal."""
    try:
        import pyudev
        mon = pyudev.Monitor.from_netlink(pyudev.Context())
        for sub in ("usb", "hidraw", "power_supply"):
            mon.filter_by(sub)
        mon.start()
    except Exception:
        mon = None   # no pyudev: plain polling
    events = accessory_events()
    last = None
    parent = os.getppid()
    activate = True   # start the accessory plugins once, then only follow them
    while True:
        # the shell went away (restart/crash): stop instead of lingering on
        if os.getppid() != parent:
            return
        cur = json.dumps(collect(activate), ensure_ascii=False)
        activate = False
        if cur != last:
            print(cur, flush=True)
            last = cur
        deadline = time.time() + interval
        while (left := deadline - time.time()) > 0:
            if os.getppid() != parent:
                return
            left = min(left, 10)
            sources = [s for s in (mon, events) if s is not None]
            if not sources:
                time.sleep(left)
                continue
            ready = select.select(sources, [], [], left)[0]
            if not ready:
                continue
            if mon is not None and mon in ready:
                # let the device settle, then swallow the rest of the burst
                time.sleep(1.5)
                while mon.poll(timeout=0) is not None:
                    pass
            if events is not None and events in ready:
                time.sleep(0.3)   # pods and case change in quick succession
                os.read(events, 4096)
            break


if "--watch" in sys.argv:
    i = sys.argv.index("--watch")
    try:
        secs = int(sys.argv[i + 1])
    except (IndexError, ValueError):
        secs = 60
    try:
        watch(max(5, secs))
    except (KeyboardInterrupt, BrokenPipeError):
        pass
else:
    print(json.dumps(collect(activate=True), ensure_ascii=False))
