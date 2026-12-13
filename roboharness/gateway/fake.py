"""假执行器（P0）：进程内确定性臂模型，复刻真执行器的拒绝/熔断语义。

与 CreateBlockExecutor 同名方法、同构异常：拒绝路径抛 PrecheckRefused
（网关不改状态），其余 UnsafeStateError 视为熔断（§5.4-3 分类表）。
简化 FK 只保证 z/clearance 语义自洽，不做真实运动学。
"""

from __future__ import annotations

import math
import time

from ..executor.base import PrecheckRefused, UnsafeStateError
from ..executor.createblock import (ArmState, CURRENT_SPIKE_A,
                                    JOINT_LIMITS, JOINT_ORDER)

# 简化 FK：基座高 + 关节俯仰贡献（rad → mm 灵敏度，量级对齐真机手感）
_HOME_Z_MM = 200.0
_Z_GAIN = {"joint2": -95.0, "joint3": -58.0, "joint4": -18.0}
_ARM_RADIUS_MM = 180.0            # 水平伸展半径（joint1 决定朝向）
_HOME_JOINTS = [0.0, -1.5708, 1.5708, 0.0, 0.0, 0.03]   # 高位观察姿，z≈200
_GRIP_OPEN_RAD = 1.2
_GRIP_CLOSED_RAD = 0.03


def _finite(*values):
    return all(isinstance(v, (int, float)) and math.isfinite(v) for v in values)


