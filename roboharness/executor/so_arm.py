"""SO-ARM100/101 read-only adapter.

LeRobot's SO follower bus exposes six calibrated positions:
shoulder_pan / shoulder_lift / elbow_flex / wrist_flex / wrist_roll (degrees)
and gripper (0-100). This adapter normalizes those observations into the common
`ArmState`, and reads the STS3215 status block (load, voltage, temperature,
current per joint) when the bus can serve it. It intentionally refuses motion:
there is still no shared FK clearance model and no calibrated jaw-contact
threshold in this harness, and the telemetry path has not been read on our own
unit.
"""

from __future__ import annotations

import math
from typing import Protocol

from .base import Executor, UnsafeStateError
from .createblock import ArmState
from .sts3215 import decode_status_blocks, power_on_report
from ..types import Primitive

SO_ARM_JOINTS = ("shoulder_pan", "shoulder_lift", "elbow_flex",
                 "wrist_flex", "wrist_roll")
GRIPPER_JOINT = "gripper"


class SOArmBus(Protocol):
    """Minimal LeRobot FeetechMotorsBus-compatible read interface."""

    def sync_read(self, register: str) -> dict: ...


class SOArmStatusBus(Protocol):
    """Optional raw read: ``{joint_name: 11 bytes}`` of the STS3215 status block.

    LeRobot does not decode ``Present_Current``, so the bus has to serve the
    contiguous block itself (registers 60..70, see `sts3215`).
    """

    def read_status_block(self) -> dict: ...


class SOArmExecutor(Executor):
    """State-read adapter for SO-100/101; motion is deliberately unavailable."""

    def __init__(self, bus: SOArmBus, model: str = "so101", telemetry: bool = True):
        if model not in ("so100", "so101"):
            raise ValueError("model must be so100 or so101")
        self.bus = bus
        self.model = model
        self.telemetry = telemetry

    @property
    def telemetry_supported(self) -> bool:
        """True when telemetry is enabled and the bus serves the raw status block."""
        return self.telemetry and callable(getattr(self.bus, "read_status_block", None))

    def read_telemetry(self) -> dict:
        """Decoded STS3215 telemetry per joint, or ``{}`` when the bus cannot serve the block.

        A bus that does serve the block but fails or answers incompletely fuses:
        a safety channel must not go quietly absent.
        """
        if not self.telemetry_supported:
            return {}
        try:
            blocks = self.bus.read_status_block()
        except Exception as exc:
            raise UnsafeStateError("SO arm telemetry read failed: %s" % exc) from exc
        try:
            return decode_status_blocks(blocks, (*SO_ARM_JOINTS, GRIPPER_JOINT))
        except ValueError as exc:
            raise UnsafeStateError("SO arm telemetry incomplete: %s" % exc) from exc

    def power_on_check(self, **limits) -> dict:
        """Read-only power-on self-check; raises `UnsafeStateError` when it cannot pass.

        Reads telemetry only: nothing is written and nothing moves. A bus that
        cannot serve the status block cannot be cleared, so it fuses instead of
        passing silently; there is no simulated fallback. Not ported from the
        NI-RUA preflight, because they need LeRobot bus internals: servo
        presence and model ping, EEPROM calibration match, calibration-range and
        URDF-range joint checks, latched Status error bits.
        """
        if not self.telemetry_supported:
            raise UnsafeStateError("SO arm power-on check unavailable: bus cannot read "
                                   "the STS3215 status block")
        report = power_on_report(self.read_telemetry(), **limits)
        if not report["ok"]:
            raise UnsafeStateError("SO arm power-on check failed: %s: %s"
                                   % (report["error"], report["detail"]))
        return report

    def read_state(self) -> ArmState:
        try:
            positions = self.bus.sync_read("Present_Position")
        except Exception as exc:
            raise UnsafeStateError("SO arm state read failed: %s" % exc) from exc
        missing = [name for name in (*SO_ARM_JOINTS, GRIPPER_JOINT)
                   if name not in positions]
        if missing:
            raise UnsafeStateError("SO arm state incomplete, missing %s" % missing)
        try:
            arm_deg = [float(positions[name]) for name in SO_ARM_JOINTS]
            gripper_percent = float(positions[GRIPPER_JOINT])
        except (TypeError, ValueError) as exc:
            raise UnsafeStateError("SO arm state values are not numeric") from exc
        if not 0.0 <= gripper_percent <= 100.0:
            raise UnsafeStateError("SO gripper outside 0-100 calibration: %.3f"
                                   % gripper_percent)
        joints = [math.radians(value) for value in arm_deg]
        # Keep the six-slot shape without claiming CreateBlock gripper semantics.
        joints.append(gripper_percent / 100.0 * (math.pi / 2.0))
        # Amperes keyed by joint name: the unit of the CreateBlock currents.
        currents = {name: round(values["current_ma"] / 1000.0, 4)
                    for name, values in self.read_telemetry().items()}
        return ArmState(joints=joints, currents=currents, tool_z_mm=None,
                        tool_pose=None, gripper_percent=gripper_percent)

    def execute(self, primitive: Primitive) -> dict:
        raise UnsafeStateError(
            "SO-%s motion is locked: requires telemetry confirmed on our unit, FK "
            "clearance, and a calibrated jaw-contact gate before any command"
            % self.model[-3:])
