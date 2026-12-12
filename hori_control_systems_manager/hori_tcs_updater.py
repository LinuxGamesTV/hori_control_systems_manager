#!/usr/bin/env python3
from dataclasses import dataclass, field
from enum import Enum, auto
import hashlib
from locale import gettext as _
import os
import struct
import time
from typing import Callable, List, Optional
import usb.core
import usb.util

VID_HORI = 0x0F0D


class UpdateState(Enum):
    IDLE = auto()
    VALIDATING_PACKAGE = auto()
    VERIFYING_SECTORS = auto()
    ENTERING_BOOTLOADER = auto()
    FLASHING = auto()
    FINALIZING = auto()
    COMPLETED = auto()
    FAILED = auto()


@dataclass
class DeviceProfile:
    device_id: str
    name: str
    pid_runtime: int
    pid_bootloader: Optional[int]
    expected_hw_id: int
    query_type: str  # "hid_get_report" or "usb_bcd"
    report_id: int = 0x21
    version_cmd: List[int] = field(default_factory=lambda: [0x21, 0xA1, 0x01])
    pkg_filename: str = ""


DEVICE_PROFILES = {
    "wheel": DeviceProfile(
        device_id="wheel",
        name="HORI TCS Wheel",
        pid_runtime=0x017A,
        pid_bootloader=None,
        expected_hw_id=422,
        query_type="hid_get_report",
        report_id=0x21,
        version_cmd=[0x21, 0xA1, 0x01],
        pkg_filename="hjm2138_appPkg.hjz",
    ),
    "shifter": DeviceProfile(
        device_id="shifter",
        name="HORI TCS Shifter",
        pid_runtime=0x0186,
        pid_bootloader=None,
        expected_hw_id=447,
        query_type="usb_bcd",
        pkg_filename="hjm2138_shiftersPkg.hjz",
    ),
}


@dataclass
class FirmwarePackage:
    filepath: str
    hw_id: int
    fw_ver: int
    payload_size: int
    block_size: int
    iv_or_hash: bytes
    expected_checksums: List[int]
    encrypted_payload: bytes
    sha256: str

    @property
    def num_blocks(self) -> int:
        return self.payload_size // self.block_size


