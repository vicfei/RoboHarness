"""网关合同测试：方法表、参数校验、错误码、能力载荷（§11「合同」行）。"""

import unittest

from roboharness.executor.base import PrecheckRefused, UnsafeStateError
from roboharness.gateway import contract
from roboharness.gateway.contract import (
    CONTRACT_VERSION, METHOD_TABLE, RpcError, validate_gripper_params,
    validate_joint_params, validate_pose_params, validate_tool_step_params)


class TestMethodTable(unittest.TestCase):
    def test_contract_frozen(self):
        self.assertEqual(CONTRACT_VERSION, "roboharness.web/1")

    def test_motion_methods_require_ready_and_lease(self):
        for m in ("motion.joint", "motion.tool_step", "motion.pose", "gripper.set"):
            needs_lease, states = METHOD_TABLE[m]
            self.assertTrue(needs_lease)
            self.assertEqual(states, ("READY",))

    def test_lease_column_matches_contract_table(self):
        # §4.3 表逐行核对（2026-12-13 win11 复核发现 prepare/reset 抄错后立的闸）
        needs = {"state.read", "robot.prepare", "robot.reset",
                 "motion.joint", "motion.tool_step", "motion.pose",
                 "gripper.set", "estop", "estop.reset"}
        for method, (lease_flag, _states) in METHOD_TABLE.items():
            self.assertEqual(lease_flag, method in needs,
                             "%s 租约列与 §4.3 表不符" % method)
        self.assertEqual(needs, {m for m, (f, _s) in METHOD_TABLE.items() if f},
                         "METHOD_TABLE 与 §4.3 需租约集合不一致")

    def test_locked_operations_absent(self):
        for banned in ("execute", "home", "move_contact_delta", "move_contact_approach",
                       "recover_low_pose", "set_damping"):
            self.assertNotIn(banned, METHOD_TABLE)
            self.assertNotIn(banned, [k.split(".", 1)[-1] for k in METHOD_TABLE])

    def test_estop_reset_only_from_estopped(self):
        self.assertEqual(METHOD_TABLE["estop.reset"], (True, ("ESTOPPED",)))

    def test_precheck_refused_is_subclass(self):
        self.assertTrue(issubclass(PrecheckRefused, UnsafeStateError))


class TestJointValidation(unittest.TestCase):
    def _ok(self, **kw):
        params = dict(name="joint3", rad=1.2)
        params.update(kw)
        return validate_joint_params(params, [0.0, -1.0, 1.05, 0.7, 0.0, 0.3])

    def test_valid(self):
        name, rad, interval = self._ok()
        self.assertEqual((name, rad, interval), ("joint3", 1.2, 1000))

    def test_unknown_joint(self):
        with self.assertRaises(RpcError) as cm:
            validate_joint_params({"name": "joint9", "rad": 0.0}, None)
        self.assertEqual(cm.exception.code, -32602)

    def test_gripper_joint_rejected(self):
        with self.assertRaises(RpcError):
            validate_joint_params({"name": "left_gripper_joint", "rad": 0.5}, None)

    def test_out_of_limits(self):
        with self.assertRaises(RpcError) as cm:
            self._ok(rad=3.0)
        self.assertEqual(cm.exception.code, -32602)

    def test_step_too_large(self):
        with self.assertRaises(RpcError) as cm:
            self._ok(rad=1.05 + 0.36)
        self.assertEqual(cm.exception.code, -32602)

    def test_step_at_limit_accepted(self):
        self._ok(rad=1.05 + 0.35)

    def test_interval_bounds(self):
        with self.assertRaises(RpcError):
            self._ok(interval_ms=499)
        with self.assertRaises(RpcError):
            self._ok(interval_ms=1501)
        self._ok(interval_ms=500)
        self._ok(interval_ms=1500)

    def test_nonfinite_rad(self):
        with self.assertRaises(RpcError):
            validate_joint_params({"name": "joint1", "rad": float("inf")}, None)
        with self.assertRaises(RpcError):
            validate_joint_params({"name": "joint1", "rad": "x"}, None)

    def test_bool_rejected(self):
        with self.assertRaises(RpcError):
            validate_joint_params({"name": "joint1", "rad": True}, None)


class TestToolStepValidation(unittest.TestCase):
    def test_valid(self):
        dx, dy, dz = validate_tool_step_params({"dx": 2, "dy": 0, "dz": -2}, 100.0)
        self.assertEqual((dx, dy, dz), (2.0, 0.0, -2.0))

    def test_zero_norm_rejected(self):
        with self.assertRaises(RpcError) as cm:
            validate_tool_step_params({"dx": 0, "dy": 0, "dz": 0}, 100.0)
        self.assertEqual(cm.exception.code, -32602)

    def test_over_6mm_rejected(self):
        with self.assertRaises(RpcError):
            validate_tool_step_params({"dx": 4, "dy": 4, "dz": 4}, 100.0)

    def test_low_z_rejected(self):
        with self.assertRaises(RpcError) as cm:
            validate_tool_step_params({"dx": 0, "dy": 0, "dz": 2}, 69.9)
        self.assertIn("70", str(cm.exception.message))

    def test_z_boundary_accepted(self):
        validate_tool_step_params({"dx": 0, "dy": 0, "dz": 2}, 70.0)


class TestPoseAndGripperValidation(unittest.TestCase):
    def test_pose_whitelist_empty(self):
        with self.assertRaises(RpcError):
            validate_pose_params({"name": "observe_high"})

    def test_gripper_only_open_close(self):
        self.assertEqual(validate_gripper_params({"command": "open"}), 1.2)
        self.assertEqual(validate_gripper_params({"command": "close"}), 0.03)
        with self.assertRaises(RpcError):
            validate_gripper_params({"command": 45})
        with self.assertRaises(RpcError):
            validate_gripper_params({"command": "half"})


class TestCapabilitiesPayload(unittest.TestCase):
    def test_payload_shape(self):
        payload = contract.capabilities_payload("READY", False, "fake")
        self.assertEqual(payload["contract"], CONTRACT_VERSION)
        self.assertEqual(payload["gateway"]["state"], "READY")
        self.assertTrue(payload["capabilities"]["motion"])
        self.assertFalse(payload["capabilities"]["contact_approach"])
        self.assertFalse(payload["capabilities"]["low_pose_recovery"])
        c = payload["constants"]
        self.assertEqual(c["joint_step_max_rad"], 0.35)
        self.assertEqual(c["tool_step_max_mm"], 6.0)
        self.assertEqual(c["tool_min_z_mm"], 70.0)
        self.assertEqual(c["named_poses"], {})
        self.assertEqual(c["client_type"], "web")
        self.assertIn("joint1", payload["joint_limits"])


if __name__ == "__main__":
    unittest.main()
