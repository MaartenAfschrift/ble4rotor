# BLE4ROTOR

BLE4ROTOR is based on [ANT4ROTOR](https://github.com/RonanLeGuillou/ANT4ROTOR) by Martin Schmoll, Ronan Le Guillou, and Christine Azevedo. It adapts the original project's ROTOR Fast Mode commands and measurement units for Bluetooth Low Energy. BLE4ROTOR is released under the same [MIT License](LICENSE).

BLE4ROTOR records crank angle and total torque from a ROTOR cycling power meter over Bluetooth Low Energy. Fast Mode at 100 Hz has been tested with a ROTOR INspider on Windows 11. The package uses Bleak and Python 3.10 or later. The computer needs a BLE-capable adapter and access to Bluetooth. Other operating systems and ROTOR models have not been verified with this package.

## Install

Copy or clone the `BLE4ROTOR_laptop` folder. Activate the Python environment that will use the meter, then run this from inside that folder.

```powershell
python -m pip install .
python -m pip check
```

From another project, such as a sibling `hilo_fes_cycling` checkout, install into that project's active environment using the path to the folder.

```powershell
python -m pip install "../rotor_powermeter/BLE4ROTOR_laptop"
python -c "from ble4rotor import RotorPowerMeter; print(RotorPowerMeter.__name__)"
```

To create a clean environment on Windows with Python 3.10 or later installed, run the following from the `BLE4ROTOR_laptop` folder. The plotting extra adds NumPy, Matplotlib, and SciPy. The package API only needs Bleak.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[plot]"
.\.venv\Scripts\python.exe probe_rotor_ble.py
```

### Use the shared `rotor_power` Conda environment

From the `BLE4ROTOR_laptop` folder, create the environment from the shared file in `ANT4ROTOR_laptop`. It installs NumPy, Matplotlib, and SciPy through Conda.

```powershell
conda env create --file ../ANT4ROTOR_laptop/environment.yml
conda activate rotor_power
python -m pip install .
```

If `rotor_power` already exists, use this command in place of `conda env create` to add SciPy, then activate the environment and install the BLE package as shown above.

```powershell
conda env update --name rotor_power --file ../ANT4ROTOR_laptop/environment.yml
```

Use `python -m pip install -e .` for an editable install if you want changes to the package source to take effect immediately.

To share the package with someone who has no checkout, build a wheel with `python -m pip wheel --no-deps . --wheel-dir dist`. Install the resulting wheel with `python -m pip install path/to/ble4rotor-0.1.0-py3-none-any.whl`. Pip resolves Bleak and its platform dependencies.

## Record from Python

Turn the cranks to wake the meter. Close the ROTOR Power app if it already holds the Bluetooth connection. Pass your meter's sensor ID if it appears in its advertised name, or pass `address=` for a known BLE address. Leaving both unset selects a single detected ROTOR meter. The example uses the BerkelBike's `33140` ID.

```python
import asyncio

from ble4rotor import RotorPowerMeter


async def record():
    async with RotorPowerMeter(sensor_id=33140) as meter:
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

## Run the plotting example

From this folder with the plotting extra installed, run `python probe_rotor_ble.py`. The settings at the top include `SENSOR_ID`, `DEVICE_ADDRESS`, `FAST_RATE_HZ`, and `CAPTURE_SECONDS`. Set `SCAN_ONLY = True` to print nearby advertisements, or `FAST_RATE_HZ = None` to capture standard notifications. For Fast Mode, the example saves raw notifications and decoded samples as CSV and exports time-series and torque-versus-angle plots in PNG and SVG. On Windows 11, Fast Mode requests the high-throughput connection profile for the duration of the session.

## Plot a saved recording

With the shared `rotor_power` environment active or `.[plot]` installed, run `python plot_tool.py` from this folder. In the file picker, choose a `*_fast_samples.csv` from `captures`. A sample CSV from another folder also works if it contains `time_s`, crank angle (`angle_deg`, `angle_rad`, or `angle_milliradians`), and torque (`torque_nm` or `torque_counts`).

The tool displays four figures and saves each as PNG and SVG in `figures`. It unwraps crank angle, applies a fourth-order 6 Hz Butterworth filter forward and backward, then differentiates the result to get angular velocity. Calculated power is signed torque times angular velocity. Gaps longer than 0.1 s split the calculation. The centered five-second power average appears only where a full window is available within a segment. In the polar plots, radius shows magnitude, with negative values marked by crosses at their measured crank angles.

