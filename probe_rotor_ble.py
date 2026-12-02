"""Explore Bluetooth Low Energy data from a ROTOR cycling power meter.

Install this example from its folder with: python -m pip install ".[plot]"
Turn the cranks to wake the meter, then run this script in a terminal or IDE.
The scan looks for ROTOR branding, the sensor ID, and ROTOR's Bluetooth company
ID. Set DEVICE_ADDRESS if you already know the meter's Bluetooth address.
Close the ROTOR app if it already holds the BLE connection.

Fast Mode requests 100 torque/angle samples per second by default. After the
capture, the probe restores standard mode. Set FAST_RATE_HZ to None for a
standard BLE recording. Fast Mode sample time is reconstructed from the meter's
batch counter. On Windows 11 the probe requests a high-throughput connection
for Fast Mode. Standard signals are plotted against laptop arrival time.
"""

import asyncio
import csv
import json
import logging
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from statistics import median
from struct import error as StructError, iter_unpack, unpack_from
from sys import platform
from time import perf_counter
from warnings import warn

import matplotlib.pyplot as plt
import numpy as np
from bleak import BleakClient
from bleak.exc import BleakError
from bleak.uuids import normalize_uuid_str
from matplotlib.font_manager import findfont


from ble4rotor import RotorConnectionError, RotorPowerMeter, StandardModeRestoreError
from ble4rotor._protocol import FAST_DATA as ROTOR_FAST_DATA
from ble4rotor._protocol import FRAMES_PER_BATCH, decode_fast_batch
from ble4rotor._transport import CYCLING_POWER_SERVICE, scan_devices


# %% Settings
DEVICE_ADDRESS = ""  # Optional exact Bluetooth address of the meter.
SENSOR_ID = ""  # Optional sensor ID from the meter's advertised name.
SCAN_ONLY = False  # True lists nearby BLE devices without connecting.
SCAN_SECONDS = 10.0
CAPTURE_SECONDS = 10.0
FAST_RATE_HZ = 100  # Set to None to record standard BLE notifications.
FAST_TIMEOUT_MINUTES = 1  # Device fallback if the stop command cannot be delivered.
WINDOWS_CONNECTION_PROFILE = "balanced"  # Use "throughput_optimized" for comparison or None to skip.
OUTPUT_DIR = Path(__file__).resolve().parent / "captures"
SHOW_FIGURE = True

# Set a measured or documented notification rate here, keyed by characteristic UUID.
# For example, use {"2a63": 2.0} if your meter sends two Power Measurement notifications per second.
EXPECTED_NOTIFICATION_HZ = {}

# FIGURE OUTPUT DIRECTORY - EDIT HERE
FIGURE_OUTPUT_DIR = Path(__file__).resolve().parent / "figures"
FONT_SIZE = 12
AXIS_LINE_WIDTH = 1.5
SAMPLE_MARKER_SIZE = 4.0
MARKER_EDGE_WIDTH = 1.0

POWER_MEASUREMENT = normalize_uuid_str("2a63")
POWER_VECTOR = normalize_uuid_str("2a64")
expected_rates = {normalize_uuid_str(uuid): rate for uuid, rate in EXPECTED_NOTIFICATION_HZ.items()}


# %% Decode standard Bluetooth Cycling Power payloads
# Bluetooth SIG GATT Specification Supplement, sections 3.74 and 3.75.
# Custom ROTOR payloads are preserved in hex for analysis.
def decode_measurement(payload):
    flags, power_w = unpack_from("<Hh", payload)
    values = {"power_w": power_w}
    offset = 4
    if flags & 0x01:
        balance, = unpack_from("<B", payload, offset)
        values["pedal_balance_percent"] = balance / 2
        values["pedal_balance_reference"] = "left" if flags & 0x02 else "unknown"
        offset += 1
    if flags & 0x04:
        torque, = unpack_from("<H", payload, offset)
        values["accumulated_torque_nm"] = torque / 32
        values["accumulated_torque_source"] = "crank" if flags & 0x08 else "wheel"
        offset += 2
    if flags & 0x10:
        offset += 6  # Wheel revolution data precede crank revolution data.
    if flags & 0x20:
        values["crank_revolutions"], values["crank_event_ticks"] = unpack_from("<HH", payload, offset)
    return values


def decode_vector(payload):
    flags, = unpack_from("<B", payload)
    values = {}
    offset = 1
    if flags & 0x01:
        values["crank_revolutions"], values["crank_event_ticks"] = unpack_from("<HH", payload, offset)
        offset += 4
    if flags & 0x02:
        values["first_crank_angle_deg"], = unpack_from("<H", payload, offset)
        offset += 2

    # The array contains either signed force samples (N) or torque samples (1/32 N m).
    array_flags = flags & 0x0C
    if array_flags == 0x04:
        values["force_samples_n"] = [value for value, in iter_unpack("<h", payload[offset:])]
    elif array_flags == 0x08:
        values["torque_samples_nm"] = [value / 32 for value, in iter_unpack("<h", payload[offset:])]
    elif array_flags == 0x0C:
        raise ValueError("Cycling Power Vector sets both force and torque array flags")
    return values


