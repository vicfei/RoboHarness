# Web 试点设计：经网页遥控 CreateBlock（草案 v0.1）

> 状态：**v1.0 定稿** · 2026-12-13 评审通过（win11 窗口：§13 六项全部裁定 + 安卓扩展位两条，见 §4.2 / §5.5 / §13）· P0 开工
> 归属：[M6 的第一切片](harness-design.md)——交付合同、心跳、单飞三件事；不含总线独占与签名更新（§12）。
> 依据：`roboharness/executor/createblock.py`（HEAD fc456bd）、[harness-design.md](harness-design.md)、
> [POSTMORTEM.md](POSTMORTEM.md) 与 2026-12-11 的本机实测。标注"待实测"的数字没有硬件数据支撑。

## 1. 目标与非目标

**试点要证明的四件事**

1. 一个常驻网关进程独占持有 `CreateBlockExecutor`，对外只暴露一份可测的 JSON-RPC 合同。
2. 手机链路按不可靠链路设计：断链、锁屏、切后台的最坏结果是"跑完当前这一步"，不会多走一步。
3. 执行器的每次拒绝和熔断原样上屏并落盘，成为可回看的事故证据。
4. 同一份网页界面不改代码即可驱动假执行器与真执行器。

**非目标**

- 不解锁任何机器人能力：抓取、接触接近、低位恢复保持锁定。
- 不做任务与 LLM 规划：`execute(primitive)`、`scan_for`、`grasp` 不进合同。
- 不做视频流、SO-ARM101、MicroDuck、原生 App。
- 不面向公网。

## 2. 网关必须服从的现状

| # | 事实 | 出处 | 对设计的约束 |
|---|---|---|---|
| 1 | 每次执行器调用都是"上传任务码 → 起新进程 → 初始化 SDK → 动作 → 睡 1 s → 回读"，没有常驻进程 | `createblock.py:71–275`、`282–320` | 一次调用数秒（待实测）。界面是"一步一等"，不是连续遥操作 |
| 2 | `SSHCodeRunner` 固定写 `/tmp/saa_job.py` 再执行 | `createblock.py:298–303` | 并发调用会互相覆盖。网关必须单飞，并在 Nano 侧加锁 |
| 3 | 远端 `timeout 90`，`exec_command` 超时 100 s；`LocalCodeRunner` 超时 90 s | `createblock.py:285`、`302–303`、`319` | 一次卡住的调用最坏阻塞约 100 s，期间无法取消 |
| 4 | `set_gripper` 没有任何校验 | `createblock.py:565–566` | 网关只放行开、合两个值，并给执行器补上限位校验 |
| 5 | `set_joint`、`move_tool_delta`、`move_free_space`、`set_gripper`、`home` 都不检查 `_startup_ok`；只有 `execute()` 会自动 `prepare()` | `createblock.py:398–609` | "先自检后运动"由网关状态机强制 |
| 6 | `home()` 是厂商宏，动作过程不在电流与 FK 监护之内 | `createblock.py:268–270` | 见 §13 待定项 |
| 7 | "运动前被拒"与"运动后没过门"抛的是同一个 `UnsafeStateError` | `createblock.py` 全文 | 网关需要区分拒绝与熔断，否则手滑撞限位就会锁死会话 |
| 8 | 能力矩阵 `motion=True`；`CONTACT_APPROACH_AVAILABLE=False`、`LOW_POSE_RECOVERY_AVAILABLE=False` | `backends.py`、`createblock.py:40`、`45` | 合同只暴露自由空间能力 |
| 9 | WSL 到局域网被拦（2026-11-08 实测，12-11 复测一致）；真机链路历来走 Windows 侧 Miniconda | [接入日志](createblock-integration-log-zh.md) §3 | P1 的网关跑在 Windows Python 上 |
| 10 | `types.py:60` 是运行时求值的联合类型，要求 Python ≥ 3.10；Nano 是 Ubuntu 20.04 | `types.py:60` | P2 之前要改这一行 |
| 11 | `FFmpegDeviceSource.read()` 每读一帧都起一个 ffmpeg 进程 | `framesource.py:49–59` | 不适合做视频流，只适合按需快照 |
| 12 | 测试数 83/83 写在 README 两处和两张首页图里 | `README.md:23`、`157` | 新增测试后要联动重生成 |

