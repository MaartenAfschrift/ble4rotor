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

To install into a Python environment you already use, activate it and run this from the checkout.

```powershell
python -m pip install .
python -m pip check
```

From another project, such as `hilo_fes_cycling`, install into that project's active environment using the path to your BLE4ROTOR checkout.

```powershell
python -m pip install "C:/path/to/ble4rotor"
python -c "from ble4rotor import RotorPowerMeter; print(RotorPowerMeter.__name__)"
```

To create a clean environment on Windows with Python 3.10 or later installed, run the following from the checkout. The plotting extra adds NumPy, Matplotlib, and SciPy. Use a Python installation with Tk support for the CSV file picker. The package API only needs Bleak.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[plot]"
.\.venv\Scripts\python.exe probe_rotor_ble.py
.\.venv\Scripts\python.exe plot_tool.py
```

To share the package with someone who has no checkout, build a wheel with `python -m pip wheel --no-deps . --wheel-dir dist`. Install the resulting wheel with `python -m pip install path/to/ble4rotor-0.1.0-py3-none-any.whl`. Pip resolves Bleak and its platform dependencies.

## Record from Python

Turn the cranks to wake the meter. Close the ROTOR Power app if it already holds the Bluetooth connection. With one ROTOR meter in range, the example can discover it automatically. If several meters are in range, pass `sensor_id=` if the ID appears in the advertised name or `address=` for a known BLE address.

```python
import asyncio

from ble4rotor import RotorPowerMeter


async def record():
    async with RotorPowerMeter() as meter:
        await meter.enable_fast_mode(rate_hz=100)
        meter.start_logging()
        await asyncio.sleep(10)
        recording = meter.stop_logging()

    print(f"Received {len(recording.samples)} samples in {recording.duration:.2f} s")
    for sample in recording.samples[:3]:
        print(sample.time_s, sample.angle_deg, sample.torque_nm)


asyncio.run(record())
```

The async context manager calls `await meter.connect()` on entry and `await meter.disconnect()` on exit. To manage the lifecycle explicitly, call those methods yourself and place `await meter.disconnect()` in a `finally` block. `enable_fast_mode()` waits for torque and angle before returning. Disconnecting stops any active recording, sends the standard-mode command, waits for the meter to confirm it, and closes BLE. Keep the meter awake until this completes. If confirmation fails, the connection still closes and `StandardModeRestoreError` is raised. The meter's Fast Mode fallback defaults to one minute from activation. Set `fallback_minutes` long enough to cover the run when recording for longer than a minute.

`start_logging()` begins a fresh recording in memory and returns its `time.perf_counter()` start time. `stop_logging()` returns a `Recording` and can still be called after a disconnect to retrieve the samples. The recording includes the requested rate, measured duration, raw BLE batches, and missing-batch count between received batches. `sample.time_s` is reconstructed from the meter's counter and is relative to the first recorded batch. `sample.received_at` is the computer's monotonic notification timestamp, shared by the samples in that batch. Use `received_at - recording.started_at` for host-time alignment. The original signed angle and torque counts are available alongside degrees, radians, and N·m.

For `hilo_fes_cycling` or another GUI, run the lifecycle on one persistent asyncio loop in the hardware worker. Call the logging methods on that loop too, and pass the returned recording to the UI afterwards. If the application already runs an asyncio loop, await the coroutine directly. `await meter.wait_for_disconnect()` is available when a worker needs to end its recording early after a link loss. [Bleak event-loop guidance](https://bleak.readthedocs.io/en/stable/troubleshooting.html)

## Record and plot with the example

With `rotor_power` active or `.[plot]` installed, wake the meter and run `python probe_rotor_ble.py` from the checkout. The default capture runs for 10 seconds at 100 Hz and reports the received and expected counts. If automatic discovery finds several meters, run with `SCAN_ONLY = True` to see nearby advertisements, then set `DEVICE_ADDRESS` or `SENSOR_ID` and return `SCAN_ONLY` to `False`. Set `FAST_RATE_HZ = None` to capture standard Bluetooth notifications. For Fast Mode, the example saves raw notifications and decoded samples in `captures` and exports time-series and torque-versus-angle plots in `figures`. On Windows 11, Fast Mode requests the high-throughput connection profile for the duration of the session.

## Plot a saved recording

With `rotor_power` active or `.[plot]` installed, run `python plot_tool.py` from this folder. In the file picker, choose a `*_fast_samples.csv` from `captures`. A sample CSV from another folder also works if it contains `time_s`, crank angle (`angle_deg`, `angle_rad`, or `angle_milliradians`), and torque (`torque_nm` or `torque_counts`).

The tool displays four figures and saves each as PNG and SVG in `figures`. It unwraps crank angle, applies a fourth-order 6 Hz Butterworth filter forward and backward, then differentiates the result to get angular velocity. Calculated power is signed torque times angular velocity. Gaps longer than 0.1 s split the calculation. The centered five-second power average appears only where a full window is available within a segment. In the polar plots, radius shows magnitude, with negative values marked by crosses at their measured crank angles.

## Run the tests

From the checkout, run `python -m unittest discover -s tests -v`. The tests simulate the meter's Bluetooth responses and can run without hardware.