# %% Scan and record
async def capture_fast_mode():
    meter = RotorPowerMeter(sensor_id=SENSOR_ID or None, address=DEVICE_ADDRESS or None,
                           scan_timeout=SCAN_SECONDS, fallback_minutes=FAST_TIMEOUT_MINUTES,
                           windows_connection_profile=WINDOWS_CONNECTION_PROFILE)
    print("Connecting to the ROTOR. Wake the meter now.")
    try:
        async with meter:
            print(f"Requesting ROTOR Fast Mode at {FAST_RATE_HZ} Hz.")
            await meter.enable_fast_mode(FAST_RATE_HZ)
            print(f"Recording for {CAPTURE_SECONDS:g} seconds. Keep pedaling.")
            meter.start_logging()
            try:
                await asyncio.wait_for(meter.wait_for_disconnect(), timeout=CAPTURE_SECONDS)
            except asyncio.TimeoutError:
                pass
            else:
                print("The meter disconnected during capture.")
            recording = meter.stop_logging()
    except StandardModeRestoreError as error:
        warn(str(error))
    return recording


async def capture_standard_mode():
    print(f"Scanning for BLE advertisements for {SCAN_SECONDS:g} seconds. Wake the meter now.")
    devices = await scan_devices(SCAN_SECONDS, SENSOR_ID or None)
    candidates = []
    for device, advertisement, clues in sorted(devices, key=lambda row: -row[1].rssi):
        name = advertisement.local_name or device.name or "(unnamed)"
        suffix = f" [{', '.join(sorted(clues))}]" if clues else ""
        print(f"  {device.address}  {advertisement.rssi:4} dBm  {name}{suffix}")
        if DEVICE_ADDRESS:
            matches = device.address.casefold() == DEVICE_ADDRESS.strip().casefold()
        elif SENSOR_ID:
            matches = "ROTOR sensor ID" in clues
        else:
            matches = bool(clues.intersection({"ROTOR name", "ROTOR company ID"}))
        if matches:
            candidates.append(device)
    if SCAN_ONLY:
        return None
    if len(candidates) != 1:
        raise RotorConnectionError(f"Found {len(candidates)} matching meters. Check SENSOR_ID or set DEVICE_ADDRESS.")

    disconnected = asyncio.Event()
    packets = []

    def receive(characteristic, payload):
        packets.append((perf_counter(), characteristic, bytes(payload)))

    device = candidates[0]
    print(f"Connecting to {device.address} ...")
    async with BleakClient(device, disconnected_callback=lambda _: disconnected.set()) as client:
        subscribed = []
        for service in client.services:
            print(f"  {service.uuid}  {service.description}")
            for characteristic in service.characteristics:
                properties = ", ".join(characteristic.properties)
                print(f"    {characteristic.handle:04X}  {characteristic.uuid}  {characteristic.description}  [{properties}]")
                if {"notify", "indicate"}.intersection(characteristic.properties):
                    try:
                        await asyncio.wait_for(client.start_notify(characteristic, receive), timeout=5.0)
                    except (BleakError, OSError, asyncio.TimeoutError) as error:
                        print(f"      Subscription failed: {error or type(error).__name__}")
                    else:
                        subscribed.append(characteristic)
        if not subscribed:
            raise RotorConnectionError("No notification or indication subscriptions opened.")

        print(f"Recording for {CAPTURE_SECONDS:g} seconds. Keep pedaling.")
        started = perf_counter()
        try:
            await asyncio.wait_for(disconnected.wait(), timeout=CAPTURE_SECONDS)
        except asyncio.TimeoutError:
            ended = started + CAPTURE_SECONDS
        else:
            ended = min(perf_counter(), started + CAPTURE_SECONDS)
            print("The meter disconnected during capture.")

    rows = [(arrived - started, characteristic.service_uuid, characteristic.uuid, characteristic.handle, payload)
            for arrived, characteristic, payload in packets if started <= arrived < ended]
    return rows, subscribed, ended - started


# Matplotlib uses NumPy's native linear algebra when drawing ticks. Initialize
# those DLLs before WinRT opens the BLE radio to avoid Windows delay-load errors.
if platform == "win32" and not SCAN_ONLY:
    np.linalg.inv(np.eye(2))