## 3. 架构

```
浏览器（桌面 / 手机）                     网关进程（唯一持有执行器）            Nano
┌──────────────────┐   HTTP POST /rpc   ┌──────────────────────────┐          ┌─────────────┐
│ 页面 + rpc.js    │ ─────────────────▶ │ HTTP 层（线程化）          │          │ 任务码子进程 │
│  状态 / 控制 /急停│ ◀───────────────── │   ├ 会话与配对             │  SSH     │  ↓          │
│                  │   SSE  /events     │   ├ 静态文件               │ ──────▶  │ SDK → UART  │
│ EventSource      │ ◀───────────────── │ 监督层                    │          │  └ 6×舵机    │
│  遥测 / 状态 /事件│                    │   ├ 状态机   ├ 租约        │ ◀──────  │             │
└──────────────────┘                    │   ├ 单飞工作线程 ├ 日志    │  STATE   └─────────────┘
                                        │ 执行器 CreateBlockExecutor │          ┌─────────────┐
                                        │   （调用方式不变）          │          │ flock 互斥锁 │
                                        └──────────────────────────┘          └─────────────┘
```

监督层是唯一调用执行器的地方。执行器本身的安全门（限位、6 mm 微步、z 分层、电流门、跟踪门）原样生效，网关不复制也不绕过。

**三种部署形态**

| 形态 | 网关跑在 | 执行器通道 | 访问路径 | 用在哪 |
|---|---|---|---|---|
| A | WSL | 假执行器 | 无网络 | P0 开发与 CI |
| B | Windows Python（Miniconda） | `SSHCodeRunner` | 桌面浏览器走 localhost；手机走笔记本的局域网地址；笔记本 SSH 到 Nano | P1 真机 |
| C | Nano | `LocalCodeRunner` | 手机直连 Nano 的 Wi-Fi | P2 |

形态 B 下，Windows Python 经 `\\wsl.localhost\Ubuntu\home\chenfei\roboharness` 直接导入 WSL 里的仓，不需要第二份检出。

## 4. 合同

传输只用 Python 标准库：请求走 HTTP POST，通知走 Server-Sent Events。选它而不选 WebSocket，是因为指令本身是离散且同步的，POST 的延迟足够，而且 curl 就能测、端口转发也简单。

### 4.1 端点

| 端点 | 作用 | 鉴权 |
|---|---|---|
| `POST /rpc` | JSON-RPC 2.0 请求与响应 | 会话 cookie，外加同源校验 |
| `GET /events` | SSE：`telemetry`、`status`、`event` 三类通知 | 会话 cookie |
| `GET /` 及静态文件 | 网页客户端 | 无 |
| `GET /healthz` | 网关状态与执行器类型，不碰机器人 | 无 |

所有请求与响应带 `"jsonrpc": "2.0"`；合同版本 `"contract": "roboharness.web/1"` 由 `capabilities.get` 返回。

### 4.2 会话与配对

- 网关启动时生成一个 6 位配对码，打印在终端并写入日志目录。默认只监听 `127.0.0.1`；要给手机用必须显式 `--bind 0.0.0.0`。
- `session.pair {code}` 通过后下发 cookie `rh_session`（HttpOnly、SameSite=Strict）。
- 同一来源地址每分钟最多 5 次配对失败，之后锁 60 s。
- `POST /rpc` 必须带自定义头 `X-RoboHarness-Client: web`，且 `Origin` 与 `Host` 同源，否则 403。自定义头会迫使跨站请求先过预检，用来挡住其他网页驱动本机网关。
- **客户端类型是有意收窄的（2026-12-13 评审补充）**：`roboharness.web/1` 只定义 `web` 一种客户端（cookie + 同源校验）。为未来原生客户端预留扩展位：日后可新增 `X-RoboHarness-Client: android` 之类的类型改走 token 配对（无 `Origin` 头、无 cookie），本试点不实现。冻结的是合同语义，不是这个枚举。
- 配对码与 cookie 不写进日志。

### 4.3 方法

"租约"列指调用时必须持有未过期的租约。

