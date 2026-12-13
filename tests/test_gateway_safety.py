"""状态机与安全语义测试（§11「状态机」「拒绝与熔断」行）。

拒绝 = PrecheckRefused：不发运动、状态回 READY、原话上屏；
熔断 = 其余 UnsafeStateError：进 HALTED，必须 robot.reset；
estop 锁存与解除、电流尖峰门、单飞 BUSY、租约三态。
"""

import tempfile
import threading
import unittest

from roboharness.executor.base import PrecheckRefused, UnsafeStateError
from roboharness.gateway.contract import (E_BUSY, E_FUSED, E_LEASE_BUSY,
                                          E_NO_LEASE, E_NOT_READY,
                                          E_PRECHECK_REFUSED, RpcError)
from roboharness.gateway.fake import FakeArm
from roboharness.gateway.journal import Journal
from roboharness.gateway.lease import LeaseAuthority
from roboharness.gateway.supervisor import Supervisor


def make_sup(executor=None, journal=None):
    executor = executor or FakeArm()
    journal = journal or Journal(tempfile.mkdtemp(prefix="rh-gw-test-"))
    sup = Supervisor(executor, journal, LeaseAuthority(), telemetry_poll_s=3600)
    return sup, executor, journal


def ready_sup():
    sup, executor, journal = make_sup()
    sup.dispatch("op", "lease.acquire", {})
    sup.dispatch("op", "robot.prepare", {})
    return sup, executor, journal


class TestStateMachine(unittest.TestCase):
    def test_boot_is_unprepared(self):
        sup, _, _ = make_sup()
        self.assertEqual(sup.status_snapshot()["state"], "UNPREPARED")

    def test_motion_before_prepare_refused(self):
        sup, _, _ = make_sup()
        sup.dispatch("op", "lease.acquire", {})
        with self.assertRaises(RpcError) as cm:
            sup.dispatch("op", "motion.joint", {"name": "joint1", "rad": 0.05})
        self.assertEqual(cm.exception.code, E_NOT_READY)
        self.assertEqual(cm.exception.data["state"], "UNPREPARED")

    def test_prepare_gates_ready(self):
        sup, _, _ = ready_sup()
        self.assertEqual(sup.status_snapshot()["state"], "READY")

    def test_motion_requires_lease(self):
        sup, _, _ = ready_sup()
        sup.dispatch("op", "lease.release", {})
        with self.assertRaises(RpcError) as cm:
            sup.dispatch("op", "motion.joint", {"name": "joint1", "rad": 0.05})
        self.assertEqual(cm.exception.code, E_NO_LEASE)

    def test_prepare_requires_lease(self):
        # 2026-12-13 win11 复核发现：prepare 曾漏租约检查，与 §4.3 表不符
        sup, _, _ = make_sup()
        with self.assertRaises(RpcError) as cm:
            sup.dispatch("op", "robot.prepare", {})
        self.assertEqual(cm.exception.code, E_NO_LEASE)
        self.assertEqual(sup.status_snapshot()["state"], "UNPREPARED")
        sup.dispatch("op", "lease.acquire", {})
        sup.dispatch("op", "robot.prepare", {})
        self.assertEqual(sup.status_snapshot()["state"], "READY")

    def test_reset_requires_lease(self):
        sup, executor, _ = ready_sup()
        executor.inject_fault(UnsafeStateError("熔断"), "set_joint")
        with self.assertRaises(RpcError):
            sup.dispatch("op", "motion.joint", {"name": "joint1", "rad": 0.10})
        sup.dispatch("op", "lease.release", {})
        with self.assertRaises(RpcError) as cm:
            sup.dispatch("op", "robot.reset", {})
        self.assertEqual(cm.exception.code, E_NO_LEASE)
        self.assertEqual(sup.status_snapshot()["state"], "HALTED")
        sup.dispatch("op", "lease.acquire", {})
        sup.dispatch("op", "robot.reset", {})
        self.assertEqual(sup.status_snapshot()["state"], "READY")


