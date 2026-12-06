# Landscape & positioning (GitHub snapshot: 2026-12-07)

This repo is **not** the benchmark project
[BinceQu/RoboHarness](https://github.com/BinceQu/RoboHarness). The names collide;
the bets are related but the deployment surface is different. This page keeps the
comparison factual and cites what each public README actually claims.

## Where this repo sits

**Incident-hardened harness for $200-class 5-DOF bus-servo arms.**

- Real CreateBlock arm: 5 DOF + gripper, CLB-S325 bus servos, 4 GB Jetson Nano.
- Zero training, zero demonstrations: deterministic primitives + three-state vision.
- The safety executor is the product: current/angle/FK gates, cancellation, no-op
  handling, task fuses, and post-incident lockouts.
- Honest failure accounting: the 2026-11-15 plug task found a missing jaw-contact
  model, so contact primitives are disabled rather than advertised as working.

The neighboring projects below are stronger at benchmarks, model serving, and
multi-embodiment breadth. NI-RUA (added 2026-12-07) also runs a cheap bus-servo
arm behind safety guards, so the claim is no longer that nobody does cheap
hardware with guards. What stays this repo's own: the executor is the
authority — deterministic self-healing and a three-state verifier rather than
advice to the agent — it depends neither on which host is attached nor on a
person at the power switch, and it stays resident on a 4 GB Jetson.

## Snapshot used for this page

| Repository | Stars | Last push (UTC) |
|---|---:|---|
| [BinceQu/RoboHarness](https://github.com/BinceQu/RoboHarness) | 558 | 2026-12-02 |
| [showlab/Show-Harness](https://github.com/showlab/Show-Harness) | 662 | 2026-11-23 |
| [Open-RUA/uni-robot-agent](https://github.com/Open-RUA/uni-robot-agent) | 610 | 2026-12-06 |
| [HexaFuture/HexaShell](https://github.com/HexaFuture/HexaShell) | 436 | 2026-12-04 |
| [robot-agent-exploration/rax](https://github.com/robot-agent-exploration/rax) | 404 | 2026-10-24 |
| [autonomous-ai/openharness](https://github.com/autonomous-ai/openharness) | 1,572 | 2026-12-06 |
| [TheRobotStudio/SO-ARM100](https://github.com/TheRobotStudio/SO-ARM100) | 8,334 | 2026-11-20 |
| [huggingface/lerobot](https://github.com/huggingface/lerobot) | 29,261 | 2026-12-06 |
| [NerveInt/NI-RUA](https://github.com/NerveInt/NI-RUA) | 7 | 2026-12-05 |

Numbers move; the qualitative comparison below is the durable part.

## Closest neighbors

| Project | Public focus (from README) | Relationship to this repo |
|---|---|---|
| [BinceQu/RoboHarness](https://github.com/BinceQu/RoboHarness) | LLM control panel using visual clicks, keypoint tracking, geometric constraints; BEHAVIOR / RoboDojo evaluation; R1 Pro and ARX X5 workspaces; GPU-class validation host | Same "harness beats VLA" thesis, benchmark/agent-tool orientation. This repo is the cheap-real-hardware executor complement, not a reproduction. |
| [showlab/Show-Harness](https://github.com/showlab/Show-Harness) | Compact semantic action units for a VLM; deterministic embodiment interpreters; Franka, AgileX Piper, Isaac Lab, LIBERO; optional small-VLM fine-tuning | Useful vocabulary layer. It still assumes capable arms; this repo supplies cheap-bus-servo reality and safety accounting. |
| [Open-RUA/uni-robot-agent](https://github.com/Open-RUA/uni-robot-agent) | Unified robot-use agent harness with Codex/Claude runtimes, actor backends, R1Pro/G1/Go2/ARX ONE integrations | Architecture reference for runtime/tool separation. This repo deliberately stays tiny and resident on a 4 GB Nano. |
| [HexaFuture/HexaShell](https://github.com/HexaFuture/HexaShell) | Task-agnostic 14-tool harness; SAM 3 + geometry; four simulation benchmarks and real dual-arm results | Strong general-tool benchmark competitor. This repo is not chasing benchmark breadth; it hardens one affordable arm end to end. |
| [robot-agent-exploration/rax](https://github.com/robot-agent-exploration/rax) | Online exploration for robot agents; branch-per-environment harnesses and released real-robot session logs | Useful evidence/logging model. Its real hardware is Franka/RB-Y1 class, not $200 bus servos. |
| [autonomous-ai/openharness](https://github.com/autonomous-ai/openharness) | General coding-agent command center spanning CAD, circuits, robots, games, music | Adjacent infrastructure, not a robot manipulation harness. |
| [NerveInt/NI-RUA](https://github.com/NerveInt/NI-RUA) | Coding agents (Codex / Claude Code / OpenCode) operating a real SO-101 over MCP: preview-then-execute batch actions, 20 Hz motion guards, S0–S6 calibration wizard; ARX X5 and Franka simulation backends | Closest public overlap with the planned SO-100/101 motion backend — it already runs the same servo bus. Opposite philosophy (fat agent, thin harness; software-only E-STOP, no heartbeat). This repo keeps the executor authority. See [landscape-notes/ni-rua.md](landscape-notes/ni-rua.md). |

## Low-cost-arm ecosystem

| Project | Role here |
|---|---|
| [TheRobotStudio/SO-ARM100](https://github.com/TheRobotStudio/SO-ARM100) | Hardware standard for SO-100/101/102; target second backend. |
| [huggingface/lerobot](https://github.com/huggingface/lerobot) | Data/imitation/VLA ecosystem and SO-100/101 bus support; source of the state adapter contract. |
| [AlexanderKoch-Koch/low_cost_robot](https://github.com/AlexanderKoch-Koch/low_cost_robot) | Ancestral low-cost arm project; useful hardware precedent. |
| [IliaLarchenko/robot_MCP](https://github.com/IliaLarchenko/robot_MCP) | SO-ARM100 MCP server; possible remote-interface inspiration. |
| [NerveInt/NI-RUA](https://github.com/NerveInt/NI-RUA) | Harness already operating a real SO-101; source of the ported STS3215 status-block read and of the adopted calibration gate thresholds. |

## Deliberate non-goals

- No claim of BEHAVIOR/RoboDojo/LIBERO leaderboard parity.
- No trained policy, demonstration corpus, or VLA baseline in this repo.
- No multi-arm benchmark fleet. The near-term goal is two honest backends:
  CreateBlock (active) and SO-100/101 (state-read adapter first, motion locked).

## Interop path

1. Keep the local deterministic primitive API stable.
2. Map Show-Harness-style semantic action units onto `scan/center/grasp/release`.
3. Expose BinceQu-RoboHarness-style visual keypoints as an optional planner input,
   while this executor remains the safety authority.
4. Use LeRobot's SO-100/101 bus semantics for the second hardware backend, but do
   not enable motion until current telemetry, FK clearance, and jaw-contact gates
   exist for that embodiment. The telemetry read path landed on 2026-12-07
   (offline tested, not yet read on our unit); the other two gates and the
   thresholds that define all three are in [harness-design.md](harness-design.md)
   under M1.5 and M1.6.
