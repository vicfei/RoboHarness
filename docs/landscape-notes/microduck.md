# Landscape note: pollen-robotics/microduck

> Snapshot: 2026-11-29. Stars/forks are point-in-time.

## What it is

A **tiny biped robot (~25 cm, 800 g) driven by RL locomotion policies** — the
commercial product of Pollen Robotics (the Reachy company). The repo is "the
duck's brain": ~14154 stars / ~1825 forks within four months of its 2026-07-29
open-sourcing, Apache-2.0, Rust, actively pushed.

- Hardware brain: Rockchip RK3566; a **50 Hz control loop driving 15 servos**
  from ONNX policies; radios, camera, depth sensor, update machinery.
- Behaviors: walk, wheel-mode roll (a *different policy loaded on request*),
  beak pick-up, **self-righting**, sit, kick, quack. Gamepad + NFC-tag mode
  switching; `duckctl` over Bluetooth.
- Policies trained next door in
  [microduck_rl](https://github.com/pollen-robotics/microduck_rl):
  MuJoCo + PPO + domain randomization → ONNX export this repo loads.

## Architecture (the part worth studying)

A constellation of Rust daemons, no framework, one workspace:

| Daemon | Owns |
|---|---|
| `robotd` | **the control loop and the motor bus — exclusively** |
| `updaterd` | signed releases, **health-gated, auto-rollback** ("updates never brick") |
| `autod` | "the duck's own brain" — a **reserved agent slot** |
| `mediad` / `tofd` | WebRTC camera stream / depth sensor |
| `configd` / `btd` / `padd` | identity+WiFi / Bluetooth / gamepad |

All clients — app, console, gamepad, user scripts — speak **one JSON-RPC
contract over Unix sockets**. Two cultural artifacts stand out:

1. `docs/design/` records *why* decisions were made;
2. `docs/project/` records **what has gone wrong and which problems stay
   open** — failure accounting as first-class documentation.

Their `duck-sim` runs the *real daemons* against a MuJoCo body — simulation as
the same code with a different body, not a parallel implementation.

## Why 14k stars in four months

1. Viral demo videos embedded at the top of the README (walk / roll / pick /
   self-right) — again proof that in robotics, **demo footage is the currency**.
2. Complete out-of-box story: commercial hardware + fully open brain + a
   simulator for people who own no duck.
3. Credible origin: Pollen's Reachy lineage buys community trust.
4. A cute product that crosses out of the robotics bubble.

## Relation to this repo

Not a competitor — the **opposite bet, engineered to product grade**:
microduck trains policies (RL sim2real); RoboHarness is zero-training
deterministic primitives + LLM planning. Their `autod` is an agent slot; a
harness driving a microduck someday is not absurd.

## What RoboHarness borrows (tracked in harness-design.md milestones)

1. **`robotd` pattern** — single resident process owns the servo bus; the
   harness negotiates over IPC. Kills concurrent-writer class bugs.
2. **`updaterd` pattern** — deployments become signed, health-gated,
   rollback-capable (today ours are bare rsync pushes).
3. **Sim-as-same-code** — the pybullet twin should run the *same* loop code
   with a different body, retiring the parallel SimExecutor path.
4. **Open-problems page** — promote the incident log into a maintained
   `docs/project/` section (we already have the raw material).
