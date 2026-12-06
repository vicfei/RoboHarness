"""SO-100/101 read-only backend tests: state normalization and locked motion."""

import math
import unittest

from roboharness.executor.backends import BACKENDS, CREATEBLOCK_BACKEND, SO_ARM_BACKEND
from roboharness.executor.createblock import UnsafeStateError
from roboharness.executor.so_arm import SO_ARM_JOINTS, SOArmExecutor
from roboharness.types import MoveTo
from test_sts3215 import block


class FakeSOBus:
    def __init__(self, positions=None, error=None):
        self.positions = positions if positions is not None else {
            "shoulder_pan": 0.0,
            "shoulder_lift": -15.0,
            "elbow_flex": -10.0,
            "wrist_flex": 0.0,
            "wrist_roll": 0.0,
            "gripper": 30.0,
        }
        self.error = error
        self.reads = 0

    def sync_read(self, register):
        self.reads += 1
        if self.error is not None:
            raise self.error
        assert register == "Present_Position"
        return dict(self.positions)


class FakeSOStatusBus(FakeSOBus):
    """A bus that also serves the raw STS3215 status block."""

    def __init__(self, blocks=None, block_error=None, **kwargs):
        super().__init__(**kwargs)
        self.blocks = blocks if blocks is not None else {
            name: block() for name in (*SO_ARM_JOINTS, "gripper")}
        self.block_error = block_error
        self.status_reads = 0

    def read_status_block(self):
        self.status_reads += 1
        if self.block_error is not None:
            raise self.block_error
        return dict(self.blocks)


class TestSOArmBackend(unittest.TestCase):
    def test_state_normalizes_degrees_and_gripper_percent(self):
        bus = FakeSOBus()
        state = SOArmExecutor(bus, "so101").read_state()
        self.assertEqual(len(state.joints), 6)
        self.assertAlmostEqual(state.joints[1], math.radians(-15.0))
        self.assertAlmostEqual(state.gripper_percent, 30.0)
        self.assertAlmostEqual(state.joints[5], 30.0 / 100.0 * (math.pi / 2.0))
        self.assertIsNone(state.tool_pose)
        self.assertFalse(state.held)

    def test_incomplete_state_fuses(self):
        positions = FakeSOBus().positions
        del positions["elbow_flex"]
        ex = SOArmExecutor(FakeSOBus(positions))
        with self.assertRaisesRegex(UnsafeStateError, "elbow_flex"):
            ex.read_state()

    def test_out_of_range_gripper_fuses(self):
        positions = FakeSOBus().positions
        positions["gripper"] = 120.0
        ex = SOArmExecutor(FakeSOBus(positions))
        with self.assertRaisesRegex(UnsafeStateError, "0-100"):
            ex.read_state()

    def test_bus_failure_becomes_unsafe_state(self):
        ex = SOArmExecutor(FakeSOBus(error=TimeoutError("bridge gone")))
        with self.assertRaisesRegex(UnsafeStateError, "state read failed"):
            ex.read_state()

    def test_telemetry_populates_currents_in_amperes_per_joint(self):
        bus = FakeSOStatusBus()
        bus.blocks["elbow_flex"] = block(current=0x8010)  # -104 mA
        state = SOArmExecutor(bus).read_state()
        self.assertEqual(bus.status_reads, 1)
        self.assertEqual(set(state.currents), {*SO_ARM_JOINTS, "gripper"})
        self.assertAlmostEqual(state.currents["shoulder_pan"], 0.104)
        self.assertAlmostEqual(state.currents["elbow_flex"], -0.104)
        self.assertAlmostEqual(state.joints[1], math.radians(-15.0))

    def test_bus_without_status_block_leaves_currents_empty(self):
        ex = SOArmExecutor(FakeSOBus())
        self.assertFalse(ex.telemetry_supported)
        self.assertEqual(ex.read_telemetry(), {})
        self.assertEqual(ex.read_state().currents, {})

    def test_telemetry_can_be_switched_off(self):
        bus = FakeSOStatusBus()
        self.assertEqual(SOArmExecutor(bus, telemetry=False).read_state().currents, {})
        self.assertEqual(bus.status_reads, 0)

    def test_telemetry_bus_failure_fuses(self):
        ex = SOArmExecutor(FakeSOStatusBus(block_error=OSError("serial gone")))
        with self.assertRaisesRegex(UnsafeStateError, "telemetry read failed"):
            ex.read_state()

    def test_incomplete_telemetry_fuses(self):
        bus = FakeSOStatusBus()
        del bus.blocks["wrist_roll"]
        with self.assertRaisesRegex(UnsafeStateError, "telemetry incomplete.*wrist_roll"):
            SOArmExecutor(bus).read_state()
        stale = {name: b"\x00\x00" for name in bus.blocks}
        with self.assertRaisesRegex(UnsafeStateError, "telemetry incomplete"):
            SOArmExecutor(FakeSOStatusBus(stale)).read_state()

    def test_power_on_check_reads_only_and_fuses(self):
        self.assertTrue(SOArmExecutor(FakeSOStatusBus()).power_on_check()["ok"])
        bus = FakeSOStatusBus()
        bus.blocks["gripper"] = block(voltage=96)
        with self.assertRaisesRegex(UnsafeStateError,
                                    "power-on check failed: supply_voltage_out_of_range.*gripper"):
            SOArmExecutor(bus).power_on_check()
        with self.assertRaisesRegex(UnsafeStateError, "power-on check unavailable"):
            SOArmExecutor(FakeSOBus()).power_on_check()
        self.assertEqual((bus.reads, bus.status_reads), (0, 1))

    def test_motion_is_locked_before_any_primitive(self):
        bus = FakeSOStatusBus()
        ex = SOArmExecutor(bus, "so100")
        with self.assertRaisesRegex(UnsafeStateError, "motion is locked"):
            ex.execute(MoveTo("HOME"))
        self.assertEqual((bus.reads, bus.status_reads), (0, 0))

    def test_capability_matrix_separates_state_and_motion(self):
        self.assertTrue(CREATEBLOCK_BACKEND.motion)
        self.assertTrue(CREATEBLOCK_BACKEND.current_telemetry)
        self.assertTrue(SO_ARM_BACKEND.state_read)
        self.assertTrue(SO_ARM_BACKEND.current_telemetry)
        self.assertFalse(SO_ARM_BACKEND.motion)
        self.assertFalse(SO_ARM_BACKEND.fk_clearance)
        self.assertEqual(set(BACKENDS), {"createblock-5dof", "so-arm-100-101"})

    def test_rejects_unknown_model(self):
        with self.assertRaises(ValueError):
            SOArmExecutor(FakeSOBus(), "so102")


if __name__ == "__main__":
    unittest.main()
