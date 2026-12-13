"""监督层（§5）：状态机、单飞、租约执行、后台遥测。

状态字符串严格按 §5.1 表：UNPREPARED/READY/BUSY/HALTED/ESTOPPED；
busy 是独立标志（§4.5 status 字段），执行任何执行器调用期间为真。
estop 是最深的锁存：ESTOPPED 之下电流门不再改状态（先到先得）。
"""

from __future__ import annotations

import threading
import time
from collections import deque

from ..executor.base import PrecheckRefused, UnsafeStateError
from ..executor.createblock import CURRENT_SPIKE_A, JOINT_ORDER
from .contract import (E_BUSY, E_FUSED, E_LEASE_BUSY,
                       E_NO_LEASE, E_NOT_READY, E_PRECHECK_REFUSED,
                       E_STATE_UNKNOWN, METHOD_TABLE,
                       STATE_CACHE_MAX_AGE_S, RpcError,
                       capabilities_payload, validate_gripper_params,
                       validate_joint_params, validate_pose_params,
                       validate_tool_step_params)

STATES = ("UNPREPARED", "READY", "BUSY", "HALTED", "ESTOPPED")


def _arm_to_dict(state):
    """ArmState → §4.5 telemetry 载荷。"""
    joints = {name: state.joints[i] if i < len(state.joints) else 0.0
              for i, name in enumerate(JOINT_ORDER)}
    tool = None
    if state.tool_pose is not None and len(state.tool_pose) >= 5:
        tool = {"x": state.tool_pose[0], "y": state.tool_pose[1],
                "z": state.tool_pose[2], "pitch": state.tool_pose[3],
                "roll": state.tool_pose[4]}
    return {
        "joints": joints,
        "currents_a": {str(k): v for k, v in state.currents.items()},
        "max_currents_a": {str(k): v for k, v in state.max_currents.items()},
        "motion_current_ok": state.motion_current_ok,
        "tool": tool,
        "grip_angle_rad": joints["left_gripper_joint"],
        "held": state.held,
    }


