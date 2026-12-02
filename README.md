# BLE4ROTOR

BLE4ROTOR is based on [ANT4ROTOR](https://github.com/RonanLeGuillou/ANT4ROTOR) by Martin Schmoll, Ronan Le Guillou, and Christine Azevedo. It adapts the original project's ROTOR Fast Mode commands and measurement units for Bluetooth Low Energy. BLE4ROTOR is released under the same [MIT License](LICENSE).

BLE4ROTOR records crank angle and total torque from a ROTOR cycling power meter over Bluetooth Low Energy. Fast Mode at 100 Hz has been tested with a ROTOR INspider on Windows 11. The package uses Bleak and Python 3.10 or later. The computer needs a BLE-capable adapter and access to Bluetooth. Other operating systems and ROTOR models have not been verified with this package.

## Install

Get a copy of [BLE4ROTOR on GitHub](https://github.com/MaartenAfschrift/ble4rotor). Open a terminal in the checkout and run the installation commands below from that folder. Everything needed to install the package and run the scripts is in this checkout and its declared dependencies.

```powershell
git clone https://github.com/MaartenAfschrift/ble4rotor.git
cd ble4rotor
```

### Conda

Create and activate `rotor_power`. The environment file installs NumPy, Matplotlib, SciPy, and Tk through Conda, then installs `ble4rotor` and Bleak through pip. The editable install links `ble4rotor` to this checkout. [Environment file](environment.yml)

```powershell
conda env create --file environment.yml
conda activate rotor_power
```

If `rotor_power` already exists, update it from the same folder and activate it.

```powershell
conda env update --name rotor_power --file environment.yml
conda activate rotor_power
```

### Pip

To run the example scripts in a Python environment you already use, activate it and install the plotting extra from the checkout.

```powershell
python -m pip install ".[plot]"
python -m pip check
```

To create a clean virtual environment on Windows, run the following from the checkout with Python 3.10 or later. The plotting extra adds NumPy, Matplotlib, and SciPy. Use a Python installation with Tk support for the CSV file picker.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[plot]"
```

## Run the recorder example

Turn the cranks to wake the meter. Close the ROTOR Power app if it already holds the Bluetooth connection. From the checkout, run the probe with `rotor_power` active or the plotting extra installed.

```powershell
python probe_rotor_ble.py
```

If you created `.venv` above, use `.\.venv\Scripts\python.exe` in place of `python`.

The probe discovers a single nearby ROTOR meter and records for 10 seconds at 100 Hz by default. Keep pedaling through the capture and the return to standard mode. The script reports received and expected packet and sample counts, saves CSVs in `captures`, and exports time-series and torque-versus-angle plots in `figures`.

If discovery cannot select a meter, set `SCAN_ONLY = True` at the top of the script and rerun it to list nearby advertisements. Set `DEVICE_ADDRESS` to the meter's BLE address or `SENSOR_ID` to the ID in its advertised name, then return `SCAN_ONLY` to `False`. Set `FAST_RATE_HZ = None` to capture standard Bluetooth notifications.

After a dropped connection, the meter can keep streaming in Fast Mode. Close the other app before running the probe. If BLE4ROTOR detects an existing Fast Mode stream while connecting, it requests and confirms standard mode before starting a new capture.

### Windows 11 Bluetooth connection profile

Turn Bluetooth on in **Settings → Bluetooth & devices**. The probe requests the Windows `Balanced` profile when it enables Fast Mode. The request applies to that connection and is released on disconnect. [Windows Bluetooth settings](https://support.microsoft.com/en-us/windows/hardware/bluetooth/turn-bluetooth-on-or-off-in-windows) · [Windows connection profile API](https://learn.microsoft.com/en-us/uwp/api/windows.devices.bluetooth.bluetoothledevice.requestpreferredconnectionparameters?view=winrt-28000)

The probe prints the requested profile and status. `SUCCESS` means Windows accepted the request. Windows and the meter then negotiate the link parameters. `FAST_RATE_HZ = 100` sets the meter's sampling rate. Use the missing-batch count to check whether all samples arrived. For comparison, set `WINDOWS_CONNECTION_PROFILE = "throughput_optimized"` or `None` to skip the request. [Microsoft request status reference](https://learn.microsoft.com/en-us/uwp/api/windows.devices.bluetooth.bluetoothlepreferredconnectionparametersrequeststatus?view=winrt-28000)

**Known issue.** In our Windows tests with the INspider, the `ThroughputOptimized` profile sometimes lost the Bluetooth connection during 100 Hz recording, typically after roughly a minute. `Balanced` is the current default. We are still investigating the cause of the dropouts.

## Use BLE4ROTOR in another Python application

From an application such as `hilo_fes_cycling`, activate that application's Python environment and install the package using the path to your BLE4ROTOR checkout. The API only needs Bleak and its platform dependencies.

```powershell
python -m pip install "C:/path/to/ble4rotor"
```

To share the package as a wheel, run `python -m pip wheel --no-deps . --wheel-dir dist` from the checkout. Install the resulting wheel with `python -m pip install path/to/ble4rotor-0.1.0-py3-none-any.whl`.

### Record with asyncio

Bleak receives Bluetooth notifications on an asyncio event loop. In a standalone script, use one `asyncio.run()` call for the full session. During `await asyncio.sleep(10)`, the loop keeps receiving and logging notifications. [Bleak event-loop guidance](https://bleak.readthedocs.io/en/stable/troubleshooting.html#calling-asyncio-run-more-than-once) · [Python asyncio sleep](https://docs.python.org/3.10/library/asyncio-task.html#sleeping)

```python
import asyncio

from ble4rotor import RotorPowerMeter


async def record():
    async with RotorPowerMeter() as meter:
        await meter.enable_fast_mode(rate_hz=100)
        meter.start_logging()
        await asyncio.sleep(10)
        return meter.stop_logging()


if __name__ == "__main__":
    recording = asyncio.run(record())
    print(f"Received {len(recording.samples)} samples in {recording.duration:.2f} s")
    for sample in recording.samples[:3]:
        print(sample.time_s, sample.angle_deg, sample.torque_nm)
```

### Connection and logging API

- `RotorPowerMeter()` discovers a single ROTOR meter. Pass `sensor_id=` for an ID in the advertised name or `address=` for a known BLE address. On Windows 11, `windows_connection_profile="balanced"` is the default. Pass `"throughput_optimized"` to request that profile or `None` to skip the request. The legacy `windows_fast_throughput` keyword still takes precedence when explicitly set. `True` selects `ThroughputOptimized` and `False` skips the request.
- `await meter.connect()` opens the BLE connection. `await meter.enable_fast_mode(rate_hz=100)` sets the rate and waits for torque and angle before returning. The meter's Fast Mode fallback defaults to one minute from activation. Set `fallback_minutes` on `RotorPowerMeter` to cover longer sessions.
- `meter.start_logging()` starts a fresh in-memory recording and returns its `time.perf_counter()` start time. `meter.stop_logging()` returns a `Recording` and can still be called after a disconnect to retrieve the samples.
- `await meter.disconnect()` stops active logging, requests and verifies standard mode, then closes the BLE link. Keep the meter awake until this completes. If confirmation fails, the link still closes and `disconnect()` raises `StandardModeRestoreError`.

The `async with` block calls `connect()` on entry and `disconnect()` on exit. When calling them explicitly, place `await meter.disconnect()` in a `finally` block.

The recording includes the requested rate, measured duration, raw BLE batches, and missing-batch count between received batches. `sample.time_s` is reconstructed from the meter's counter and is relative to the first recorded batch. `sample.received_at` is the computer's monotonic notification timestamp, shared by the samples in that batch. Use `sample.received_at - recording.started_at` for host-time alignment. The original signed angle and torque counts are available alongside degrees, radians, and N·m.

### Integrate with an existing application

If the application already runs an asyncio loop, call `await record()` from it. In a GUI with a synchronous event loop, run the meter on one persistent asyncio loop in the hardware worker. Call the logging methods on that loop too and pass the returned `Recording` to the UI. A worker can also use `await meter.wait_for_disconnect()` to detect a drop, end the capture early, and retrieve any samples received.

## Plot a saved recording

With `rotor_power` active or `.[plot]` installed, run `python plot_tool.py` from this folder. In the file picker, choose a `*_fast_samples.csv` from `captures`. A sample CSV from another folder also works if it contains `time_s`, crank angle (`angle_deg`, `angle_rad`, or `angle_milliradians`), and torque (`torque_nm` or `torque_counts`).

The tool displays four figures and saves each as PNG and SVG in `figures`. It unwraps crank angle, applies a fourth-order 6 Hz Butterworth filter forward and backward, then differentiates the result to get angular velocity. Calculated power is signed torque times angular velocity. Gaps longer than 0.1 s split the calculation. The centered five-second power average appears only where a full window is available within a segment. In the polar plots, radius shows magnitude, with negative values marked by crosses at their measured crank angles.

## Run the tests

From the checkout, run `python -m unittest discover -s tests -v`. The tests simulate the meter's Bluetooth responses and can run without hardware.

