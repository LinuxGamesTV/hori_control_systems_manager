from evdev import ecodes, InputDevice
import grp
import logging
import os
import pwd
import re
import select
import time
from . import wheel_ids as wid

logging.basicConfig(level=logging.DEBUG)

# Settings stored in the wheel itself, which some drivers expose as integer
# sysfs attributes (currently hid-hori for the HORI Truck Control System).
# They are shown only when the attribute exists.
DEVICE_SETTINGS = [
    'wheel_deadzone',
    'wheel_sensitivity',
    'throttle_sensitivity',
    'brake_sensitivity',
    'clutch_sensitivity',
    'ffb_strength',
    'ffb_vibration',
    'stick_level',
    'virtual_mouse',
]

class Device:

    last_axis_value = {
        ecodes.ABS_X: 0,
        ecodes.ABS_Y: 0,
        ecodes.ABS_Z: 0,
        ecodes.ABS_RX: 0,
        ecodes.ABS_RY: 0,
        ecodes.ABS_RZ: 0,
        ecodes.ABS_THROTTLE: 0,
        ecodes.ABS_BRAKE: 0,
    }

    def __init__(self, device_manager, data):
        self.device_manager = device_manager
        self.input_device = None
        self.id = None
        self.vendor_id = None
        self.product_id = None
        self.usb_id = None
        self.dev_path = None
        self.dev_name = None
        self.name = None
        self.ready = True
        self.max_range = None
