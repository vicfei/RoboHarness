"""Feetech STS3215 register facts for the SO-100/101 bus: pure functions, no bus import.

Constants, decoders and the power-on thresholds are ported from NI-RUA (MIT,
Nerve Intelligence; `ni_rua/robot/backends/so101/driver.py` and `preflight.py`),
which validated the block read on a real SO-101 development unit. Nothing here
opens a serial port. The numbers are register decodes and borrowed priors, not
gate thresholds calibrated on any unit of ours.
"""

from __future__ import annotations

import math

#: One STS3215 position-encoder tick in rad: 12-bit magnetic encoder, 4096 ticks
#: per turn. A measured joint angle moves in multiples of this, so a change of at
#: most one tick between two reads is reading noise.
ENCODER_RESOLUTION_RAD = 2 * math.pi / 4096

#: One count of the STS3215 ``Present_Current`` register, in mA.
STS_CURRENT_MA_PER_COUNT = 6.5
#: Contiguous telemetry block: ``Present_Load`` (60, 2 B), ``Present_Voltage``
#: (62, 1 B), ``Present_Temperature`` (63, 1 B) through ``Present_Current``
#: (69, 2 B). One 11-byte block read replaces four register reads; a stale short
#: reply (e.g. a 2-byte position frame) is rejected by length instead of being
#: decoded as a valid reading.
STS_STATUS_ADDR = 60
STS_STATUS_LENGTH = 11

#: Read-only power-on thresholds, borrowed from NI-RUA's example deployment
#: (which labels them conservative starting points, not hardware-verified).
POWER_ON_LIMITS = {"min_voltage_v": 10.5, "max_voltage_v": 13.5,
                   "max_temperature_c": 60.0}


def sts_load_pct(raw):
    """Motor load in percent of maximum torque, signed, of one raw ``Present_Load`` word.

    Bits 0..9 are the magnitude in 0.1 % units and bit 10 the direction:
    ``sts_load_pct(0x04C8)`` is ``-20.0``.
    """
    raw = int(raw)
    magnitude = raw & 0x03FF
    return (-magnitude if (raw >> 10) & 1 else magnitude) / 10.0


def sts_current_ma(raw):
    """Motor current in mA, signed, of one raw ``Present_Current`` word.

    Sign-magnitude like the load: bits 0..14 are counts of
    ``STS_CURRENT_MA_PER_COUNT`` and bit 15 the direction, so
    ``sts_current_ma(0x8010)`` is ``-104.0``.
    """
    raw = int(raw)
    return round((-1 if raw & 0x8000 else 1) * (raw & 0x7FFF) * STS_CURRENT_MA_PER_COUNT, 1)


def decode_sts_status_block(data):
    """Decode one motor's 11-byte status block, or ``None`` when it is unusable.

    Returns ``{"temperature_c", "load", "voltage_v", "current_ma"}`` (degC, signed
    percent of maximum torque, V, signed mA). Missing data or a reply of any other
    length yields ``None``: a delayed short frame must never pass as a reading.
    """
    if not isinstance(data, (list, tuple, bytes, bytearray)) or len(data) != STS_STATUS_LENGTH:
        return None
    b = [int(x) & 0xFF for x in data]
    return {
        "temperature_c": float(b[3]),
        "load": sts_load_pct(b[0] | (b[1] << 8)),
        "voltage_v": float(b[2]) / 10.0,
        "current_ma": sts_current_ma(b[9] | (b[10] << 8)),
    }


def decode_status_blocks(blocks, names):
    """Decode the per-joint reply of one status-block read for exactly ``names``.

    ``blocks`` maps joint name to 11 raw bytes. Raises ``ValueError`` naming the
    first joint whose block is missing or malformed, so a partly delivered reply
    is refused instead of leaving a joint without telemetry.
    """
    decoded = {}
    for name in names:
        block = blocks.get(name) if isinstance(blocks, dict) else None
        value = decode_sts_status_block(block)
        if value is None:
            raise ValueError("status block for %s is missing or malformed: %r" % (name, block))
        decoded[name] = value
    return decoded


def power_on_report(status, **limits):
    """Evaluate the read-only power-on checks over decoded STS3215 telemetry.

    ``status`` is ``{joint: telemetry}`` from `decode_status_blocks`; ``limits``
    overrides `POWER_ON_LIMITS`. Returns ``{"ok", "error", "detail", "checks"}``
    and never raises, so the caller owns the fuse. The order of failure follows
    NI-RUA's preflight: supply voltage, then temperature.
    """
    bounds = {**POWER_ON_LIMITS, **limits}
    voltage = {name: telemetry.get("voltage_v") for name, telemetry in status.items()}
    temperature = {name: telemetry.get("temperature_c") for name, telemetry in status.items()}
    low = {name: value for name, value in voltage.items() if value is not None and value < bounds["min_voltage_v"]}
    high = {name: value for name, value in voltage.items() if value is not None and value > bounds["max_voltage_v"]}
    hot = {name: value for name, value in temperature.items()
           if value is not None and value > bounds["max_temperature_c"]}
    checks = [
        {"name": "supply_voltage", "ok": bool(status) and not low and not high, "voltage_v": voltage,
         "range_v": [bounds["min_voltage_v"], bounds["max_voltage_v"]]},
        {"name": "temperature", "ok": not hot, "temperature_c": temperature,
         "max_c": bounds["max_temperature_c"]},
    ]
    error, detail = None, ""
    if not status:
        error, detail = "no_telemetry", "no joint answered the status block read"
    elif low or high:
        error = "supply_voltage_out_of_range"
        detail = "servo voltage %s V outside [%s, %s] V" % (low or high, bounds["min_voltage_v"],
                                                           bounds["max_voltage_v"])
    elif hot:
        error = "servo_overtemperature"
        detail = "servo temperature %s degC above %s degC" % (hot, bounds["max_temperature_c"])
    return {"ok": error is None, "error": error, "detail": detail, "checks": checks}