| 方法 | 租约 | 允许的状态 | 执行器调用 | 说明 |
|---|---|---|---|---|
| `session.pair` `session.close` | 否 | 任意 | 无 | 配对与注销 |
| `capabilities.get` | 否 | 任意 | 无 | 能力矩阵、合同版本、网关状态、各常量、命名位姿清单 |
| `lease.acquire` `lease.heartbeat` `lease.release` | 否 | 任意 | 无 | 租约，见 §5.2 |
| `state.read` | 是 | 任意 | `read_state` | 强制读一次新状态 |
| `robot.prepare` | 是 | UNPREPARED、READY | `prepare` | 开工自检；通过进 READY |
| `robot.reset` | 是 | HALTED | `startup_check` | 清除软件熔断 |
| `motion.joint` | 是 | READY | `set_joint` | 单关节走一步 |
| `motion.tool_step` | 是 | READY | `move_tool_delta` | 笛卡尔微步 |
| `motion.pose` | 是 | READY | `move_free_space` | 走到服务端白名单里的命名位姿 |
| `gripper.set` | 是 | READY | `set_gripper` | 只有 `open` 与 `close` |
| `estop` | 是 | 任意 | 无 | 操作者锁存 |
| `estop.reset` | 是 | ESTOPPED | 无 | 解锁后回到 UNPREPARED，须重新自检 |
| `journal.tail` | 否 | 任意 | 无 | 最近 N 条日志 |

**明确不进合同的操作**

| 操作 | 原因 |
|---|---|
| `move_contact_delta`、`move_contact_approach`、`recover_low_pose` | 能力锁定（事故 3、事故 4） |
| 卸力、阻尼、`set_damping_store` | 卸力收纳曾导致塌臂 |
| 任意关节目标列表 | 只接受白名单位姿，大范围转场必须走有全程监护的 `move_free_space` |
| 任意夹爪角度、任意速度 | 见 §2 第 4 条；速度固定为已验证的 50 |
| `execute()` 与全部任务原语 | 本试点不含任务 |
| `home()` | 待定，见 §13 |

### 4.4 服务端校验（先于执行器，超界直接回 `-32602`）

| 方法 | 规则 |
|---|---|
| `motion.joint` | `name` 为 `joint1` 到 `joint5`；`rad` 有限且在 `JOINT_LIMITS` 内；与最近一次读数的差的绝对值不超过 `0.35` rad；`interval_ms` 在 500 到 1500 之间，默认 1000 |
| `motion.tool_step` | `dx`、`dy`、`dz` 有限；模长在 (0, 6] mm；最近一次读数里工具 z 不低于 70 mm |
| `motion.pose` | `name` 在白名单内 |
| `gripper.set` | 只接受 `"open"` 或 `"close"` |

执行器自己还会再查一遍。校验用的状态如果超过 5 s 没更新，先读一次再判。

`0.35` rad 这个上限与已验证的抬起动作 `LIFT_J2_DELTA` 同量级（0.35 rad，1200 ms）。已验证流程里也有更大的单关节转场，所以它是偏保守的取值；数值待真机手感确认（§13）。

### 4.5 通知

`telemetry` 是网关缓存的最近一次读数，每 500 ms 推一次，带 `age_ms` 与 `busy`：

```json
{"seq": 41, "age_ms": 320, "busy": false,
 "joints": {"joint1": 0.0, "joint2": -1.2, "joint3": 0.8, "joint4": 1.1, "joint5": 0.0, "left_gripper_joint": 0.03},
 "currents_a": {"2": 0.02, "3": 0.03, "5": 0.0},
 "max_currents_a": {"1": 0.31, "2": 0.42}, "motion_current_ok": true,
 "tool": {"x": 252.1, "y": -3.4, "z": 186.2, "pitch": 0.0, "roll": 0.0},
 "grip_angle_rad": 0.03, "held": false}
```

`status` 是状态机与租约的当前值。`event` 是拒绝、熔断、状态迁移和提示。电流只有 2、3、5 号舵机，这是执行器回读的范围。

### 4.6 错误码

