"""roboharness.web/1 合同：方法表、服务端校验、错误码（docs/web-pilot-design-zh.md §4）。

冻结语义不冻结客户端枚举：本版只定义 web（cookie + 同源），android 等
token 配对类型留扩展位（§4.2）。网关核心只依赖标准库 + executor.base。
"""

from __future__ import annotations

import math

from ..executor.createblock import JOINT_LIMITS

CONTRACT_VERSION = "roboharness.web/1"
CLIENT_TYPE = "web"          # X-RoboHarness-Client 唯一合法值（本版）
CLIENT_HEADER = "X-RoboHarness-Client"

# ---- JSON-RPC 扩展错误码（§4.6）----
E_UNAUTHORIZED = -32001        # 无有效会话（HTTP 401）
E_FORBIDDEN_ORIGIN = -32002    # 来源校验不过（HTTP 403）
E_LEASE_BUSY = -32010
E_NO_LEASE = -32011
E_NOT_READY = -32012           # data.state 给出当前状态
E_BUSY = -32013
E_ARM_BUSY = -32014
E_PRECHECK_REFUSED = -32021    # data.reason 是执行器原话
E_FUSED = -32022               # 进 HALTED
E_STATE_UNKNOWN = -32023       # 进 HALTED

# ---- 合同常量（§4.4；服务端一处维护，网页按 capabilities.get 的镜像计算置灰）----
JOINT_STEP_MAX_RAD = 0.35      # §13-3：真机手感确认前 0.35 先行
JOINT_INTERVAL_MS_RANGE = (500, 1500)
JOINT_INTERVAL_MS_DEFAULT = 1000
TOOL_STEP_MAX_MM = 6.0
TOOL_MIN_Z_MM = 70.0
STATE_CACHE_MAX_AGE_S = 5.0    # 校验用的读数超过此龄先读一次再判
LEASE_TTL_S = 2.0
TELEMETRY_PERIOD_MS = 500
NAMED_POSES = {}               # §13-2：白名单留空，P1 实测高位观察姿后再加
GRIPPER_COMMANDS = {"open": 1.2, "close": 0.03}  # rad 目标；速度固定 50（§4.3）

CAPABILITIES = {
    "motion": True,
    "contact_approach": False,     # 事故 3 后锁定
    "low_pose_recovery": False,    # 事故 4 后锁定
}

MOTION_JOINTS = ("joint1", "joint2", "joint3", "joint4", "joint5")


class RpcError(Exception):
    """dispatch 可预期失败：携带 JSON-RPC 错误码与 data。"""

    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data

    def payload(self):
        err = {"code": self.code, "message": self.message}
        if self.data is not None:
            err["data"] = self.data
        return err


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(value)


def validate_joint_params(params, cached_joints):
    """motion.joint 校验；返回 (name, rad, interval_ms)。越界抛 -32602。"""
    if not isinstance(params, dict):
        raise RpcError(-32602, "params 必须是对象")
    name = params.get("name")
    if name not in MOTION_JOINTS:
        raise RpcError(-32602, "name 必须是 %s 之一" % (MOTION_JOINTS,))
    rad = params.get("rad")
    if not _finite(rad):
        raise RpcError(-32602, "rad 必须是有限数")
    lo, hi = JOINT_LIMITS[name]
    if not lo - 1e-6 <= rad <= hi + 1e-6:
        raise RpcError(-32602, "rad %.4f 超出 %s 限位 [%.4f, %.4f]" % (rad, name, lo, hi))
    idx = MOTION_JOINTS.index(name)
    if cached_joints is not None and len(cached_joints) > idx:
        current = cached_joints[idx]
        if abs(rad - current) > JOINT_STEP_MAX_RAD + 1e-9:
            raise RpcError(-32602, "单步 |Δ|=%.3f rad 超过 %.2f rad 上限（当前 %.3f）"
                           % (abs(rad - current), JOINT_STEP_MAX_RAD, current))
    interval = params.get("interval_ms", JOINT_INTERVAL_MS_DEFAULT)
    if not isinstance(interval, int) or isinstance(interval, bool) \
            or not JOINT_INTERVAL_MS_RANGE[0] <= interval <= JOINT_INTERVAL_MS_RANGE[1]:
        raise RpcError(-32602, "interval_ms 必须是 [%d, %d] 的整数"
                       % JOINT_INTERVAL_MS_RANGE)
    return name, float(rad), interval