#        self.hori_wheel_axis = None

        self.set(data)

    def set(self, data):
        for key, value in data.items():
            setattr(self, key, value)

    def close(self):
        if self.input_device is not None:
            self.input_device.close()
            self.input_device = None

    def disable(self):
        self.dev_name = None
        self.ready = False
        self.close()

    def enable(self):
        self.ready = True

    def is_ready(self):
        return self.ready

    def get_id(self):
        return self.id

    def device_file(self, filename):
        return os.path.join(self.dev_path, filename)

    def checked_device_file(self, filename):
        path = self.device_file(filename)
        if not os.access(path, os.F_OK | os.R_OK | os.W_OK):
            return False
        return path

    def check_file_permissions(self, filename):
        if filename is None:
            return True
        path = self.device_file(filename)
        if not os.access(path, os.F_OK):
            return True
        status = os.stat(path)
        logging.debug("check_file_permissions mode: %s user: %s group: %s file: %s", oct(status.st_mode & 0o777),
                pwd.getpwuid(status.st_uid)[0], grp.getgrgid(status.st_gid)[0], path)
        if os.access(path, os.R_OK | os.W_OK):
            return True
        return False

    def get_max_range(self):
        return self.max_range

    def _is_swap_active(self):
        """Prüft im sysfs 'swap', ob Wine/Proton-Achsenlayout aktiv ist (active: 1)."""
        path = self.device_file("swap")
        if not os.access(path, os.F_OK | os.R_OK):
            return False
        try:
            with open(path, "r") as file:
                data = file.read().strip()
            return "active: 1" in data
        except OSError:
            return False

    def list_modes(self):
        """Emulation/Swap-Modi des HORI TCS Treibers (auto, off=Native, on=Wine/Proton)."""
        path = self.checked_device_file("swap")
        if not path:
            return None
        with open(path, "r") as file:
            data = file.read().strip()

        current = "auto"
        if data.startswith("off"):
            current = "off"
        elif data.startswith("on"):
            current = "on"

        return [
            ["auto", "Auto (Native / Wine-Proton)", current == "auto"],
            ["off", "Linux Native (Wheel = Z)", current == "off"],
            ["on", "Wine / Proton (Wheel = X)", current == "on"],
        ]

    def get_mode(self):
        path = self.checked_device_file("swap")
        if not path:
            return None
        with open(path, "r") as file:
            data = file.read().strip()
        if data.startswith("off"):
            return "off"
        if data.startswith("on"):
            return "on"
        return "auto"

    def set_mode(self, emulation_mode):
        path = self.checked_device_file("swap")
        if not path:
            return False
        if emulation_mode not in ("auto", "off", "on"):
            return False
        logging.debug("Setting HORI swap mode: %s", str(emulation_mode))
        with open(path, "w") as file:
            file.write(emulation_mode)
        return True

    def get_range(self):
        path = self.checked_device_file("range")
        if not path:
            return None
        with open(path, "r") as file:
            data = file.read().strip()
        return int(data)

    def set_range(self, wrange):
        path = self.checked_device_file("range")
        if not path:
            return False
        # HORI-Treiber akzeptiert 180..1800 in exakten 90°-Schritten (oder 0 = Game Setting)
        wrange = int(wrange)
        if wrange != 0:
            wrange = max(180, min(1800, int(round(wrange / 90.0)) * 90))
        logging.debug("Setting HORI range: %s", wrange)
        with open(path, "w") as file:
            file.write(str(wrange))
        return True

    def get_autocenter(self):
        path = self.checked_device_file("autocenter")
        if not path:
            capabilities = self.get_capabilities()
            if ecodes.EV_FF in capabilities and ecodes.FF_AUTOCENTER in capabilities[ecodes.EV_FF]:
                return 0
            else:
                return None
        with open(path, "r") as file:
            data = file.read()
        autocenter = data.strip()
        return int(round((int(autocenter) * 100) / 65535))

    def set_autocenter(self, autocenter):
        if autocenter > 100:
            autocenter = 100
        autocenter = str(int(autocenter / 100.0 * 65535))
        logging.debug("Setting autocenter strength: %s", autocenter)
        path = self.checked_device_file("autocenter")
        if path:
            with open(path, "w") as file:
                file.write(autocenter)
        else:
            input_device = self.get_input_device()
            input_device.write(ecodes.EV_FF, ecodes.FF_AUTOCENTER, int(autocenter))
        return True

    def get_ff_gain(self):
        path = self.checked_device_file("gain")
        if not path:
            capabilities = self.get_capabilities()
            if ecodes.EV_FF in capabilities and ecodes.FF_GAIN in capabilities[ecodes.EV_FF]:
                return 100
            else:
                return None
        with open(path, "r") as file:
            data = file.read()
        gain = int(data.strip())
        return int(round((int(gain) * 100) / 65535))

    def set_ff_gain(self, gain):
        if gain > 100:
            gain = 100
        gain = str(int(gain / 100.0 * 65535))
        logging.debug("Setting FF gain: %s", gain)
        path = self.checked_device_file("gain")
        if path:
            with open(path, "w") as file:
                file.write(gain)
        else:
            input_device = self.get_input_device()
            input_device.write(ecodes.EV_FF, ecodes.FF_GAIN, int(gain))

    def get_spring_level(self):
        path = self.checked_device_file("spring_level")
        if not path:
            return None
        with open(path, "r") as file:
            data = file.read()
        spring_level = data.strip()
        return int(spring_level)

    def set_spring_level(self, level):
        path = self.checked_device_file("spring_level")
        if not path:
            return False
        level = str(level)
        logging.debug("Setting spring level: %s", level)
        with open(path, "w") as file:
            file.write(level)
        return True

    def get_damper_level(self):
        path = self.checked_device_file("damper_level")
        if not path:
            return None
        with open(path, "r") as file:
            data = file.read()
        damper_level = data.strip()
        return int(damper_level)

    def set_damper_level(self, level):
        path = self.checked_device_file("damper_level")
        if not path:
            return False
        level = str(level)
        logging.debug("Setting damper level: %s", level)
        with open(path, "w") as file:
            file.write(level)
        return True

    def get_friction_level(self):
        path = self.checked_device_file("friction_level")
        if not path:
            return None
        with open(path, "r") as file:
            data = file.read()
        friction_level = data.strip()
        return int(friction_level)

    def set_friction_level(self, level):
        path = self.checked_device_file("friction_level")
        if not path:
            return False
        level = str(level)
        logging.debug("Setting friction level: %s", level)
        with open(path, "w") as file:
            file.write(level)
        return True

    def get_ffb_leds(self):
        path = self.checked_device_file("ffb_leds")
        if not path:
            return None
        with open(path, "r") as file:
            data = file.read()
        ffb_leds = data.strip()
        return int(ffb_leds)

    def set_ffb_leds(self, ffb_leds):
        path = self.checked_device_file("ffb_leds")
        if not path:
            return False
        ffb_leds = str(ffb_leds)
        logging.debug("Setting FF leds: %s", ffb_leds)
        with open(path, "w") as file:
            file.write(ffb_leds)
        return True

    def get_peak_ffb_level(self):
        path = self.checked_device_file("peak_ffb_level")
        if not path:
            return None
        with open(path, "r") as file:
            data = file.read()
        peak_ffb_level = data.strip()
        return int(peak_ffb_level)

    def set_peak_ffb_level(self, peak_ffb_level):
        path = self.checked_device_file("peak_ffb_level")
        if not path:
            return False
        peak_ffb_level = str(peak_ffb_level)
        logging.debug("Setting peak FF level: %s", peak_ffb_level)
        with open(path, "w") as file:
            file.write(peak_ffb_level)
        return True

    def get_device_setting(self, name):
        path = self.checked_device_file(name)
        if not path:
            return None
        with open(path, "r") as file:
            data = file.read()
        return int(data.strip())

    def set_device_setting(self, name, value):
        path = self.checked_device_file(name)
        if not path:
            return False
        value = str(int(value))
        logging.debug("Setting %s: %s", name, value)
        with open(path, "w") as file:
            file.write(value)
        return True
    def get_invert_axes(self):
        path = self.checked_device_file("invert_axes")
        if not path:
            return None
        try:
            with open(path, "r") as file:
                data = file.read().strip()
            # Liest den führenden Hex-Wert aus "0x60 (x:0 y:0 ...)"
            return int(data.split()[0], 16)
        except (OSError, ValueError, IndexError):
            return 0

    def set_invert_axes(self, mask):
        path = self.checked_device_file("invert_axes")
        if not path:
            return False
        val = f"0x{int(mask) & 0xff:02x}"
        logging.debug("Setting invert_axes mask: %s", val)
        with open(path, "w") as file:
            file.write(val)
        return True

    def set_invert_axis(self, axis_name, enabled):
        path = self.checked_device_file("invert_axes")
        if not path:
            return False
        cmd = f"{axis_name} {1 if enabled else 0}"
        logging.debug("Setting invert_axes: %s", cmd)
        with open(path, "w") as file:
            file.write(cmd)
        return True

    def center_wheel(self):
        self.set_autocenter(100)
        time.sleep(1)
        self.set_autocenter(0)

    def check_permissions(self):
        logging.debug("check_permissions: %s", self.dev_path)
        if not os.access(self.dev_path, os.F_OK | os.R_OK | os.X_OK):
            return False
        if not self.check_file_permissions('alternate_modes'):
            return False
        if not self.check_file_permissions('range'):
            return False
        if not self.check_file_permissions('gain'):
            return False
        if not self.check_file_permissions('autocenter'):
            return False
        if not self.check_file_permissions('spring_level'):
            return False
        if not self.check_file_permissions('damper_level'):
            return False
        if not self.check_file_permissions('friction_level'):
            return False
        if not self.check_file_permissions('ffb_leds'):
            return False
        if not self.check_file_permissions('peak_ffb_level'):
            return False
        if not self.check_file_permissions('invert_axes'):
            return False
        for name in DEVICE_SETTINGS:
            if not self.check_file_permissions(name):
                return False
        return True

    def get_last_axis_value(self, axis):
        return self.last_axis_value[axis]

    def get_input_device(self):
        if self.input_device is None or self.input_device.fd == -1:
            if os.access(self.dev_name, os.R_OK):
                self.input_device = InputDevice(self.dev_name)
        return self.input_device

    def get_capabilities(self):
        return self.get_input_device().capabilities()

    def read_events(self, timeout):
        input_device = self.get_input_device()
        if input_device is not None and input_device.fd != -1:
            r, _, _ = select.select({input_device.fd: input_device}, [], [], timeout)
            if input_device.fd in r:
                for event in input_device.read():
                    event = self.normalize_event(event)
                    if event is None:
                        continue
                    if event.type == ecodes.EV_ABS and event.code in self.last_axis_value:
                        self.last_axis_value[event.code] = event.value
                    yield event
                    
    def normalize_event(self, event):
        """
        Normalisiert die Achsen des HORI TCS Treibers auf 0..65535 (alle Achsen haben 65535):
          - ABS_Z/ABS_X  (0..65535) : Lenkung
          - ABS_TROTTLE  (0..65535) : Gas (Throttle)
          - ABS_BRAKE  (0..65535) : Bremse (Brake)
          - ABS_RZ (0..65535) : Kupplung (Clutch)
        """
        if event.type != ecodes.EV_ABS:
            return event

        if self.usb_id == wid.HORI_TCS_WHEEL:
            swap_active = self._is_swap_active()

            # 1. Lenkachse bestimmen (Native: ABS_Z -> ABS_X, Wine/Proton: bereits ABS_X)
            if not swap_active:
                if event.code == ecodes.ABS_Z:
                    event.code = ecodes.ABS_X
                    return event
                # Mini-Stick-Achsen (X und Y im Native-Modus) ausfiltern
                if event.code in (ecodes.ABS_X, ecodes.ABS_Y):
                    return None
            else:
                if event.code == ecodes.ABS_X:
                    return event
                # Mini-Stick-Achsen (Y und Z im Wine-Modus) ausfiltern
                if event.code in (ecodes.ABS_Y, ecodes.ABS_Z):
                    return None

            # 2. Pedale bleiben 1:1 auf 0..65535 und werden nur auf die Standard-Codes gemappt:
            # Gas: ABS_THROTTLE
            if event.code == ecodes.ABS_THROTTLE:
                return event

            # Bremse: ABS_BRAKE 
            if event.code == ecodes.ABS_BRAKE:
                return event

            # Kupplung: ABS_CLUTCH / ABS_RZ (5) -> ABS_RZ
            if event.code == ecodes.ABS_RZ:
                return event

            # Übrige Achsen (Mini-Stick Rx/Ry, ABS_MISC) ausfiltern
            if event.code in (ecodes.ABS_RX, ecodes.ABS_RY, ecodes.ABS_MISC):
                return None

        return event