| 码 | 名称 | 含义 |
|---|---|---|
| −32700 到 −32603 | JSON-RPC 标准码 | 解析、请求、方法、参数、内部错误 |
| −32001 | `UNAUTHORIZED` | 没有有效会话（HTTP 401） |
| −32000 | `PAIR_FAILED` | 配对码错误或来源被限速锁定（P0 实施补充；与 −32001 分开，避免误触发客户端的会话失效处理） |
| −32002 | `FORBIDDEN_ORIGIN` | 来源校验不过（HTTP 403） |
| −32010 | `LEASE_BUSY` | 租约被别人持有 |
| −32011 | `NO_LEASE` | 没有租约或租约已过期 |
| −32012 | `NOT_READY` | 状态不允许，`data.state` 给出当前状态 |
| −32013 | `BUSY` | 已有一条指令在执行，不排队 |
| −32014 | `ARM_BUSY` | Nano 上的互斥锁被别的进程持有 |
| −32021 | `PRECHECK_REFUSED` | 没有发出运动就被拒；`data.reason` 是执行器原话 |
| −32022 | `FUSED` | 发出了运动但没过门；进入 HALTED |
| −32023 | `STATE_UNKNOWN` | 超时或读数解析失败；进入 HALTED |

## 5. 安全模型

### 5.1 状态机

| 当前状态 | 触发 | 结果 |
|---|---|---|
| UNPREPARED | `robot.prepare` 通过 | READY |
| UNPREPARED | `robot.prepare` 被拒 | 不变，原因上屏 |
| READY | 运动类指令开始执行 | BUSY |
| BUSY | 执行器正常返回 | READY |
| BUSY | 运动前校验被拒 | READY，原因上屏 |
| BUSY | 熔断，或状态未知 | HALTED |
| HALTED | `robot.reset` 通过 | READY |
| HALTED | `robot.reset` 被拒 | 不变 |
| 任意 | `estop` | ESTOPPED |
| ESTOPPED | `estop.reset` | UNPREPARED |
| 任意 | 新读数里 2 或 3 号舵机电流超过 1.2 A | HALTED |

网关启动后一律是 UNPREPARED，上电不动作；`robot.prepare` 必须由操作者显式触发。

**拒绝不等于熔断。** 撞限位、低于 70 mm 时点笛卡尔步，这类请求没有发出运动，应该只是失败并说明原因。为了把它们和真正的熔断分开，执行器需要补一个子类（§5.4 第 3 项）。

**熔断之后不自动重试。** 清除熔断必须由操作者显式操作，所以每次失败之后最多只会再试一步。熔断原因是运动电流门未过时，界面附带提示：再次失败就需要断电重启并人工安置到安全姿态（事故 3 的处置）。

**在飞的指令不会被中断。** 执行器的调用是阻塞的，网关取消不了。但每个远端任务自身有界：单关节不超过 `interval_ms`（上限 1.5 s），笛卡尔步是 1.2 s，自由空间转场不超过 3 s。所以断链之后机械臂最多再运动约 3 s 就停。

### 5.2 租约与心跳

- 同一时刻只有一个控制者。`lease.acquire` 成功后得到 2.0 s 的租约，`lease.heartbeat` 每 500 ms 续一次。
- 心跳停了（切后台、锁屏、断 Wi-Fi），租约到期，所有运动类方法回 `NO_LEASE`。
- 租约不改变机器人状态。新控制者接管后看到的是真实状态，运动前仍需自己续上心跳。
- 页面隐藏时浏览器主动停发心跳。一个在后台的标签页不持有租约，这是有意的。

### 5.3 单飞

监督层只有一个工作线程，运动队列深度为 1。已有指令在执行时再来一条，直接回 `BUSY`。遥测读取只在空闲时进行。

### 5.4 执行器侧的最小改动

这四项都会动到安全代码或运行环境，请重点评审。

1. **任务码文件唯一化，加 Nano 侧互斥锁。** 上传到 `/tmp/rh_job_<id>.py`，远端命令包在 `flock -E 71 -w 5 -x /tmp/rh_arm.lock` 里，跑完删除。退出码 71 表示别的进程正在用臂，网关回 `ARM_BUSY`，不改状态。它挡住的是"网页在动臂的同时，另一个脚本也在动臂"。
2. **`set_gripper` 补限位校验**，用 `JOINT_LIMITS["left_gripper_joint"]`。
3. **新增 `PrecheckRefused(UnsafeStateError)`**，把"发出运动之前"的拒绝改成抛它。它是子类，现有测试不受影响。分类如下：

   | 位置 | 情形 | 分类 |
   |---|---|---|
   | `set_joint` | 目标超限位 | 拒绝 |
   | `set_joint` | 跟踪失败、运动电流门未过 | 熔断 |
   | `move_tool_delta` | 请求超过 6 mm、起点低于 70 mm、缺起点位姿 | 拒绝 |
   | `move_tool_delta` | 运动后电流门未过、缺终点位姿、`validate_cartesian_step` 各项 | 熔断 |
   | `move_free_space` | 参数越界、起点低于 clearance | 拒绝 |
   | `move_free_space` | 运动后电流门、高度门、跟踪 | 熔断 |
   | `prepare`、`startup_check` | 趴伏、关节越界、读数不全 | 拒绝 |
   | `parse_state` | 没有 STATE 行（含远端过流、SSH 失败） | 熔断，状态未知 |
   | `check_currents` | 电流尖峰 | 熔断 |