class Supervisor:
    def __init__(self, executor, journal, lease_auth, executor_kind="fake",
                 telemetry_poll_s=1.0):
        self._executor = executor
        self._journal = journal
        self._lease = lease_auth
        self._executor_kind = executor_kind
        self._poll_s = telemetry_poll_s

        self._lock = threading.Lock()          # 保护以下字段
        self._state = "UNPREPARED"
        self._busy = False
        self._rev = 0                           # status 版本号
        self._read_seq = 0                      # telemetry 序号
        self._cached = None                     # 最近一次 ArmState
        self._cached_at = 0.0                   # time.monotonic()
        self._events = deque(maxlen=500)
        self._event_seq = 0
        self._stop = threading.Event()
        self._motion_lock = threading.Lock()    # §5.3 单飞：深度 1，不排队
        self._worker = threading.Thread(target=self._telemetry_loop,
                                        name="rh-telemetry", daemon=True)

    # -- 生命周期 --
    def start(self):
        self._worker.start()
        self._emit("info", "网关启动，状态 UNPREPARED（上电不动作）")

    def stop(self):
        self._stop.set()
        self._worker.join(timeout=3.0)

    # -- 快照（SSE 与测试用）--
    def status_snapshot(self):
        with self._lock:
            holder = self._lease.holder
            return {"rev": self._rev, "state": self._state, "busy": self._busy,
                    "lease": {"held": holder is not None,
                              "remaining_s": round(self._lease.remaining_s, 2)}}

    def telemetry_snapshot(self):
        with self._lock:
            seq, cached, at, busy = self._read_seq, self._cached, self._cached_at, self._busy
        if cached is None:
            return {"seq": seq, "age_ms": None, "busy": busy}
        payload = _arm_to_dict(cached)
        payload.update({"seq": seq,
                        "age_ms": int((time.monotonic() - at) * 1000),
                        "busy": busy})
        return payload

    def events_after(self, seq):
        with self._lock:
            return [dict(e) for e in self._events if e["seq"] > seq]

    # -- 内部工具 --
    def _emit(self, kind, text):
        with self._lock:
            self._event_seq += 1
            self._events.append({"seq": self._event_seq, "kind": kind,
                                 "text": str(text)})
        self._journal.event(kind, str(text))

    def _transition(self, new, reason):
        with self._lock:
            old, self._state = self._state, new
            self._rev += 1
        self._journal.transition(old, new, reason)
        self._emit("transition", "%s → %s（%s）" % (old, new, reason))

    def _set_busy(self, value):
        with self._lock:
            self._busy = value
            self._rev += 1

    def _accept_reading(self, state, source="telemetry"):
        with self._lock:
            self._cached, self._cached_at = state, time.monotonic()
            self._read_seq += 1
        self._journal.reading(_arm_to_dict(state))
        loaded = [state.currents.get(s, 0.0) for s in (2, 3)]
        if any(c > CURRENT_SPIKE_A for c in loaded):
            with self._lock:
                current = self._state
            if current in ("UNPREPARED", "READY", "BUSY"):
                self._transition("HALTED", "新读数电流尖峰 %s" % state.currents)
                self._emit("fuse", "电流尖峰 %s —— 进 HALTED" % state.currents)

    def _classify_unsafe(self, exc):
        """UnsafeStateError → FUSED；底层 IO/超时 → STATE_UNKNOWN（§4.6）。"""
        if isinstance(exc, (TimeoutError, OSError, EOFError)):
            return E_STATE_UNKNOWN
        text = str(exc)
        if "STATE 解析失败" in text or "无响应" in text:
            return E_STATE_UNKNOWN
        return E_FUSED

    def _reading_failed(self, text):
        with self._lock:
            current = self._state
        if current in ("UNPREPARED", "READY", "BUSY"):
            self._transition("HALTED", "读数失败：%s" % text)
            self._emit("fuse", "状态未知（%s）—— 进 HALTED" % text)

    def _refresh_state_if_stale(self):
        """校验用的读数超过 5 s 没更新，先读一次再判（§4.4）。"""
        with self._lock:
            age = time.monotonic() - self._cached_at if self._cached else None
        if self._cached is None or age > STATE_CACHE_MAX_AGE_S:
            state = self._executor.read_state()
            self._accept_reading(state, source="preflight")

    def _cached_joints(self):
        with self._lock:
            return list(self._cached.joints) if self._cached else None

    def _cached_tool_z(self):
        with self._lock:
            if self._cached is not None and self._cached.tool_pose:
                return self._cached.tool_pose[2]
            return None

    # -- 后台遥测（§4.5/§6：缓存读数，空闲时刷新）--
    def _telemetry_loop(self):
        while not self._stop.wait(self._poll_s):
            if self._motion_lock.acquire(blocking=False):
                try:
                    self._accept_reading(self._executor.read_state())
                except UnsafeStateError as e:
                    self._reading_failed(str(e))
                except Exception as e:  # paramiko/socket 等底层故障 → 状态未知
                    self._reading_failed("%s: %s" % (type(e).__name__, e))
                finally:
                    self._motion_lock.release()

    # -- 运动公共流（§5.1/§5.3）--
    def _run_gated(self, method, validator, executor_call, success_to=None):
        if not self._motion_lock.acquire(blocking=False):
            raise RpcError(E_BUSY, "已有一条指令在执行，不排队")
        self._set_busy(True)
        try:
            self._refresh_state_if_stale()
            args = validator()
            with self._lock:
                old = self._state
            if old == "READY":
                self._transition("BUSY", "%s 开始" % method)
            try:
                state = executor_call(args)
            except PrecheckRefused as e:
                # 拒绝：运动未发出，回 READY 并上屏原因（§5.1）
                with self._lock:
                    current = self._state
                if current == "BUSY":
                    self._transition("READY", "%s 运动前被拒" % method)
                self._emit("refusal", "%s 被拒：%s" % (method, e))
                raise RpcError(E_PRECHECK_REFUSED, "运动前被拒",
                               {"reason": str(e)})
            except UnsafeStateError as e:
                code = self._classify_unsafe(e)
                self._transition("HALTED", "%s %s：%s"
                                 % (method, "状态未知" if code == E_STATE_UNKNOWN
                                    else "熔断", e))
                self._emit("fuse", "%s：%s" % (method, e))
                raise RpcError(code, "熔断或状态未知", {"reason": str(e)})
            except (TimeoutError, OSError, EOFError) as e:
                # SSH/socket 等底层故障：读不到状态 → STATE_UNKNOWN（§4.6）
                self._transition("HALTED", "%s 底层故障" % method)
                self._emit("fuse", "%s 状态未知：%s: %s" % (method, type(e).__name__, e))
                raise RpcError(E_STATE_UNKNOWN, "熔断或状态未知",
                               {"reason": "%s: %s" % (type(e).__name__, e)})
            self._accept_reading(state, source=method)
            with self._lock:
                current = self._state
            if current == "BUSY":
                self._transition("READY", "%s 完成" % method)
            elif success_to is not None and current != success_to:
                self._transition(success_to, "%s 通过" % method)
            return {"state": self.status_snapshot()["state"],
                    "telemetry": self.telemetry_snapshot()}
        finally:
            self._set_busy(False)
            self._motion_lock.release()

    # -- dispatch（server 的唯一入口；session.pair/close 在 server 层）--
    def dispatch(self, session_id, method, params):
        if method not in METHOD_TABLE:
            raise RpcError(-32601, "未知方法 %r（合同 %s）" % (method, "roboharness.web/1"))
        needs_lease, allowed = METHOD_TABLE[method]
        if needs_lease and not self._lease.held_by(session_id):
            raise RpcError(E_NO_LEASE, "没有租约或租约已过期")
        if allowed is not None:
            with self._lock:
                current = self._state
            if current == "BUSY" and "READY" in allowed:
                # BUSY 即"有指令在飞"：对运动类回 BUSY 而非 NOT_READY（§4.6）
                raise RpcError(E_BUSY, "已有一条指令在执行，不排队")
            if current not in allowed:
                raise RpcError(E_NOT_READY, "状态 %s 不允许 %s" % (current, method),
                               {"state": current})
        handler = getattr(self, "_m_" + method.replace(".", "_"))
        return handler(session_id, params or {})

    # -- 租约方法 --
    def _m_lease_acquire(self, session_id, params):
        ok, _holder = self._lease.acquire(session_id)
        if not ok:
            raise RpcError(E_LEASE_BUSY, "租约被别的控制者持有")
        self._emit("info", "控制者接管（租约 2.0 s）")
        return {"acquired": True, "state": self.status_snapshot()["state"]}

    def _m_lease_heartbeat(self, session_id, params):
        if not self._lease.heartbeat(session_id):
            raise RpcError(E_NO_LEASE, "租约已易主或过期")
        return {"ok": True, "remaining_s": round(self._lease.remaining_s, 2)}

    def _m_lease_release(self, session_id, params):
        self._lease.release(session_id)
        return {"ok": True}

    # -- 只读方法 --
    def _m_capabilities_get(self, session_id, params):
        with self._lock:
            state, busy = self._state, self._busy
        return capabilities_payload(state, busy, self._executor_kind)

    def _m_state_read(self, session_id, params):
        if not self._motion_lock.acquire(blocking=False):
            raise RpcError(E_BUSY, "已有一条指令在执行，不排队")
        self._set_busy(True)
        try:
            state = self._executor.read_state()
            self._accept_reading(state, source="state.read")
            return {"state": self.status_snapshot()["state"],
                    "telemetry": self.telemetry_snapshot()}
        except UnsafeStateError as e:
            code = self._classify_unsafe(e)
            self._reading_failed(str(e))
            raise RpcError(code, "读数失败", {"reason": str(e)})
        finally:
            self._set_busy(False)
            self._motion_lock.release()

    def _m_journal_tail(self, session_id, params):
        try:
            n = int(params.get("n", 50))
        except (TypeError, ValueError):
            raise RpcError(-32602, "n 必须是整数")
        return {"entries": self._journal.tail(n)}

    # -- 安全方法 --
    def _m_robot_prepare(self, session_id, params):
        # 允许 UNPREPARED/READY（§4.3）；执行期间状态字符串不动（§5.1 无此转移）
        def call(_args):
            return self._executor.prepare()
        return self._run_gated("robot.prepare", lambda: None, call, success_to="READY")

    def _m_robot_reset(self, session_id, params):
        def call(_args):
            return self._executor.startup_check()
        return self._run_gated("robot.reset", lambda: None, call, success_to="READY")

    def _m_estop(self, session_id, params):
        with self._lock:
            old = self._state
        if old != "ESTOPPED":
            self._transition("ESTOPPED", "操作者急停")
            self._emit("estop", "急停锁存：在飞指令至多跑完当前一步")
        return {"state": "ESTOPPED"}

    def _m_estop_reset(self, session_id, params):
        self._transition("UNPREPARED", "解除急停，须重新自检")
        return {"state": "UNPREPARED"}

    # -- 运动方法（§4.3/§4.4）--
    def _m_motion_joint(self, session_id, params):
        def validator():
            return validate_joint_params(params, self._cached_joints())

        def call(args):
            name, rad, interval_ms = args
            return self._executor.set_joint(name, rad, interval_ms=interval_ms)
        return self._run_gated("motion.joint", validator, call)

    def _m_motion_tool_step(self, session_id, params):
        def validator():
            return validate_tool_step_params(params, self._cached_tool_z())

        def call(args):
            return self._executor.move_tool_delta(*args)
        return self._run_gated("motion.tool_step", validator, call)

    def _m_motion_pose(self, session_id, params):
        def validator():
            return validate_pose_params(params)

        def call(args):
            return self._executor.move_free_space(args)
        return self._run_gated("motion.pose", validator, call)

    def _m_gripper_set(self, session_id, params):
        def validator():
            return validate_gripper_params(params)

        def call(args):
            return self._executor.set_gripper(args)
        return self._run_gated("gripper.set", validator, call)