class FakeArm:
    """确定性内存臂；faults 允许测试注入下一次调用的异常。"""

    def __init__(self):
        self.joints = list(_HOME_JOINTS)
        self._faults = []          # [(method_name_or_None, exc)]，None 匹配任意

    # -- 测试钩子（网页与合同不暴露）--
    def inject_fault(self, exc, method=None):
        self._faults.append((method, exc))

    def _pop_fault(self, method):
        for i, (m, exc) in enumerate(self._faults):
            if m is None or m == method:
                self._faults.pop(i)
                raise exc

    # -- 简化几何 --
    def _fk(self, joints=None):
        joints = self.joints if joints is None else joints
        z = _HOME_Z_MM + sum(g * (joints[i] - _HOME_JOINTS[i])
                             for i, g in ((1, _Z_GAIN["joint2"]),
                                          (2, _Z_GAIN["joint3"]),
                                          (3, _Z_GAIN["joint4"])))
        yaw = joints[0]
        radius = _ARM_RADIUS_MM + 8.0 * math.sin(joints[1] + joints[2])
        return [radius * math.cos(yaw), radius * math.sin(yaw), z,
                joints[1] + joints[2], 0.0]

    def _currents(self):
        wobble = 0.004 * math.sin(time.time() * 1.7)
        return {2: round(0.031 + wobble, 4), 3: round(0.028 - wobble, 4), 5: 0.0}

    def _state(self, motion_ok=None):
        pose = [round(v, 3) for v in self._fk()]
        moving = motion_ok is True
        peaks = {2: round(0.21 if moving else 0.03, 3),
                 3: round(0.18 if moving else 0.03, 3)}
        return ArmState(joints=[round(v, 4) for v in self.joints],
                        currents=self._currents(), tool_z_mm=pose[2],
                        tool_pose=pose, max_currents=peaks,
                        motion_current_ok=motion_ok)

    # -- 执行器同构方法（网关只调这些）--
    def read_state(self):
        self._pop_fault("read_state")
        return self._state()

    def set_joint(self, name, rad, interval_ms=1000):
        self._pop_fault("set_joint")
        if name not in JOINT_LIMITS:
            raise ValueError("未知关节 %s" % name)
        rad = float(rad)
        if not _finite(rad):
            raise PrecheckRefused("目标角度非有限数")
        lo, hi = JOINT_LIMITS[name]
        if not lo - 1e-6 <= rad <= hi + 1e-6:
            raise PrecheckRefused("关节 %s 目标 %.3f 超限位 [%.3f, %.3f]"
                                  % (name, rad, lo, hi))
        idx = JOINT_ORDER.index(name)
        self.joints[idx] = rad
        return self._state(motion_ok=True)

    def move_tool_delta(self, dx, dy, dz):
        self._pop_fault("move_tool_delta")
        delta = [float(dx), float(dy), float(dz)]
        if not _finite(*delta):
            raise PrecheckRefused("笛卡尔请求含非有限分量")
        norm = math.sqrt(sum(v * v for v in delta))
        if norm <= 0.0 or norm > 6.0:
            raise PrecheckRefused("笛卡尔请求必须是非零且不超过 6mm 的微步")
        pose = self._fk()
        if pose[2] < 70.0:
            raise PrecheckRefused("工具 z=%.1fmm 低于 70mm：禁止笛卡尔微步" % pose[2])
        target = [pose[0] + delta[0], pose[1] + delta[1], pose[2] + delta[2]]
        if target[2] < 30.0:
            raise PrecheckRefused("目标 z=%.1fmm 进入趴伏危险区" % target[2])
        # 粗略反解：dz 记到 joint2，水平分量记到 joint1 朝向
        self.joints[1] -= delta[2] / abs(_Z_GAIN["joint2"])
        yaw = math.atan2(pose[1], pose[0]) if pose[:2] != [0.0, 0.0] else 0.0
        lateral = delta[0] * math.cos(yaw) + delta[1] * math.sin(yaw)
        self.joints[0] += lateral / max(1.0, math.hypot(pose[0], pose[1]))
        for i, name in enumerate(JOINT_ORDER):
            lo, hi = JOINT_LIMITS[name]
            self.joints[i] = min(max(self.joints[i], lo), hi)
        return self._state(motion_ok=True)

    def move_free_space(self, target_joints, interval_ms=3000,
                        start_state=None, min_clearance_mm=120.0):
        self._pop_fault("move_free_space")
        if len(target_joints) != 5:
            raise PrecheckRefused("自由空间转场需要五个关节目标")
        for idx, name in enumerate(JOINT_ORDER[:5]):
            lo, hi = JOINT_LIMITS[name]
            if not lo <= float(target_joints[idx]) <= hi:
                raise PrecheckRefused("自由空间目标 %s 超出限位" % name)
        start = start_state or self._state()
        if start.tool_pose is None or start.tool_pose[2] < min_clearance_mm:
            raise PrecheckRefused("转场起点低于任务 clearance：%s" % start.tool_pose)
        for alpha in (i / 20.0 for i in range(21)):     # 路径 z 预检
            interp = [start.joints[i] + (float(target_joints[i]) - start.joints[i])
                      * alpha for i in range(5)]
            if self._fk(interp + [self.joints[5]])[2] < min_clearance_mm:
                raise PrecheckRefused("路径在 %.2f 处跌破 clearance %.1fmm"
                                      % (alpha, min_clearance_mm))
        for i in range(5):
            self.joints[i] = float(target_joints[i])
        return self._state(motion_ok=True)

    def set_gripper(self, rad):
        self._pop_fault("set_gripper")
        rad = float(rad)
        lo, hi = JOINT_LIMITS["left_gripper_joint"]
        if not lo - 1e-6 <= rad <= hi + 1e-6:
            raise PrecheckRefused("夹爪目标 %.3f 超限位 [%.3f, %.3f]" % (rad, lo, hi))
        self.joints[5] = rad
        return self._state()

    def prepare(self):
        self._pop_fault("prepare")
        return self.startup_check(self._state())

    def startup_check(self, state=None):
        self._pop_fault("startup_check")
        state = state or self._state()
        if len(state.joints) != 6:
            raise PrecheckRefused("启动自检失败：关节读数不全 %s" % state.joints)
        for idx, name in enumerate(JOINT_ORDER[:5]):
            lo, hi = JOINT_LIMITS[name]
            if not lo - 0.03 <= state.joints[idx] <= hi + 0.03:
                raise PrecheckRefused(
                    "启动自检失败：%s=%.3frad 超出限位 [%.3f, %.3f]，禁止自动越界回正"
                    % (name, state.joints[idx], lo, hi))
        if state.tool_z_mm is not None and state.tool_z_mm < 30.0:
            raise PrecheckRefused(
                "启动自检失败：工具 z=%.1fmm 低于 30mm —— 趴伏构型" % state.tool_z_mm)
        return state

    def check_currents(self, state):
        loaded = [state.currents.get(s, 0.0) for s in (2, 3)]
        if any(c > CURRENT_SPIKE_A for c in loaded):
            raise UnsafeStateError("电流尖峰 %s —— 立即回退" % state.currents)