4. **P2 的前置：`types.py:60` 改成 `typing.Union`。** 2026-12-11 的静态筛查里，这是包内唯一一处 3.8 跑不了的写法：扫到的 23 个 `|` 里，2 个来自这一行的嵌套，2 个是整数位运算，其余都是注解，而各模块已有 `from __future__ import annotations`。筛查只看语法，真正的证明是在 Nano 上导入一次。

直接方法不检查 `_startup_ok` 这一点保持原样，由网关状态机补偿；要不要下沉到执行器，留到试点之后再定，因为那会改动现有测试的前提。

### 5.5 网络与访问

- 形态 B：手机访问需要在 Windows 上放行一个入站端口，限定本地子网。
- 形态 C：Nano 目前是出厂 SSH 密码，开放局域网服务之前必须先改。
- 全程是不加密的 HTTP，只适用于可信局域网。令牌与 cookie 在链路上可被嗅听，这是试点的已知取舍。
- Android 9+ 默认禁止明文 HTTP（2026-12-13 评审补充）：未来原生客户端需要 `networkSecurityConfig` 放行局域网地址；网页端不受影响。

### 5.6 风险与对策

| 风险 | 对策 |
|---|---|
| 一次调用要几秒，操作者以为没响应而连点 | 单飞加 `BUSY`；指令执行期间锁住全部运动按钮并显示忙碌（§5.3、§6） |
| 网页和别的脚本同时动臂 | 任务码文件唯一化加 Nano 侧 `flock`；约定同一时间只跑一个网关（§5.4） |
| 手滑撞限位被当成熔断，会话被锁死 | `PrecheckRefused` 区分拒绝与熔断（§5.4） |
| 断链、锁屏、切后台 | 每条指令自身有界；租约 2 s 过期；长按松手即停（§5.1、§5.2） |
| 执行器调用卡住 | 最坏阻塞约 100 s，之后进 HALTED，需要人工复位（§2） |
| 驱动保护锁死 | 熔断后不自动重试；界面提示断电重启并人工安置（§5.1） |
| 局域网上明文传输，Nano 是出厂密码 | 配对码加限速；先改密码；不映射到公网（§5.5） |
| Nano 的 Python 版本没有实测 | P2 开始先实测，必要时改 `types.py` 一行（§5.4） |
| 新增测试后忘了同步 README 和图片 | 列为 P0 退出条件（§11） |
| 范围蔓延到任务、视频、其它机器人 | 非目标清单；P3 之外的需求另立文档（§1） |

## 6. 遥测与延迟

- 每次读状态也是一次完整的远端任务。形态 B 下预计刷新率只有零点几赫兹（待实测，P1 第一项任务就是把它量出来）。
- 指令的响应自带最新状态，所以操作后的画面是新鲜的；两次指令之间的遥测只用来表示"还连着"。
- 界面永远显示 `age_ms`。指令执行期间显示忙碌，读数标灰。
- 要让刷新率上去，得把执行器改成 Nano 上的常驻进程，那是 M6 的其余部分，不在本试点。

## 7. 日志

