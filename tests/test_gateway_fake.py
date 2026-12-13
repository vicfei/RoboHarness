"""假执行器与遥测/通知测试（§11 覆盖 fake 语义与 §4.5 通知字段）。"""

import tempfile
import time
import unittest

from roboharness.executor.base import PrecheckRefused, UnsafeStateError
from roboharness.executor.createblock import JOINT_LIMITS, JOINT_ORDER
from roboharness.gateway.fake import FakeArm
from roboharness.gateway.journal import Journal
from roboharness.gateway.lease import LeaseAuthority
from roboharness.gateway.supervisor import Supervisor


class TestFakeArmSemantics(unittest.TestCase):
    def setUp(self):
        self.arm = FakeArm()

    def test_initial_pose_is_high(self):
        state = self.arm.read_state()
        self.assertGreater(state.tool_z_mm, 150.0)
        self.assertEqual(len(state.joints), 6)
        self.assertTrue(set(state.currents) == {2, 3, 5})

    def test_set_joint_updates_joints(self):
        self.arm.set_joint("joint3", 1.2)
        self.assertAlmostEqual(self.arm.read_state().joints[2], 1.2, places=3)

    def test_set_joint_out_of_limit_refused(self):
        with self.assertRaises(PrecheckRefused):
            self.arm.set_joint("joint2", -0.10)   # 上限 -0.2269

    def test_tool_delta_moves_pose(self):
        before = self.arm.read_state().tool_pose
        self.arm.move_tool_delta(0.0, 0.0, 4.0)
        after = self.arm.read_state().tool_pose
        self.assertAlmostEqual(after[2] - before[2], 4.0, places=1)

    def test_tool_delta_over_6mm_refused(self):
        with self.assertRaises(PrecheckRefused):
            self.arm.move_tool_delta(4.0, 4.0, 4.0)

    def _sink(self, target_z):
        """把 z 压到目标以下：joint2 撞上限后换 joint3/joint4 继续。"""
        order = [("joint2", 0.3), ("joint3", 0.3), ("joint4", 0.4)]
        idx = {n: JOINT_ORDER.index(n) for n, _ in order}
        while self.arm.read_state().tool_z_mm > target_z:
            moved = False
            for name, step in order:
                lo, hi = JOINT_LIMITS[name]
                cur = self.arm.joints[idx[name]]
                if cur + step <= hi + 1e-9:
                    self.arm.set_joint(name, cur + step)
                    moved = True
                    break
            if not moved:
                raise AssertionError("压不下去了 z=%.1f" % self.arm.read_state().tool_z_mm)

    def test_tool_delta_low_z_refused(self):
        self._sink(75.0)
        self.assertLess(self.arm.read_state().tool_z_mm, 75.0)
        with self.assertRaises(PrecheckRefused):
            self.arm.move_tool_delta(0.0, 0.0, -2.0)

    def test_free_space_checks_path(self):
        home = list(self.arm.joints[:5])
        with self.assertRaises(PrecheckRefused):
            # joint2 抬平（j3 不动）会让 z 跌破 120mm clearance
            self.arm.move_free_space([0.0, -0.5, 1.5708, 0.0, 0.0])
        self.arm.move_free_space([0.2] + home[1:])   # 只动 joint1：安全
        self.assertAlmostEqual(self.arm.joints[0], 0.2, places=3)

    def test_gripper_limits(self):
        state = self.arm.set_gripper(1.2)
        self.assertTrue(state.held)
        self.arm.set_gripper(0.03)
        self.assertFalse(self.arm.read_state().held)
        with self.assertRaises(PrecheckRefused):
            self.arm.set_gripper(2.0)

    def test_startup_check_collapsed_refused(self):
        self._sink(28.0)
        with self.assertRaises(PrecheckRefused):
            self.arm.startup_check()

    def test_fault_injection(self):
        self.arm.inject_fault(UnsafeStateError("熔断演练"), "set_joint")
        with self.assertRaises(UnsafeStateError):
            self.arm.set_joint("joint1", 0.1)
        self.arm.set_joint("joint1", 0.05)          # 注入只生效一次


class TestTelemetrySnapshot(unittest.TestCase):
    def test_snapshot_fields(self):
        sup = Supervisor(FakeArm(), Journal(tempfile.mkdtemp()), LeaseAuthority(),
                         telemetry_poll_s=3600)
        sup.start()
        try:
            sup.dispatch("op", "lease.acquire", {})
            sup.dispatch("op", "robot.prepare", {})
            result = sup.dispatch("op", "motion.joint",
                                  {"name": "joint1", "rad": 0.10})
            t = result["telemetry"]
            for key in ("seq", "age_ms", "busy", "joints", "currents_a",
                        "max_currents_a", "motion_current_ok", "tool",
                        "grip_angle_rad", "held"):
                self.assertIn(key, t)
            self.assertIn("joint1", t["joints"])
            self.assertIn("left_gripper_joint", t["joints"])
            self.assertTrue(all(k in ("2", "3", "5") for k in t["currents_a"]))
            self.assertIn("z", t["tool"])
            self.assertIsInstance(t["age_ms"], int)
        finally:
            sup.stop()

    def test_age_grows_between_reads(self):
        sup = Supervisor(FakeArm(), Journal(tempfile.mkdtemp()), LeaseAuthority(),
                         telemetry_poll_s=3600)
        sup.start()
        try:
            sup.dispatch("op", "lease.acquire", {})
            sup.dispatch("op", "state.read", {})
            first = sup.telemetry_snapshot()
            time.sleep(0.15)
            second = sup.telemetry_snapshot()
            self.assertGreaterEqual(second["age_ms"], first["age_ms"])
        finally:
            sup.stop()


if __name__ == "__main__":
    unittest.main()