class TestRefusalVsFusing(unittest.TestCase):
    def test_precheck_refused_keeps_ready(self):
        sup, executor, _ = ready_sup()
        # 网关校验先拦参数（-32602）不算执行器拒绝；注入执行器原话拒绝
        # 模拟"缓存读数新鲜但执行器实时读数越界"的窗口
        executor.inject_fault(PrecheckRefused("关节 joint1 目标 3.000 超限位"), "set_joint")
        with self.assertRaises(RpcError) as cm:
            sup.dispatch("op", "motion.joint", {"name": "joint1", "rad": 0.10})
        self.assertEqual(cm.exception.code, E_PRECHECK_REFUSED)
        self.assertEqual(cm.exception.data["reason"], "关节 joint1 目标 3.000 超限位")
        self.assertEqual(sup.status_snapshot()["state"], "READY")
        refusals = [e for e in sup.events_after(0) if e["kind"] == "refusal"]
        self.assertTrue(refusals)

    def test_executor_precheck_exception_maps_to_refused(self):
        sup, executor, _ = ready_sup()
        executor.inject_fault(UnsafeStateError("关节 joint1 跟踪失败"), "set_joint")
        with self.assertRaises(RpcError) as cm:
            sup.dispatch("op", "motion.joint", {"name": "joint1", "rad": 0.10})
        self.assertEqual(cm.exception.code, E_FUSED)
        self.assertEqual(sup.status_snapshot()["state"], "HALTED")

    def test_fused_requires_reset(self):
        sup, executor, _ = ready_sup()
        executor.inject_fault(UnsafeStateError("运动电流门未过"), "set_joint")
        with self.assertRaises(RpcError):
            sup.dispatch("op", "motion.joint", {"name": "joint1", "rad": 0.10})
        with self.assertRaises(RpcError) as cm:
            sup.dispatch("op", "motion.joint", {"name": "joint1", "rad": 0.10})
        self.assertEqual(cm.exception.code, E_NOT_READY)
        sup.dispatch("op", "robot.reset", {})
        self.assertEqual(sup.status_snapshot()["state"], "READY")

    def test_reset_refused_stays_halted(self):
        sup, executor, _ = ready_sup()
        executor.inject_fault(UnsafeStateError("熔断"), "set_joint")
        with self.assertRaises(RpcError):
            sup.dispatch("op", "motion.joint", {"name": "joint1", "rad": 0.10})
        executor.inject_fault(PrecheckRefused("启动自检失败：趴伏"), "startup_check")
        with self.assertRaises(RpcError) as cm:
            sup.dispatch("op", "robot.reset", {})
        self.assertEqual(cm.exception.code, E_PRECHECK_REFUSED)
        self.assertEqual(sup.status_snapshot()["state"], "HALTED")

    def test_io_error_maps_state_unknown(self):
        sup, executor, _ = ready_sup()
        executor.inject_fault(OSError("SSH 断开"), "set_joint")
        with self.assertRaises(RpcError) as cm:
            sup.dispatch("op", "motion.joint", {"name": "joint1", "rad": 0.10})
        self.assertEqual(cm.exception.code, -32023)
        self.assertEqual(sup.status_snapshot()["state"], "HALTED")


class TestEstop(unittest.TestCase):
    def test_estop_latches_and_blocks_motion(self):
        sup, _, _ = ready_sup()
        sup.dispatch("op", "estop", {})
        self.assertEqual(sup.status_snapshot()["state"], "ESTOPPED")
        with self.assertRaises(RpcError) as cm:
            sup.dispatch("op", "motion.joint", {"name": "joint1", "rad": 0.05})
        self.assertEqual(cm.exception.code, E_NOT_READY)

    def test_estop_reset_requires_prepare(self):
        sup, _, _ = ready_sup()
        sup.dispatch("op", "estop", {})
        sup.dispatch("op", "estop.reset", {})
        self.assertEqual(sup.status_snapshot()["state"], "UNPREPARED")
        with self.assertRaises(RpcError):
            sup.dispatch("op", "motion.joint", {"name": "joint1", "rad": 0.05})


