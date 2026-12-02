"""ROTOR discovery and the scoped Windows Bluetooth profile request."""

import asyncio
import logging
import re
from collections import defaultdict
from sys import platform
from typing import Literal

from bleak import BleakScanner
from bleak.uuids import normalize_uuid_str

CYCLING_POWER_SERVICE = normalize_uuid_str("1818")
WindowsConnectionProfile = Literal["balanced", "throughput_optimized"]
logger = logging.getLogger(__name__)


async def scan_devices(timeout, sensor_id=None):
    labels = defaultdict(set)
    target_id = str(sensor_id).strip().lstrip("0") if sensor_id is not None else ""

    def identify(device, advertisement):
        names = [name.casefold() for name in (advertisement.local_name, device.name) if name]
        clues = labels[device.address]
        if any(term in name for name in names for term in ("rotor", "inpower", "inspider")):
            clues.add("ROTOR name")
        advertised_ids = [number.lstrip("0") for name in names for number in re.findall(r"[0-9]+", name)]
        if target_id and target_id in advertised_ids:
            clues.add("ROTOR sensor ID")
        if 0x0323 in advertisement.manufacturer_data:
            clues.add("ROTOR company ID")
        if CYCLING_POWER_SERVICE in advertisement.service_uuids:
            clues.add("Cycling Power")

    advertisements = await BleakScanner.discover(timeout=timeout, return_adv=True, detection_callback=identify)
    return [(device, advertisement, labels[device.address]) for device, advertisement in advertisements.values()]


async def request_windows_connection_profile(address, cleanup, profile: WindowsConnectionProfile):
    if platform != "win32":
        return

    try:
        from winrt.windows.devices.bluetooth import BluetoothLEDevice, BluetoothLEPreferredConnectionParameters

        numeric_address = int(address.replace(":", ""), 16)
        link = await asyncio.wait_for(BluetoothLEDevice.from_bluetooth_address_async(numeric_address), timeout=3.0)
        if link is None:
            logger.warning("Windows could not open a handle for the %s Bluetooth profile request.", profile)
            return
        cleanup.callback(link.close)
        preference = getattr(BluetoothLEPreferredConnectionParameters, profile)
        request = link.request_preferred_connection_parameters(preference)
        cleanup.callback(request.close)
        logger.info("Windows Bluetooth profile request (%s): %s.", profile, request.status.name)
    except (AttributeError, ImportError, OSError, asyncio.TimeoutError) as error:
        logger.warning("Windows Bluetooth profile request (%s) unavailable: %s.",
                       profile, error or type(error).__name__)
