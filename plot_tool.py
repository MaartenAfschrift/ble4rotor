"""Open a ROTOR sample CSV and plot crank motion, torque, and calculated power."""

import csv
from pathlib import Path
from tkinter import Tk, filedialog
from warnings import warn

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.font_manager import findfont
from scipy.integrate import cumulative_trapezoid
from scipy.signal import butter, sosfiltfilt


# %% Settings
RECORDINGS_DIR = Path(__file__).resolve().parent / "captures"
FILTER_ORDER = 4
CUTOFF_HZ = 6.0
AVERAGE_SECONDS = 5.0
MAX_GAP_SECONDS = 0.1  # Process longer gaps in separate segments.

# FIGURE OUTPUT DIRECTORY - EDIT HERE
FIGURE_OUTPUT_DIR = Path(__file__).resolve().parent / "figures"
FONT_SIZE = 12
DATA_LINE_WIDTH = 2.0
AXIS_LINE_WIDTH = 1.5
SAMPLE_MARKER_SIZE = 3.0


# %% Choose and read the sample CSV
dialog = Tk()
dialog.withdraw()
try:
    selected_file = filedialog.askopenfilename(
        parent=dialog, title="Open a ROTOR sample CSV", initialdir=RECORDINGS_DIR,
        filetypes=[("CSV recordings", "*.csv")],
    )
finally:
    dialog.destroy()

if not selected_file:
    raise SystemExit(0)

csv_path = Path(selected_file)
# The recorder writes both original counts and engineering units. Also accept
# ANT+ sample CSVs that use radians for crank angle.
angle_scales = {"angle_rad": 1.0, "angle_deg": np.pi / 180, "angle_milliradians": 0.001}
torque_scales = {"torque_nm": 1.0, "torque_counts": 0.01}
try:
    with csv_path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        columns = reader.fieldnames or []
        angle_column = next((name for name in angle_scales if name in columns), None)
        torque_column = next((name for name in torque_scales if name in columns), None)
        if "time_s" not in columns or angle_column is None or torque_column is None:
            raise SystemExit("Choose a sample CSV with time, crank angle, and torque, such as *_fast_samples.csv.")
        samples = np.array([(float(row["time_s"]), float(row[angle_column]), float(row[torque_column]))
                            for row in reader])
except (OSError, ValueError, TypeError) as error:
    raise SystemExit(f"Could not read {csv_path.name}: {error}") from error

if len(samples) < 2 or not np.isfinite(samples).all():
    raise SystemExit("The recording needs at least two finite time, angle, and torque samples.")

time_s = samples[:, 0] - samples[0, 0]
time_steps = np.diff(time_s)
if np.any(time_steps <= 0):
    raise SystemExit("The sample times must increase strictly.")
angle_rad = samples[:, 1] * angle_scales[angle_column]
torque_nm = samples[:, 2] * torque_scales[torque_column]


# %% Filter the unwrapped angle, differentiate, and calculate power
sample_period = np.median(time_steps)
sample_rate = 1 / sample_period
if sample_rate <= 2 * CUTOFF_HZ:
    raise SystemExit(f"A {CUTOFF_HZ:g} Hz filter requires a sample rate above {2 * CUTOFF_HZ:g} Hz.")

pad_length = 3 * (FILTER_ORDER + 1)  # SciPy's default padding for a Butterworth low-pass.
breaks = np.flatnonzero(time_steps > MAX_GAP_SECONDS) + 1
segments = np.split(np.arange(len(time_s)), breaks)
power_w = np.full(len(time_s), np.nan)
average_w = np.full(len(time_s), np.nan)

for segment in segments:
    segment_time = time_s[segment]
    span = segment_time[-1] - segment_time[0]
    # Use a uniform time grid for the digital filter, then map velocity back
    # to the original sample times. Only short gaps are interpolated.
    intervals = round(span / sample_period)
    if intervals < pad_length:
        continue
    uniform_time = np.linspace(segment_time[0], segment_time[-1], intervals + 1)
    grid_rate = intervals / span
    if grid_rate <= 2 * CUTOFF_HZ:
        continue
    sections = butter(FILTER_ORDER, CUTOFF_HZ, fs=grid_rate, output="sos")
    unwrapped_angle = np.unwrap(angle_rad[segment])
    uniform_angle = np.interp(uniform_time, segment_time, unwrapped_angle)
    filtered_angle = sosfiltfilt(sections, uniform_angle, padlen=pad_length)
    angular_velocity = np.gradient(filtered_angle, uniform_time, edge_order=2)
    power_w[segment] = torque_nm[segment] * np.interp(segment_time, uniform_time, angular_velocity)

    # Integrate over a centered five-second window wholly within this segment.
    left = segment_time - AVERAGE_SECONDS / 2
    right = segment_time + AVERAGE_SECONDS / 2
    full_window = (left >= segment_time[0]) & (right <= segment_time[-1])
    energy_j = cumulative_trapezoid(power_w[segment], segment_time, initial=0)
    window_energy = (np.interp(right[full_window], segment_time, energy_j)
                     - np.interp(left[full_window], segment_time, energy_j))
    average_w[segment[full_window]] = window_energy / AVERAGE_SECONDS

