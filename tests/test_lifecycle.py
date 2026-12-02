import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import DEFAULT, AsyncMock, patch

from bleak.exc import BleakError

from ble4rotor import RotorConnectionError, RotorPowerMeter, StandardModeRestoreError
from ble4rotor._protocol import COMMAND, FAST_DATA, FAST_FIELDS, STANDARD_DATA, STOP_FAST


DEVICE = SimpleNamespace(address="00:11:22:33:44:55")
BATCH = bytes.fromhex("0b0003f3150f1d030362160fea020399160fd502")


class FakeClient:
    def __init__(self, device, disconnected_callback):
        self.address = device.address
        self.disconnected_callback = disconnected_callback
        self.is_connected = False
        self.services = SimpleNamespace(get_characteristic=lambda uuid: uuid)
        self.notifications = {}
        self.operations = []
        self.fail_start = False
        self.already_streaming = False

    async def connect(self):
        self.is_connected = True

    async def disconnect(self):
        self.operations.append("disconnect")
        self.is_connected = False

    async def start_notify(self, uuid, callback):
        self.notifications[uuid] = callback
        if uuid == STANDARD_DATA and not self.already_streaming:
            self.notify(uuid, b"\x10")
        elif uuid == FAST_DATA and self.already_streaming:
            self.notify(uuid, BATCH)

    async def write_gatt_char(self, uuid, payload, *, response):
        assert uuid == COMMAND and response
        self.operations.append(payload)
        if self.fail_start and payload[1] == 3:
            raise BleakError("start acknowledgement lost")
        if payload == STOP_FAST:
            self.already_streaming = False
            self.notify(STANDARD_DATA, b"\x10")
        else:
            self.notify(FAST_DATA, BATCH)

    def notify(self, uuid, payload):
        characteristic = SimpleNamespace(uuid=uuid, service_uuid="vendor-service", handle=22)
        self.notifications[uuid](characteristic, bytearray(payload))

    def drop_link(self):
        self.is_connected = False
        self.disconnected_callback(self)


class MeterLifecycleTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        client = patch("ble4rotor.meter.BleakClient", side_effect=FakeClient).start()
        self.addCleanup(patch.stopall)
        self.client_factory = client
        self.scan = patch("ble4rotor.meter.scan_devices", new_callable=AsyncMock).start()
        self.scan.return_value = [(DEVICE, None, {"ROTOR sensor ID"})]
        self.meter = RotorPowerMeter(sensor_id=33140, windows_fast_throughput=False)

    async def test_windows_profile_defaults_to_balanced_with_explicit_overrides(self):
        for options, expected in (
            ({}, "balanced"),
            ({"windows_connection_profile": "throughput_optimized"}, "throughput_optimized"),
            ({"windows_connection_profile": None}, None),
            ({"windows_fast_throughput": True}, "throughput_optimized"),
            ({"windows_fast_throughput": False}, None),
        ):
            with self.subTest(options=options), patch(
                "ble4rotor.meter.request_windows_connection_profile", new_callable=AsyncMock
            ) as request:
                async with RotorPowerMeter(sensor_id=33140, **options) as meter:
                    await meter.enable_fast_mode(100)
                    if expected is None:
                        request.assert_not_awaited()
                    else:
                        request.assert_awaited_once_with(DEVICE.address, meter._windows_request, expected)

    async def test_disconnect_restores_standard_and_keeps_recording(self):
        async with self.meter:
            client = self.meter._client
            await self.meter.enable_fast_mode(100)
            started = self.meter.start_logging()
            for tag in (254, 255, 255, 1):
                client.notify(FAST_DATA, bytes((tag,)) + BATCH[1:])
                await asyncio.sleep(0.01)

        recording = self.meter.stop_logging()
        self.assertEqual(client.operations, [bytes.fromhex("f0030000016400ff"), FAST_FIELDS, STOP_FAST, "disconnect"])
        self.assertFalse(self.meter.is_connected)
        self.assertEqual(recording.started_at, started)
        self.assertEqual(len(recording.batches), 4)
        self.assertEqual(recording.missing_batches, 1)
        self.assertEqual([sample.frame_number for sample in recording.samples], [0, 1, 2, 3, 4, 5, 9, 10, 11])
        self.assertAlmostEqual(recording.samples[0].torque_nm, 7.97)
        self.assertIs(self.meter.stop_logging(), recording)

    async def test_recovers_fast_mode_left_by_a_previous_connection(self):
        async with self.meter:
            client = self.meter._client
            client.already_streaming = True
            ready = self.meter._standard_ready
            with patch.object(ready, "wait", wraps=ready.wait, side_effect=[asyncio.TimeoutError, DEFAULT]):
                await self.meter.enable_fast_mode(100)

        self.assertEqual(client.operations, [
            STOP_FAST, bytes.fromhex("f0030000016400ff"), FAST_FIELDS, STOP_FAST, "disconnect",
        ])

    async def test_lost_start_acknowledgement_restores_before_retry(self):
        await self.meter.connect()
        client = self.meter._client
        client.fail_start = True
        with self.assertRaises(BleakError):
            await self.meter.enable_fast_mode()
        self.assertEqual(client.operations[-1], STOP_FAST)
        client.fail_start = False
        await self.meter.enable_fast_mode()
        await self.meter.disconnect()
        self.assertEqual(client.operations[-2:], [STOP_FAST, "disconnect"])

    async def test_lost_link_closes_session_and_preserves_partial_recording(self):
        await self.meter.connect()
        client = self.meter._client
        await self.meter.enable_fast_mode()
        self.meter.start_logging()
        client.notify(FAST_DATA, BATCH)
        client.drop_link()
        await asyncio.wait_for(self.meter.wait_for_disconnect(), timeout=0.1)
        with self.assertRaises(StandardModeRestoreError):
            await self.meter.disconnect()
        self.assertFalse(self.meter.is_connected)
        self.assertEqual(client.operations[-1], "disconnect")
        self.assertEqual(len(self.meter.stop_logging().samples), 3)
        await self.meter.connect()
        await self.meter.disconnect()

    async def test_explicit_sensor_id_rejects_other_rotor_devices(self):
        self.scan.return_value = [(DEVICE, None, {"ROTOR name"})]
        with self.assertRaises(RotorConnectionError):
            await self.meter.connect()
        self.client_factory.assert_not_called()
