"""ROTOR Fast Mode commands and Bluetooth batch format."""

from struct import unpack_from

STANDARD_DATA = "7943ff01-e209-47d5-8061-ecf31eedd632"
COMMAND = "7943ff02-e209-47d5-8061-ecf31eedd632"
FAST_DATA = "7943ff04-e209-47d5-8061-ecf31eedd632"
FRAMES_PER_BATCH = 3
CRANK_ANGLE_FIELD = 0x03
TOTAL_TORQUE_FIELD = 0x0F

# Keep the secondary stream disabled to give torque and angle every slot.
FAST_FIELDS = bytes((0xF0, 0x04, 0, 0, CRANK_ANGLE_FIELD, TOTAL_TORQUE_FIELD, 0, 0))
STOP_FAST = bytes((0xF0, 0x06, 0, 0, 0xFF, 0xFF, 0xFF, 0xFF))


def decode_fast_batch(payload):
    # ROTOR INpower User Software 2.5: batch tag, 2-bit page codes, three frames.
    if len(payload) != 20:
        raise ValueError(f"Expected a 20-byte ROTOR Fast Mode batch, got {len(payload)} bytes")

    batch_tag, pages = payload[:2]
    frames = []
    for slot, shift in enumerate((4, 2, 0)):
        page = 0xF2 + ((pages >> shift) & 0x03)
        first_id, first_value, second_id, second_value = unpack_from("<BhBh", payload, 2 + 6 * slot)
        frame = {"page": page}
        fields = {first_id: first_value, second_id: second_value}
        if page == 0xF2 and fields.keys() == {CRANK_ANGLE_FIELD, TOTAL_TORQUE_FIELD}:
            frame["angle_milliradians"] = fields[CRANK_ANGLE_FIELD]
            frame["torque_counts"] = fields[TOTAL_TORQUE_FIELD]
        frames.append(frame)
    return {"batch_tag": batch_tag, "frames": frames}