def validate_tool_step_params(params, cached_tool_z):
    """motion.tool_step 校验；返回 (dx, dy, dz)。"""
    if not isinstance(params, dict):
        raise RpcError(-32602, "params 必须是对象")
    delta = tuple(params.get(k) for k in ("dx", "dy", "dz"))
    if not all(_finite(v) for v in delta):
        raise RpcError(-32602, "dx/dy/dz 必须都是有限数")
    norm = math.sqrt(sum(v * v for v in delta))
    if norm <= 0.0 or norm > TOOL_STEP_MAX_MM:
        raise RpcError(-32602, "步长模长 %.3f mm 必须在 (0, %.1f] 内" % (norm, TOOL_STEP_MAX_MM))
    if cached_tool_z is not None and cached_tool_z < TOOL_MIN_Z_MM:
        raise RpcError(-32602, "工具 z=%.1f mm 低于 %.0f mm，笛卡尔微步禁用"
                       % (cached_tool_z, TOOL_MIN_Z_MM))
    return tuple(float(v) for v in delta)


def validate_pose_params(params):
    """motion.pose 校验；返回命名位姿的关节目标列表。"""
    if not isinstance(params, dict):
        raise RpcError(-32602, "params 必须是对象")
    name = params.get("name")
    if name not in NAMED_POSES:
        raise RpcError(-32602, "未知命名位姿 %r；白名单：%s" % (name, sorted(NAMED_POSES)))
    return list(NAMED_POSES[name])


def validate_gripper_params(params):
    """gripper.set 校验；返回 rad 目标。"""
    if not isinstance(params, dict):
        raise RpcError(-32602, "params 必须是对象")
    cmd = params.get("command")
    if cmd not in GRIPPER_COMMANDS:
        raise RpcError(-32602, "command 只接受 open/close")
    return GRIPPER_COMMANDS[cmd]


def validate_pair_params(params):
    if not isinstance(params, dict) or not isinstance(params.get("code"), str):
        raise RpcError(-32602, "params.code 必须是字符串")
    return params["code"]


def capabilities_payload(state, busy, executor_kind):
    return {
        "contract": CONTRACT_VERSION,
        "gateway": {"state": state, "busy": busy, "executor": executor_kind},
        "capabilities": dict(CAPABILITIES),
        "constants": {
            "joint_step_max_rad": JOINT_STEP_MAX_RAD,
            "joint_step_choices_rad": [0.05, 0.10, 0.20, 0.35],
            "joint_interval_ms_range": list(JOINT_INTERVAL_MS_RANGE),
            "joint_interval_ms_default": JOINT_INTERVAL_MS_DEFAULT,
            "tool_step_max_mm": TOOL_STEP_MAX_MM,
            "tool_step_choices_mm": [2, 4, 6],
            "tool_min_z_mm": TOOL_MIN_Z_MM,
            "lease_ttl_s": LEASE_TTL_S,
            "telemetry_period_ms": TELEMETRY_PERIOD_MS,
            "velocity": 50,
            "named_poses": dict(NAMED_POSES),
            "gripper_commands": sorted(GRIPPER_COMMANDS),
            "client_type": CLIENT_TYPE,
        },
        "joint_limits": {k: list(v) for k, v in JOINT_LIMITS.items()},
    }


# 方法表：name -> (needs_lease, allowed_states)；None 表示任意状态。
# 状态在 supervisor 里查询；这里只放合同事实，供测试对照（§4.3）。
METHOD_TABLE = {
    "session.pair": (False, None),
    "session.close": (False, None),
    "capabilities.get": (False, None),
    "lease.acquire": (False, None),
    "lease.heartbeat": (False, None),
    "lease.release": (False, None),
    "state.read": (True, None),
    "robot.prepare": (False, ("UNPREPARED", "READY")),
    "robot.reset": (False, ("HALTED",)),
    "motion.joint": (True, ("READY",)),
    "motion.tool_step": (True, ("READY",)),
    "motion.pose": (True, ("READY",)),
    "gripper.set": (True, ("READY",)),
    "estop": (True, None),
    "estop.reset": (True, ("ESTOPPED",)),
    "journal.tail": (False, None),
}