if not np.isfinite(power_w).any():
    print("No segment was long enough for zero-phase filtering. Power plots have no data.")
elif not np.isfinite(average_w).any():
    print(f"No continuous segment contains a full {AVERAGE_SECONDS:g}-second averaging window.")


# %% Plot the four views
font_family = "Arial"
try:
    findfont(font_family, fallback_to_default=False)
except ValueError:
    warn("Arial is unavailable. The figures use DejaVu Sans.")
    font_family = "DejaVu Sans"

plt.rcParams.update({
    "font.family": font_family, "font.size": FONT_SIZE, "axes.titlesize": FONT_SIZE,
    "axes.spines.top": False, "axes.spines.right": False, "axes.linewidth": AXIS_LINE_WIDTH,
    "lines.linewidth": DATA_LINE_WIDTH, "svg.fonttype": "none",
})

raw_figure, (torque_axis, angle_axis) = plt.subplots(2, sharex=True, figsize=(8, 5), layout="constrained")
for segment in segments:
    torque_axis.plot(time_s[segment], torque_nm[segment], color="#009E73", marker="o", markersize=SAMPLE_MARKER_SIZE)
angle_axis.plot(time_s, np.rad2deg(angle_rad) % 360, ".", color="#CC79A7", markersize=SAMPLE_MARKER_SIZE)
torque_axis.set_ylabel("Torque (N·m)")
angle_axis.set_ylabel("Crank angle (°)")
angle_axis.set_xlabel("Time (s)")

power_figure, power_axis = plt.subplots(figsize=(8, 3.8), layout="constrained")
for index, segment in enumerate(segments):
    power_axis.plot(time_s[segment], power_w[segment], color="#0072B2", label="Calculated power" if index == 0 else None)
    power_axis.plot(time_s[segment], average_w[segment], "--", color="#D55E00",
                    label=f"{AVERAGE_SECONDS:g} s centered average" if index == 0 else None)
power_axis.set(xlabel="Time (s)", ylabel="Power (W)", xlim=(time_s[0], time_s[-1]))
power_axis.legend(frameon=False)

polar_figures = []
for values, label, color in ((torque_nm, "Torque magnitude (N·m)", "#009E73"), (power_w, "Power magnitude (W)", "#0072B2")):
    figure, axis = plt.subplots(figsize=(6, 6), subplot_kw={"projection": "polar"}, layout="constrained")
    nonnegative = values >= 0
    negative = values < 0
    axis.scatter(angle_rad[nonnegative], values[nonnegative], color=color, s=SAMPLE_MARKER_SIZE**2,
                 alpha=0.65, linewidths=0, label="Nonnegative")
    if negative.any():
        axis.scatter(angle_rad[negative], -values[negative], color="#D55E00", marker="x",
                     s=2 * SAMPLE_MARKER_SIZE**2, label="Negative")
        axis.legend(frameon=False, loc="upper right", bbox_to_anchor=(1, 0))
    axis.set_theta_zero_location("N")
    axis.set_theta_direction(-1)
    axis.set_rmin(0)
    axis.set_title(label, pad=18)
    polar_figures.append(figure)


# %% Export and display
FIGURE_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
figures = ((raw_figure, "raw_signals"), (polar_figures[0], "torque_vs_angle"),
           (power_figure, "calculated_power"), (polar_figures[1], "power_vs_angle"))
for figure, name in figures:
    for extension in ("svg", "png"):
        path = FIGURE_OUTPUT_DIR / f"{csv_path.stem}_view_{name}.{extension}"
        figure.savefig(path, transparent=True, dpi=300)
        print(f"Saved {path}")

plt.show()
