"""Minimal FIT course encoder.

Record timestamps carry a pacing plan, so the watch's virtual partner follows
the plan instead of a constant speed. Pure Python (struct only) so it runs
under pyodide.
"""

import struct
import time

FIT_EPOCH_UNIX = 631065600  # 1989-12-31T00:00:00Z
SEMICIRCLES_PER_DEG = 2**31 / 180
SPORT_RUNNING = 1
MANUFACTURER_DEVELOPMENT = 255

# FIT base types
ENUM, UINT8, UINT16, SINT32, UINT32, STRING = 0x00, 0x02, 0x84, 0x85, 0x86, 0x07

_CRC_TABLE = (
    0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
    0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400,
)  # fmt: skip


def _crc(data, crc=0):
    for byte in data:
        for nibble in (byte & 0xF, byte >> 4):
            tmp = _CRC_TABLE[crc & 0xF]
            crc = (crc >> 4) & 0x0FFF
            crc ^= tmp ^ _CRC_TABLE[nibble]
    return crc


def _message(local, global_num, fields):
    """Definition record for ``fields`` [(field_num, base_type, struct_fmt)],
    plus a packer that emits data records of that local type."""
    fmt = "<" + "".join(f for _, _, f in fields)
    definition = struct.pack("<BBBHB", 0x40 | local, 0, 0, global_num, len(fields))
    for num, base, f in fields:
        definition += struct.pack("<BBB", num, struct.calcsize("<" + f), base)
    return definition, lambda *values: bytes([local]) + struct.pack(fmt, *values)


def _semicircles(deg):
    return int(round(deg * SEMICIRCLES_PER_DEG))


def course_fit(name, lat, lon, altitude_m, distance_m, elapsed_s, sport=SPORT_RUNNING):
    """Encode a FIT course where ``elapsed_s[i]`` is the planned time at point i.

    Record timestamps have 1 s resolution, so points that would repeat the
    previous point's second are dropped (the finish is always kept).
    """
    seconds = [int(round(float(s))) for s in elapsed_s]
    keep = [0]
    for i in range(1, len(seconds)):
        if seconds[i] > seconds[keep[-1]]:
            keep.append(i)
    if keep[-1] != len(seconds) - 1:
        keep[-1] = len(seconds) - 1

    start = int(time.time()) - FIT_EPOCH_UNIX
    end = start + seconds[keep[-1]]
    alts = [float(altitude_m[i]) for i in keep]
    climbs = [b - a for a, b in zip(alts[:-1], alts[1:])]
    total_s = seconds[keep[-1]] - seconds[0]
    name_bytes = name.encode("utf-8")[:254].decode("utf-8", "ignore").encode("utf-8") + b"\0"

    body = bytearray()

    definition, file_id = _message(0, 0, [
        (0, ENUM, "B"),  # type
        (1, UINT16, "H"),  # manufacturer
        (2, UINT16, "H"),  # product
        (4, UINT32, "I"),  # time_created
    ])  # fmt: skip
    body += definition + file_id(6, MANUFACTURER_DEVELOPMENT, 0, start)  # type 6: course

    definition, course = _message(1, 31, [
        (5, STRING, f"{len(name_bytes)}s"),  # name
        (4, ENUM, "B"),  # sport
    ])  # fmt: skip
    body += definition + course(name_bytes, sport)

    definition, lap = _message(2, 19, [
        (253, UINT32, "I"),  # timestamp
        (2, UINT32, "I"),  # start_time
        (3, SINT32, "i"),  # start_position_lat
        (4, SINT32, "i"),  # start_position_long
        (5, SINT32, "i"),  # end_position_lat
        (6, SINT32, "i"),  # end_position_long
        (7, UINT32, "I"),  # total_elapsed_time, ms
        (8, UINT32, "I"),  # total_timer_time, ms
        (9, UINT32, "I"),  # total_distance, cm
        (21, UINT16, "H"),  # total_ascent, m
        (22, UINT16, "H"),  # total_descent, m
    ])  # fmt: skip
    first, last = keep[0], keep[-1]
    body += definition + lap(
        end, start + seconds[first],
        _semicircles(lat[first]), _semicircles(lon[first]),
        _semicircles(lat[last]), _semicircles(lon[last]),
        total_s * 1000, total_s * 1000,
        int(round(distance_m[last] * 100)),
        int(round(sum(c for c in climbs if c > 0))),
        int(round(-sum(c for c in climbs if c < 0))),
    )  # fmt: skip

    definition, event = _message(3, 21, [
        (253, UINT32, "I"),  # timestamp
        (0, ENUM, "B"),  # event: timer
        (1, ENUM, "B"),  # event_type: start (0) or stop_disable_all (9)
        (4, UINT8, "B"),  # event_group
    ])  # fmt: skip
    body += definition + event(start + seconds[first], 0, 0, 0)

    definition, record = _message(4, 20, [
        (253, UINT32, "I"),  # timestamp
        (0, SINT32, "i"),  # position_lat
        (1, SINT32, "i"),  # position_long
        (5, UINT32, "I"),  # distance, cm
        (2, UINT16, "H"),  # altitude, (m + 500) * 5
    ])  # fmt: skip
    body += definition
    for i, alt in zip(keep, alts):
        body += record(
            start + seconds[i],
            _semicircles(lat[i]), _semicircles(lon[i]),
            int(round(distance_m[i] * 100)),
            min(65534, max(0, int(round((alt + 500.0) * 5)))),
        )  # fmt: skip
    body += event(end, 0, 9, 0)

    header = struct.pack("<BBHI4s", 14, 0x10, 2100, len(body), b".FIT")
    header += struct.pack("<H", _crc(header))
    out = header + bytes(body)
    return out + struct.pack("<H", _crc(out))
