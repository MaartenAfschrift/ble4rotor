"""In-memory recordings and reconstruction of the meter's sample clock."""

from dataclasses import dataclass
from math import degrees
from statistics import linear_regression

from ._protocol import FRAMES_PER_BATCH, decode_fast_batch


@dataclass(frozen=True, slots=True)
class CrankSample:
    time_s: float
    received_at: float
    frame_number: int
    batch_tag: int
    angle_milliradians: int
    torque_counts: int

    @property
    def angle_rad(self) -> float:
        return self.angle_milliradians / 1000

    @property
    def angle_deg(self) -> float:
        return degrees(self.angle_rad)

    @property
    def torque_nm(self) -> float:
        return self.torque_counts / 100


@dataclass(frozen=True, slots=True)
class FastBatch:
    received_at: float
    payload: bytes
    service_uuid: str
    handle: int


@dataclass(frozen=True, slots=True)
class Recording:
    started_at: float
    ended_at: float
    requested_rate_hz: int
    batches: tuple[FastBatch, ...]
    samples: tuple[CrankSample, ...]
    missing_batches: int
    estimated_rate_hz: float | None

    @property
    def duration(self) -> float:
        return self.ended_at - self.started_at


def build_recording(started_at, ended_at, requested_rate, batches):
    batch_numbers = []
    arrivals = []
    samples = []
    previous_tag = None
    for batch in batches:
        if len(batch.payload) != 20:
            continue
        data = decode_fast_batch(batch.payload)
        tag = data["batch_tag"]
        if previous_tag is None:
            batch_number = 0
        else:
            step = (tag - previous_tag) % 256
            # Estimate full wraps only for gaps large enough to hide a whole tag cycle.
            estimated_step = (batch.received_at - arrivals[-1]) * requested_rate / FRAMES_PER_BATCH
            step += 256 * max(0, round((estimated_step - step) / 256))
            if not step:
                continue
            batch_number = batch_numbers[-1] + step
        previous_tag = tag
        batch_numbers.append(batch_number)
        arrivals.append(batch.received_at)
        for slot, frame in enumerate(data["frames"]):
            if "torque_counts" in frame:
                frame_number = FRAMES_PER_BATCH * batch_number + slot
                samples.append((batch.received_at, frame_number, tag, frame["angle_milliradians"], frame["torque_counts"]))

    frame_period = 1 / requested_rate
    estimated_rate = None
    if len(arrivals) > 1 and arrivals[-1] > arrivals[0]:
        frame_period = linear_regression(batch_numbers, arrivals).slope / FRAMES_PER_BATCH
        estimated_rate = 1 / frame_period
    missing_batches = batch_numbers[-1] + 1 - len(batch_numbers) if batch_numbers else 0
    timed_samples = tuple(CrankSample(sample[1] * frame_period, *sample) for sample in samples)
    return Recording(started_at, ended_at, requested_rate, tuple(batches), timed_samples, missing_batches, estimated_rate)