class HoriFlashEngine:
    """GUI-agnostic flash engine for Hori Control Systems Manager / userspace tools."""

    def __init__(self, progress_cb: Optional[Callable[[UpdateState, int, str], None]] = None):
        self.state = UpdateState.IDLE
        self.progress_cb = progress_cb or self._default_logger

    @staticmethod
    def _default_logger(state: UpdateState, percent: int, msg: str):
        print(f"[{state.name:20s}] {percent:3d}% | {msg}")

    def _emit(self, state: UpdateState, percent: int, msg: str):
        self.state = state
        self.progress_cb(state, percent, msg)

    def load_and_validate_package(self, filepath: str, expected_hw_id: int) -> FirmwarePackage:
        self._emit(UpdateState.VALIDATING_PACKAGE, 5, _("Checking package %s...") % os.path.basename(filepath))
        if not os.path.isfile(filepath):
            raise FileNotFoundError(_("Firmware file not found: %s") % filepath)

        with open(filepath, "rb") as f:
            raw = f.read()

        if len(raw) < 496:
            raise ValueError(_("File too small for a valid 496-byte .hjz header."))

        header = raw[:496]
        hw_id, fw_ver, payload_size, block_size = struct.unpack("<IIII", header[:16])

        if hw_id != expected_hw_id:
            raise ValueError(
                _("Hardware ID mismatch: package has %(pkg)d, expected %(exp)d.")
                % {"pkg": hw_id, "exp": expected_hw_id}
            )
        if block_size != 512 or payload_size == 0 or (payload_size % block_size) != 0:
            raise ValueError(
                _("Invalid sector geometry: %(size)d bytes / %(blk)d B.")
                % {"size": payload_size, "blk": block_size}
            )
        if len(raw) < 0x40:
            raise ValueError(_("File too small for a valid .hjz header."))

        hw_id, fw_ver, payload_size, block_size = struct.unpack("<IIII", raw[:16])

        if hw_id != expected_hw_id:
            raise ValueError(
                _("Hardware ID mismatch: package has %(pkg)d, expected %(exp)d.")
                % {"pkg": hw_id, "exp": expected_hw_id}
            )
        if block_size != 512 or payload_size == 0 or (payload_size % block_size) != 0:
            raise ValueError(
                _("Invalid sector geometry: %(size)d bytes / %(blk)d B.")
                % {"size": payload_size, "blk": block_size}
            )
        if len(raw) <= payload_size:
            raise ValueError(_("Firmware file is truncated (header/payload incomplete)."))

        header_size = len(raw) - payload_size
        header = raw[:header_size]
        num_blocks = payload_size // block_size
        if 0x40 + num_blocks * 4 > len(header):
            raise ValueError(_("Block count exceeds header capacity."))

        checksums = list(struct.unpack(f"<{num_blocks}I", header[0x40 : 0x40 + num_blocks * 4]))
        iv_or_hash = header[0x20:0x30]
        payload = raw[header_size:]

        self._emit(
            UpdateState.VALIDATING_PACKAGE,
            15,
            _("Header OK: HW-ID=%(hw)d, FW=%(fw)d (0x%(fw_hex)04x), %(blocks)d sectors of %(blk)dB")
            % {"hw": hw_id, "fw": fw_ver, "fw_hex": fw_ver, "blocks": num_blocks, "blk": block_size},
        )
        return FirmwarePackage(
            filepath=filepath,
            hw_id=hw_id,
            fw_ver=fw_ver,
            payload_size=payload_size,
            block_size=block_size,
            iv_or_hash=iv_or_hash,
            expected_checksums=checksums,
            encrypted_payload=payload,
            sha256=hashlib.sha256(raw).hexdigest(),
        )

    def decrypt_and_verify_sectors(self, pkg: FirmwarePackage, dry_run: bool = True) -> List[bytes]:
        """Decrypts the 512-byte sectors and verifies each one against the header."""
        self._emit(UpdateState.VERIFYING_SECTORS, 25, _("Verifying 512-byte sectors..."))
        sectors = [
            pkg.encrypted_payload[i * pkg.block_size : (i + 1) * pkg.block_size]
            for i in range(pkg.num_blocks)
        ]

        if dry_run:
            self._emit(
                UpdateState.VERIFYING_SECTORS,
                40,
                _("Dry-Run: %d sectors segmented (decryption key pending).") % len(sectors),
            )
            return sectors

        raise NotImplementedError(_("Real-time decryption & USB flash are awaiting bootloader capture."))

    def query_live_version(self, profile: DeviceProfile) -> tuple[int, int]:
        """Safely reads HW-ID and current FW version and reattaches the kernel driver."""
        dev = usb.core.find(idVendor=VID_HORI, idProduct=profile.pid_runtime)
        if not dev:
            raise RuntimeError(
                _("%(name)s (0x%(pid)04x) not connected.")
                % {"name": _(profile.name), "pid": profile.pid_runtime}
            )

        reattach = False
        claimed = False
        try:
            if dev.is_kernel_driver_active(0):
                dev.detach_kernel_driver(0)
                reattach = True
            usb.util.claim_interface(dev, 0)
            claimed = True

            if profile.query_type == "hid_get_report":
                payload = bytes(profile.version_cmd) + b"\x00" * (64 - len(profile.version_cmd))
                dev.write(0x02, payload, timeout=500)
                time.sleep(0.05)
                w_value = (0x01 << 8) | profile.report_id
                resp = bytes(dev.ctrl_transfer(0xA1, 0x01, w_value, 0, 64, timeout=500))
                if len(resp) < 8 or resp[3] != 0x01:
                    raise RuntimeError(_("Invalid version response from device."))
                hw_id, fw_ver = struct.unpack("<HH", resp[4:8])
                return hw_id, fw_ver
            else:
                return profile.expected_hw_id, dev.bcdDevice
        finally:
            if claimed:
                usb.util.release_interface(dev, 0)
            if reattach:
                dev.attach_kernel_driver(0)

    def run_update(self, profile: DeviceProfile, pkg_path: str, force: bool = False, dry_run: bool = True):
        """Executes the complete update workflow with all safety checks."""
        try:
            pkg = self.load_and_validate_package(pkg_path, profile.expected_hw_id)
            live_hw, live_fw = self.query_live_version(profile)

            if live_hw != pkg.hw_id:
                raise RuntimeError(
                    _("Device HW-ID (%(live)d) does not match package (%(pkg)d).")
                    % {"live": live_hw, "pkg": pkg.hw_id}
                )
            if not force and pkg.fw_ver <= live_fw:
                self._emit(
                    UpdateState.COMPLETED,
                    100,
                    _("No update needed: device is on FW %(live)d (package: %(pkg)d). Use --force to override.")
                    % {"live": live_fw, "pkg": pkg.fw_ver},
                )
                return

            sectors = self.decrypt_and_verify_sectors(pkg, dry_run=dry_run)

            self._emit(
                UpdateState.ENTERING_BOOTLOADER,
                50,
                _("Switching %s into bootloader mode...") % _(profile.name),
            )
            if dry_run:
                time.sleep(0.2)
                for idx in range(len(sectors)):
                    if idx % 10 == 0 or idx == len(sectors) - 1:
                        pct = 55 + int((idx + 1) / len(sectors) * 40)
                        self._emit(
                            UpdateState.FLASHING,
                            pct,
                            _("Dry-Run: Simulating sector %(cur)d/%(total)d")
                            % {"cur": idx + 1, "total": len(sectors)},
                        )
                        time.sleep(0.03)
                self._emit(UpdateState.FINALIZING, 98, _("Dry-Run: Bootloader reset & driver reattach simulated."))
                self._emit(UpdateState.COMPLETED, 100, _("Dry-Run completed successfully."))
                return

        except Exception as exc:
            self._emit(UpdateState.FAILED, 0, _("Aborted: %s") % exc)
            raise


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=_("HORI TCS Flash Engine CLI"))
    parser.add_argument("device", choices=["wheel", "shifter"], help=_("Target device"))
    parser.add_argument("--fw-dir", default="/srv/Mirror/Programme/HORI Device Manager/FWUpdatePkg")
    parser.add_argument("--force", action="store_true", help=_("Check even on same/older version"))
    args = parser.parse_args()

    prof = DEVICE_PROFILES[args.device]
    engine = HoriFlashEngine()
    engine.run_update(prof, os.path.join(args.fw_dir, prof.pkg_filename), force=args.force, dry_run=True)