- 每次网关运行写一个 JSONL 文件，默认在 `~/roboharness-runs/`。Windows 形态下 `~` 解析到 `C:\Users\<用户>\roboharness-runs\`，pairing-code.txt 同目录（win11 12-13 实测；P1 启动说明须写明此路径差异）。
- 三类记录：每个 RPC（方法、结果码、耗时、执行后的状态）、每次状态迁移（起止与原因）、每次新读数。
- 拒绝与熔断记录执行器原话。配对码与 cookie 不落盘。

## 8. 网页客户端

不引入构建步骤：原生 ES 模块加一个无依赖的 `rpc.js`。

| 区块 | 内容 |
|---|---|
| 顶栏 | 连接状态、状态机标签、租约状态、读数年龄；急停按钮固定可见 |
| 关节 | 5 行，每行是角度、限位条、减号与加号。步长可选 0.05、0.10、0.20、0.35 rad |
| 工具 | x、y、z 读数，六个方向的步进按钮，步长可选 2、4、6 mm |
| 夹爪 | 开、合 |
| 位姿 | 白名单位姿按钮，长按 1 s 确认 |
| 安全 | 自检、清除熔断、解除急停；最近一次拒绝或熔断的原话 |
| 能力 | 能力矩阵，锁定的项置灰并写明原因 |
| 事件 | 最近 200 条 |

**交互规则**

- 按一下走一步。长按是"上一步成功后才发下一步"，松手、`pointercancel`、窗口失焦、页面隐藏都立即停发。
- 客户端不自动重试任何运动类请求。
- 所有运动按钮只有在 READY 且租约有效时可用。置灰原因由客户端按 `capabilities.get` 下发的常量计算，常量只在服务端一处维护。
- 手机上按钮不小于 48 px，可选在控制期间申请屏幕常亮。

## 9. 代码落位与依赖

```
roboharness/gateway/__main__.py     python -m roboharness.gateway
roboharness/gateway/server.py       HTTP、SSE、静态文件
roboharness/gateway/session.py      配对、cookie、限速
roboharness/gateway/lease.py        租约
roboharness/gateway/supervisor.py   状态机与单飞工作线程
roboharness/gateway/contract.py     方法表、校验、错误码
roboharness/gateway/journal.py      JSONL
roboharness/gateway/fake.py         假执行器，P0 用
roboharness/web/static/             index.html、app.js、rpc.js、style.css、manifest.json
tests/test_gateway_*.py
```

- 网关核心只依赖标准库，`paramiko` 仍像现在一样在用到时才导入。网关不导入 `roboharness.primitives`，因为它会带进 cv2。
- 代码要保持 3.8 可写法的兼容，因为形态 C 跑在 Nano 上。
- 启动示例：

```bash
# 形态 A：WSL 里对着假执行器开发
uv run --no-project python -m roboharness.gateway --executor fake
# 形态 B：Windows PowerShell，用 Miniconda 的 python，真机
$env:PYTHONPATH = '\\wsl.localhost\Ubuntu\home\chenfei\roboharness'
python -m roboharness.gateway --executor ssh --bind 0.0.0.0 --ssh-host <Nano 地址> --ssh-key <密钥路径>
```

形态 B 需要 Nano 的私钥在 Windows 侧有一份稳定副本。之前放在 `Temp` 下的那份已经不在了，目前只在 WSL 的 `~/.ssh/arm_nano`。

## 10. 分阶段计划与验收

**P0 离线（不碰硬件）**

交付：网关、假执行器、网页、单元测试。网关须能在 **Windows Python** 下以 `--executor fake --bind 0.0.0.0` 启动（经 `\\wsl.localhost\Ubuntu\home\chenfei` 导入仓）——win11 安卓线阶段 3 的手机将连同一 WiFi 打这个假执行器做联网练习；WSL 内仍按 §9 示例跑本地开发。
退出条件：`python -m unittest discover -s tests` 全绿；桌面浏览器对假执行器走通全部界面；合同冻结为 `roboharness.web/1`。

**P1 真机（桌面浏览器 → Windows 网关 → SSH → Nano）**

前置：Nano 在线并可达；私钥就位（WSL `~/.ssh/arm_nano` → Windows 侧稳定副本，win11 节点执行）；Windows 防火墙入站规则放行网关端口并限定本地子网（win11 节点执行，P1 启动时对齐）；工作区内无障碍物；手放在电源开关上。
交付：§5.4 的前三项改动；形态 B 的启动说明。
逐条验收：

| 编号 | 场景 | 通过标准 |
|---|---|---|
| A1 | 连接 | 看到能力矩阵与带年龄的读数；实测并记录一次读状态的耗时 |
| A2 | 未自检就发运动 | 回 `NOT_READY`，臂不动 |
| A3 | 自检 | 合法姿态下通过，进 READY |
| A4 | 关节走一步 | 返回状态与回读一致，耗时在预期内 |
| A5 | 笛卡尔步 | 一步不超过 6 mm；z 低于 70 mm 时按钮置灰并给出原因 |
| A6 | 撞限位 | 回 `PRECHECK_REFUSED`，臂不动，状态仍是 READY |
| A7 | 开第二个标签页 | 回 `LEASE_BUSY` |
| A8 | 指令执行中关掉页面或断开 Wi-Fi | 臂最多跑完在飞的那一步；2 s 内租约过期；新页面可接管；日志完整 |
| A9 | 另开一个脚本同时动臂 | 其中一方回 `ARM_BUSY`，没有并发写任务码 |
| A10 | 急停 | 之后所有运动被拒；解除后必须重新自检 |

熔断路径只在假执行器上验证，真机验收不制造熔断。

**P2 上 Nano（手机经局域网直连）**

前置：在 Nano 上确认 `python3 --version`；改掉出厂 SSH 密码。
交付：§5.4 第 4 项；systemd 单元（`Restart=on-failure`，启动后停在 UNPREPARED）；配对码经 `journalctl` 查看。
退出条件：手机浏览器重复 A1 到 A10；重启 Nano 后服务自己起来且臂不动。

**P3 可选**

按需快照（形态 B，摄像头在笔记本上）；PWA 安装与屏幕常亮；扩充命名位姿；决定是否开放 `home()`。

## 11. 测试计划

沿用现有离线套件的跑法，假执行器照 `tests/test_createblock_m1.py` 里 `FakeRunner` 的做法。

| 范围 | 覆盖点 |
|---|---|
| 合同 | 未知方法、参数越界各回正确的码；通知的字段齐全 |
| 状态机 | 未自检发运动被拒；熔断后必须 `robot.reset`；急停锁存与解除 |
| 拒绝与熔断 | `PrecheckRefused` 不改状态；其余 `UnsafeStateError` 进 HALTED |
| 租约 | 第二个会话回 `LEASE_BUSY`；不续租则过期；续租延长 |
| 单飞 | 两个线程同时发运动，一成一回 `BUSY` |
| 执行器改动 | 互斥锁命令串正确；`set_gripper` 越界被拒；退出码 71 映射为 `ARM_BUSY` |
| HTTP | 无会话 401；来源不符 403；SSE 格式；cookie 标志 |
| 日志 | 每个 RPC 都有记录；日志里搜不到配对码 |

联动：新增测试后，README 两处的 83/83、架构图和首页横幅都要同步重生成，这一步算作 P0 的退出条件。CI 矩阵建议加 3.8，跑在 ubuntu-22.04 上。

## 12. 与 M6、M7、M8 的关系

- **M6**：本试点交付 M6 的合同、心跳和单飞。没有交付的部分是总线独占——执行器仍然靠逐次起子进程访问 UART，互斥靠 `flock` 而不是进程常驻。那部分保持原计划。
- **M7**：P2 的 systemd 单元是最简形态，没有签名、版本和回滚。
- **M8**：假执行器不是 PyBullet 替身。让替身实现同一份合同是自然的下一步，但不在试点内。

## 13. 裁定记录（2026-12-13 评审通过，win11 窗口）

| # | 问题 | 裁定 |
|---|---|---|
| 1 | `home()` 是否进 P1 | **不进**；回家用 `motion.pose` 配实测过的白名单位姿 |
| 2 | 命名位姿白名单初值 | **留空**；P1 真机确认一个高位观察姿后再加（候选来源 `SCAN_LADDER`） |
| 3 | 关节单步上限 | **0.35 rad 先行**；真机手感确认后只改服务端常量 |
| 4 | 视频是否进试点 | **不进**；P3 只做按需快照 |
| 5 | 形态 B 宿主 | **Windows Python**；不给 WSL 开 mirrored 网络，不改整机网络行为 |
| 6 | 文档语言与位置 | **中文、`-zh` 后缀、`docs/` 维持**；落地后在 `harness-design.md` 的 M6 条目和 README 的 Docs 列表补英文指引 |

评审同时补入两条安卓扩展位：§4.2 的客户端类型枚举预留（`android` 走 token 配对，本试点不实现）与 §5.5 的 Android 明文 HTTP 说明。安卓线（win11 节点）承诺：不自动重试运动请求；onPause 即停心跳（丢租约是有意行为）；运动指令永不进后台/定时任务。