logging.basicConfig(level=logging.INFO, format="%(message)s")
recording = None
try:
    if SCAN_ONLY or FAST_RATE_HZ is None:
        capture = asyncio.run(capture_standard_mode())
    else:
        recording = asyncio.run(capture_fast_mode())
        packets = [(batch.received_at - recording.started_at, batch.service_uuid, ROTOR_FAST_DATA, batch.handle, batch.payload)
                   for batch in recording.batches]
        capture = (packets, [], recording.duration)
except (RotorConnectionError, BleakError, asyncio.TimeoutError) as error:
    details = " ".join(str(part) for part in error.args) or type(error).__name__
    raise SystemExit(f"Could not record: {details}") from None


# %% Write the capture and summarize delivery
if capture is not None:
    packets, subscribed, duration = capture
    OUTPUT_DIR.mkdir(exist_ok=True, parents=True)
    capture_stem = f"rotor_ble_{datetime.now():%Y%m%d_%H%M%S_%f}"
    path = OUTPUT_DIR / f"{capture_stem}.csv"
    by_handle = defaultdict(list)
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["elapsed_s", "service_uuid", "characteristic_uuid", "handle", "payload_hex", "decoded_json"])
        for elapsed, service_uuid, uuid, handle, payload in packets:
            decoded = {}
            try:
                if uuid == ROTOR_FAST_DATA:
                    decoded = decode_fast_batch(payload)
                elif service_uuid == CYCLING_POWER_SERVICE:
                    if uuid == POWER_MEASUREMENT:
                        decoded = decode_measurement(payload)
                    elif uuid == POWER_VECTOR:
                        decoded = decode_vector(payload)
            except (StructError, ValueError) as error:
                decoded = {"decode_error": str(error)}

            writer.writerow([f"{elapsed:.6f}", service_uuid, uuid, handle, payload.hex(),
                             json.dumps(decoded) if decoded else ""])
            by_handle[handle].append((elapsed, decoded))

    print(f"\nCapture window: {duration:.3f} s. Received {len(packets)} GATT updates in total.")
    for characteristic in subscribed:
        observations = by_handle[characteristic.handle]
        rate = len(observations) / duration if duration > 0 else 0.0
        print(f"  {characteristic.description} [{characteristic.handle:04X}]: "
              f"received {len(observations)} updates, {rate:.2f} updates/s")

        # Bluetooth SIG Cycling Power Service v1.1, sections 3.2.1 and 3.5.1.
        # These typical rates can differ from the meter's actual notification rate.
        expected_rate = expected_rates.get(characteristic.uuid)
        if expected_rate is not None:
            print(f"    Expected about {duration * expected_rate:.1f} updates at {expected_rate:g} Hz (configured).")
        elif characteristic.service_uuid == CYCLING_POWER_SERVICE and characteristic.uuid == POWER_MEASUREMENT:
            print(f"    Expected about {duration:.1f} updates at the typical Bluetooth rate of 1 Hz.")
        elif characteristic.service_uuid == CYCLING_POWER_SERVICE and characteristic.uuid == POWER_VECTOR:
            print(f"    Expected {duration / 0.3:.1f} to {duration / 0.1:.1f} updates "
                  f"at typical Bluetooth intervals of 100 to 300 ms.")
        else:
            print("    Expected count unavailable for this characteristic.")
        gaps_ms = [(second[0] - first[0]) * 1000 for first, second in zip(observations, observations[1:])]
        if gaps_ms:
            print(f"    Arrival gap: median {median(gaps_ms):.1f} ms, max {max(gaps_ms):.1f} ms")

        for field in ("torque_samples_nm", "force_samples_n"):
            sample_count = sum(len(decoded.get(field, [])) for _, decoded in observations)
            if sample_count:
                print(f"    {field}: {sample_count} samples, {sample_count / duration:.2f} samples/s")

        if observations and observations[-1][1] and characteristic.uuid != ROTOR_FAST_DATA:
            print(f"    Last decoded payload: {observations[-1][1]}")

    print(f"\nCapture CSV: {path}")
    crank_samples = () if recording is None else recording.samples
    if recording is not None:
        nominal_samples = duration * recording.requested_rate_hz
        expected_batches = duration * expected_rates.get(ROTOR_FAST_DATA, recording.requested_rate_hz / FRAMES_PER_BATCH)
        print(f"Received {len(recording.batches)} Fast Mode batches of about {expected_batches:.1f} expected.")
        print(f"Received {len(crank_samples)} torque/angle pairs of about {nominal_samples:.0f} expected "
              f"({len(crank_samples) / duration:.1f} pairs/s).")
        if recording.batches:
            first = recording.batches[0].received_at - recording.started_at
            last = recording.batches[-1].received_at - recording.started_at
            print(f"Fast batches arrived from {first:.2f} to {last:.2f} s in the {duration:.2f}-second capture.")
        if recording.estimated_rate_hz is not None:
            print(f"Batch counter: {recording.missing_batches} missing batches between first and last, "
                  f"estimated frame rate {recording.estimated_rate_hz:.1f} Hz.")

        samples_path = OUTPUT_DIR / f"{capture_stem}_fast_samples.csv"
        with samples_path.open("w", encoding="utf-8", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(["time_s", "received_elapsed_s", "frame_number", "batch_tag", "angle_milliradians",
                             "torque_counts", "angle_deg", "torque_nm"])
            for sample in crank_samples:
                writer.writerow([sample.time_s, sample.received_at - recording.started_at, sample.frame_number,
                                 sample.batch_tag, sample.angle_milliradians, sample.torque_counts,
                                 sample.angle_deg, sample.torque_nm])
        print(f"Fast Mode samples CSV: {samples_path}")

# %% Plot the received signals against time and torque magnitude against crank angle
if capture is not None:
    signal_styles = (
        ("torque_samples_nm", "Torque (N·m)", "#009E73", "o"),
        ("force_samples_n", "Force (N)", "#D55E00", "s"),
        ("first_crank_angle_deg", "First crank angle (°)", "#CC79A7", "D"),
        ("power_w", "Reported power (W)", "#0072B2", "^"),
        ("accumulated_torque_nm", "Accumulated torque (N·m)", "#333333", "v"),
    )
    points = defaultdict(list)
    time_label = "Notification arrival time (s)"
    plot_duration = duration
    if crank_samples:
        signal_styles = (
            ("torque_nm", "Total torque (N·m)", "#009E73", "o"),
            ("angle_deg", "Crank angle (°)", "#CC79A7", "D"),
        )
        points["torque_nm"] = [(sample.time_s, sample.torque_nm) for sample in crank_samples]
        points["angle_deg"] = [(sample.time_s, sample.angle_deg) for sample in crank_samples]
        time_label = "Estimated sample time (s)"
        plot_duration = max(duration, crank_samples[-1].time_s)
    else:
        for observations in by_handle.values():
            for elapsed, decoded in observations:
                for field, _, _, _ in signal_styles:
                    if field in decoded:
                        value = decoded[field]
                        values = value if isinstance(value, list) else [value]
                        points[field].extend((elapsed, sample) for sample in values)

    signals = [style for style in signal_styles if points[style[0]]]
    if not signals:
        print("No decoded power, crank angle, force or torque values to plot.")
    else:
        font_family = "Arial"
        try:
            findfont(font_family, fallback_to_default=False)
        except ValueError:
            warn("Arial is unavailable. The figure uses DejaVu Sans.")
            font_family = "DejaVu Sans"

        plt.rcParams.update({
            "font.family": font_family,
            "font.size": FONT_SIZE,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.linewidth": AXIS_LINE_WIDTH,
            "lines.markeredgewidth": MARKER_EDGE_WIDTH,
            "svg.fonttype": "none",
        })

        figure, axes = plt.subplots(
            len(signals), sharex=True, squeeze=False,
            figsize=(8, 1 + 1.9 * len(signals)), layout="constrained",
        )
        for axis, (field, label, color, marker) in zip(axes[:, 0], signals):
            times, values = zip(*points[field])
            # Mark each sample and leave delivery gaps and angle wraps visible.
            axis.plot(times, values, linestyle="None", marker=marker, markersize=SAMPLE_MARKER_SIZE, color=color)
            axis.tick_params(top=False, right=False)
            axis.set_ylabel(label)

        axes[-1, 0].set_xlabel(time_label)
        axes[-1, 0].set_xlim(0, plot_duration)

        figures = [(figure, capture_stem)]
        if crank_samples:
            _, angles_deg = zip(*points["angle_deg"])
            _, torque_nm = zip(*points["torque_nm"])
            polar_figure, polar_axis = plt.subplots(
                figsize=(6, 6), subplot_kw={"projection": "polar"}, layout="constrained",
            )
            polar_axis.scatter(
                np.deg2rad(angles_deg), np.abs(torque_nm), color="#009E73",
                s=SAMPLE_MARKER_SIZE**2, alpha=0.55, linewidths=0,
            )
            polar_axis.set_theta_zero_location("N")
            polar_axis.set_theta_direction(-1)
            polar_axis.set_rmin(0)
            polar_axis.set_title("Torque magnitude (N·m)", fontsize=FONT_SIZE, pad=18)
            figures.append((polar_figure, f"{capture_stem}_torque_vs_angle"))

        FIGURE_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        for figure, stem in figures:
            for extension in ("svg", "png"):
                figure_path = FIGURE_OUTPUT_DIR / f"{stem}.{extension}"
                figure.savefig(figure_path, transparent=True, dpi=300)
                print(f"Saved {figure_path}")

        if SHOW_FIGURE:
            plt.show()
