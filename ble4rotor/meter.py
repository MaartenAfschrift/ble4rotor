"""Async lifecycle for a single ROTOR power meter."""

import asyncio
import logging
from contextlib import ExitStack
from operator import index
from time import perf_counter

from bleak import BleakClient
from bleak.exc import BleakError

from ._protocol import COMMAND, FAST_DATA, FAST_FIELDS, STANDARD_DATA, STOP_FAST, decode_fast_batch
from ._recording import FastBatch, Recording, build_recording
from ._transport import WindowsConnectionProfile, request_windows_connection_profile, scan_devices

logger = logging.getLogger(__name__)


class RotorConnectionError(RuntimeError):
    """The meter or the required ROTOR Bluetooth service is unavailable."""


class StandardModeRestoreError(RotorConnectionError):
    """The meter did not confirm standard mode before the connection closed."""


class RotorPowerMeter:
    """Connect and record Fast Mode on one asyncio event loop."""

    def __init__(self, *, sensor_id: int | str | None = None, address: str | None = None,
                 scan_timeout: float = 10.0, fallback_minutes: int = 1,
                 windows_fast_throughput: bool | None = None,
                 windows_connection_profile: WindowsConnectionProfile | None = "balanced"):
        self._sensor_id = sensor_id
        self._address = address.strip() if address else None
        self._scan_timeout = scan_timeout
        self._fallback_minutes = index(fallback_minutes)
        if not 1 <= self._fallback_minutes <= 255:
            raise ValueError("fallback_minutes must be between 1 and 255")
        if windows_fast_throughput is not None:
            windows_connection_profile = "throughput_optimized" if windows_fast_throughput else None
        if windows_connection_profile not in ("balanced", "throughput_optimized", None):
            raise ValueError("windows_connection_profile must be 'balanced', 'throughput_optimized', or None")
        self._windows_connection_profile = windows_connection_profile
        self._control = asyncio.Lock()
        self._client = None
        self._subscribed = set()
        self._windows_request = ExitStack()
        self._standard_ready = asyncio.Event()
        self._fast_ready = asyncio.Event()
        self._crank_ready = asyncio.Event()
        self._disconnected = asyncio.Event()
        self._may_be_fast = False
        self._rate_hz = None
        self._batches = []
        self._started_at = None
        self._ended_at = None
        self._recording_rate = None
        self._recording = None

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        try:
            await self.disconnect()
        except Exception:
            if exc_type is None:
                raise
            logger.exception("Error disconnecting the ROTOR while handling another error")

    @property
    def is_connected(self) -> bool:
        return self._client is not None and self._client.is_connected and not self._disconnected.is_set()

    async def connect(self) -> None:
        """Find the meter and open its BLE connection."""
        async with self._control:
            if self.is_connected:
                return
            if self._client is not None:
                raise RotorConnectionError("Call disconnect() to close the previous session before reconnecting.")

            devices = await scan_devices(self._scan_timeout, self._sensor_id)
            if self._address:
                matches = [device for device, _, _ in devices if device.address.casefold() == self._address.casefold()]
            elif self._sensor_id is not None:
                matches = [device for device, _, clues in devices if "ROTOR sensor ID" in clues]
            else:
                matches = [device for device, _, clues in devices if clues.intersection({"ROTOR name", "ROTOR company ID"})]
            if len(matches) != 1:
                raise RotorConnectionError(f"Found {len(matches)} matching meters. Wake the meter and check its sensor ID or BLE address.")

            self._disconnected = asyncio.Event()
            self._standard_ready.clear()
            client = BleakClient(matches[0], disconnected_callback=self._on_disconnect)
            try:
                await client.connect()
            except BaseException:
                if client.is_connected:
                    await client.disconnect()
                raise
            self._client = client

    async def enable_fast_mode(self, rate_hz: int = 100) -> None:
        """Request a rate and wait until the meter sends crank angle and torque."""
        rate_hz = index(rate_hz)
        if not 1 <= rate_hz <= 255:
            raise ValueError("rate_hz must be between 1 and 255")

        async with self._control:
            if not self.is_connected:
                raise RotorConnectionError("Connect to the meter before enabling Fast Mode.")
            if self._rate_hz == rate_hz:
                return
            if self._may_be_fast:
                raise RotorConnectionError("Disconnect before requesting another Fast Mode rate.")

            client = self._client
            required = (STANDARD_DATA, FAST_DATA, COMMAND)
            if any(client.services.get_characteristic(uuid) is None for uuid in required):
                raise RotorConnectionError("The connected device does not expose ROTOR Fast Mode.")

            try:
                if self._windows_connection_profile is not None:
                    await request_windows_connection_profile(client.address, self._windows_request,
                                                             self._windows_connection_profile)
                self._fast_ready.clear()
                self._crank_ready.clear()
                for uuid in (STANDARD_DATA, FAST_DATA):
                    if uuid not in self._subscribed:
                        await asyncio.wait_for(client.start_notify(uuid, self._receive), timeout=5.0)
                        self._subscribed.add(uuid)
                try:
                    await asyncio.wait_for(self._standard_ready.wait(), timeout=5.0)
                except asyncio.TimeoutError as error:
                    if not self._fast_ready.is_set():
                        raise RotorConnectionError("The meter sent no standard-mode packet. Keep the cranks moving and retry.") from error
                    logger.info("Meter is still streaming in Fast Mode. Restoring standard mode before recording.")
                    await self._restore_standard_mode()

                self._fast_ready.clear()
                self._may_be_fast = True  # A write can reach the meter before its acknowledgement is lost.
                start = bytes((0xF0, 0x03, 0, 0, self._fallback_minutes, rate_hz, 0, 0xFF))
                await asyncio.wait_for(client.write_gatt_char(COMMAND, start, response=True), timeout=5.0)
                await asyncio.wait_for(self._fast_ready.wait(), timeout=8.0)
                self._crank_ready.clear()
                await asyncio.wait_for(client.write_gatt_char(COMMAND, FAST_FIELDS, response=True), timeout=5.0)
                await asyncio.wait_for(self._crank_ready.wait(), timeout=8.0)
            except BaseException:
                try:
                    if self._may_be_fast:
                        await self._restore_standard_mode()
                except StandardModeRestoreError:
                    logger.exception("Fast Mode setup failed and standard mode could not be confirmed")
                finally:
                    self._windows_request.close()
                raise
            self._rate_hz = rate_hz

    def start_logging(self) -> float:
        """Begin a fresh in-memory recording and return its perf_counter start time."""
        if not self.is_connected or self._rate_hz is None:
            raise RotorConnectionError("Enable Fast Mode before starting a recording.")
        if self._started_at is not None and self._ended_at is None:
            raise RuntimeError("A recording is already in progress.")
        self._batches = []
        self._recording = None
        self._recording_rate = self._rate_hz
        self._ended_at = None
        self._started_at = perf_counter()
        return self._started_at

    def stop_logging(self) -> Recording:
        """Stop recording and return the samples, even after a disconnect."""
        if self._started_at is None:
            raise RuntimeError("Start a recording before calling stop_logging().")
        self._finish_logging()
        if self._recording is None:
            self._recording = build_recording(self._started_at, self._ended_at, self._recording_rate, self._batches)
            self._batches = []
        return self._recording

    async def wait_for_disconnect(self) -> None:
        """Wait for the current connection to close."""
        await self._disconnected.wait()

    async def disconnect(self) -> None:
        """Stop logging, restore standard mode, and close the BLE connection."""
        async with self._control:
            client = self._client
            if client is None:
                return
            self._finish_logging()
            try:
                if self._may_be_fast:
                    await self._restore_standard_mode()
            finally:
                try:
                    self._windows_request.close()
                finally:
                    try:
                        await client.disconnect()
                    finally:
                        self._client = None
                        self._may_be_fast = False
                        self._rate_hz = None
                        self._subscribed.clear()
                        self._disconnected.set()

    async def _restore_standard_mode(self):
        self._rate_hz = None
        self._standard_ready.clear()
        try:
            if not self.is_connected:
                raise RotorConnectionError("The Bluetooth link closed before the stop command.")
            await asyncio.wait_for(self._client.write_gatt_char(COMMAND, STOP_FAST, response=True), timeout=5.0)
            await asyncio.wait_for(self._standard_ready.wait(), timeout=8.0)
        except (BleakError, RotorConnectionError, OSError, asyncio.TimeoutError) as error:
            raise StandardModeRestoreError(
                "Could not confirm standard mode. Wait for the meter's Fast Mode fallback before retrying."
            ) from error
        self._may_be_fast = False
        logger.info("Confirmed return to standard mode.")

    def _finish_logging(self):
        if self._started_at is not None and self._ended_at is None:
            self._ended_at = perf_counter()

    def _on_disconnect(self, client):
        if self._client is client:
            self._finish_logging()
            self._disconnected.set()

    def _receive(self, characteristic, payload):
        if characteristic.uuid == STANDARD_DATA:
            if payload and payload[0] == 0x10:
                self._standard_ready.set()
            return

        received_at = perf_counter()
        if self._started_at is not None and self._ended_at is None:
            self._batches.append(FastBatch(received_at, bytes(payload), characteristic.service_uuid, characteristic.handle))
        if len(payload) == 20:
            self._fast_ready.set()
            if not self._crank_ready.is_set() and any("torque_counts" in frame for frame in decode_fast_batch(payload)["frames"]):
                self._crank_ready.set()