class TestCurrentSpikeGate(unittest.TestCase):
    def test_reading_spike_halts(self):
        sup, _, _ = ready_sup()
        from roboharness.executor.createblock import ArmState
        spiked = ArmState(joints=[0, -1.57, 1.57, 0, 0, 0.03],
                          currents={2: 1.5, 3: 0.03, 5: 0.0},
                          tool_z_mm=200.0, tool_pose=[180.0, 0.0, 200.0, 0.0, 0.0])
        sup._accept_reading(spiked)
        self.assertEqual(sup.status_snapshot()["state"], "HALTED")


class TestSingleFlight(unittest.TestCase):
    def test_concurrent_motion_one_wins(self):
        sup, executor, _ = ready_sup()
        gate = threading.Event()
        real_set_joint = executor.set_joint

        def slow_set_joint(name, rad, interval_ms=1000):
            gate.wait(timeout=5)
            return real_set_joint(name, rad, interval_ms=interval_ms)

        executor.set_joint = slow_set_joint
        errors = []

        def first():
            try:
                sup.dispatch("op", "motion.joint", {"name": "joint1", "rad": 0.10})
            except RpcError as e:
                errors.append(e.code)

        t = threading.Thread(target=first)
        t.start()
        # 等第一次进入执行（状态 BUSY 或直接轮询锁）
        import time as _t
        _t.sleep(0.15)
        with self.assertRaises(RpcError) as cm:
            sup.dispatch("op", "motion.joint", {"name": "joint1", "rad": -0.10})
        self.assertEqual(cm.exception.code, E_BUSY)
        gate.set()
        t.join(timeout=5)
        self.assertEqual(errors, [])
        self.assertEqual(sup.status_snapshot()["state"], "READY")


class TestLease(unittest.TestCase):
    def test_second_session_lease_busy(self):
        sup, _, _ = ready_sup()                       # op 持有租约
        with self.assertRaises(RpcError) as cm:
            sup.dispatch("b", "lease.acquire", {})
        self.assertEqual(cm.exception.code, E_LEASE_BUSY)

    def test_lease_expires_without_heartbeat(self):
        import time as _t
        sup, executor, _ = make_sup()
        sup._lease = LeaseAuthority(ttl_s=0.2)
        sup.dispatch("op", "lease.acquire", {})
        sup.dispatch("op", "robot.prepare", {})
        _t.sleep(0.35)
        with self.assertRaises(RpcError) as cm:
            sup.dispatch("op", "motion.joint", {"name": "joint1", "rad": 0.05})
        self.assertEqual(cm.exception.code, E_NO_LEASE)

    def test_heartbeat_extends(self):
        import time as _t
        sup, _, _ = make_sup()
        sup._lease = LeaseAuthority(ttl_s=0.3)
        sup.dispatch("op", "lease.acquire", {})
        for _ in range(4):
            _t.sleep(0.15)
            sup.dispatch("op", "lease.heartbeat", {})
        result = sup.dispatch("op", "capabilities.get", {})
        self.assertTrue(result["gateway"])           # 租约仍在：直接发运动验证
        sup.dispatch("op", "robot.prepare", {})
        r = sup.dispatch("op", "motion.joint", {"name": "joint1", "rad": 0.05})
        self.assertEqual(r["state"], "READY")

    def test_lease_survives_takeover(self):
        sup, _, _ = make_sup()
        sup.dispatch("a", "lease.acquire", {})
        sup._lease.release("a")
        ok = sup.dispatch("b", "lease.acquire", {})
        self.assertTrue(ok["acquired"])


if __name__ == "__main__":
    unittest.main()
