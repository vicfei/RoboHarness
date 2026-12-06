# Landscape note: NerveInt/NI-RUA

> Snapshot: 2026-12-07 (7 stars, published 2026-11-25, MIT). Read from a local
> clone; nothing of theirs was executed and none of their task numbers was
> reproduced.

## What it is

**A harness that lets coding agents operate a real SO-101.** Codex, Claude Code
or OpenCode drive the arm through an MCP plugin; the agent observes cameras and
joint state, plans, and calls one motion tool; the harness owns execution.

- Origin: a RoboDojo research harness for the dual-arm ARX X5 (design baseline
  dated 2026-09-30), released to the public in one 440k-line commit and
  re-aimed at SO-101 on release. Two contributors; 108 commits in its first
  12 days.
- Surface: `robot_action` with preview as the default mode — cost, trajectory
  and overlays first, then `execute` of the cached plan with no silent
  replanning. Stages are `move` / `gripper` / `observe` / `look_at`, up to 32
  per batch. Around it: a web console (Stop / Hold / E-STOP), an S0–S6
  calibration wizard, replay, and an experiment library.
- Execution: a separate worker process over the LeRobot 0.6.1 Feetech bus at a
  20 Hz command rate, with joint-tracking, stall-window, TCP-divergence and
  jaw-aperture guards.
- Philosophy — the opposite of this repo's: **fat agent, thin harness**. Tools
  return measured facts only; there are no primitives, no hidden retries and no
  automatic recovery. Supervision counts "I cannot continue" answers and offers
  prose advice, and says of itself that it adds "no action, approval gate or
  completion rule".

The two repos agree on the basics either way: the harness owns the physical
boundary, commanded targets never pass for measured receipts, and self-reported
success is never scored.

## Evidence, in three layers

| Layer | What exists | Weight |
|---|---|---|
| Real-arm measurements in the repo | Dated and specific: wrist intrinsics 0.24 px, hand-eye 3.1 mm RMS; empty-close aperture 4.731 mm, full open 136.1 mm; TCP running 10–23 mm below the commanded path in transit; gripper servo at 46 °C after ~10 carry cycles; 0.08 rad hold squeeze holding a 29 mm cube at ~20 % load (240 mA peak, against 806 mA without it) | High — these read like a lab notebook |
| Task success rates in the repo | None. `benchmarks/` holds two frozen protocols (50 and 630 ARX X5 simulation cases) with no results; the 5,460 CPU tests use fake servos and the only CI workflow does not run them | — |
| Task success rates on their blog | 76.2 % vs 22.5 % with and without the harness choosing poses; 58.6 → 73.8 % across three models on a 210-episode suite; five models stacking towers for $0.16–0.83 a run | Low to medium — one run per model in the tower table, simulator or real arm unstated for the suite, nothing reproducible from the repo |

Cite their numbers as blog claims.

## Safety model, checked in source

- **E-STOP is software**: close admission, hold the measured pose, interrupt the
  agent. It cuts no power. The hardware stop is the operator's own 12 V switch.
- **No heartbeat.** The worker holds position when its owner's pipe closes, but
  an owner that hangs with the pipe open is caught by nothing.
- **Esc in the agent does not stop the arm** — stated in their README; the call
  is only marked abandoned.
- The console's Stop queues behind a running `go_home` or calibration step.
- The OS sandbox defaults to off in code while one doc says it is on; the
  installer pre-authorizes all of its MCP tools in Claude Code unless told not
  to.
- On the CPU-only path there is no collision check before motion.

## Relation to this repo

The closest public overlap with the planned SO-100/101 motion backend: it
already runs the same servo bus. It does not cover what this repo is for. Its
safety rests on a person at the power switch and on an external API model; this
repo's executor is the authority — deterministic self-healing, a three-state
verifier, safety that does not depend on which host is attached, and a harness
that stays resident on a 4 GB Jetson.

AgenticRobot (formerly RobotAgent), this repo's ancestor, aimed at the same
"agent operates SO-101" niche. As of 2026-12-07 it is kept as a reference
implementation for the SO-101 backend rather than a separate product.

## What RoboHarness borrows (tracked in harness-design.md)

1. **STS3215 status block** — registers 60..70 read as one 11-byte block,
   giving load, voltage, temperature and current per joint. Landed in
   `roboharness/executor/sts3215.py` and wired into `SOArmExecutor`; offline
   tested, not yet read on our unit.
2. **Read-only power-on check** — read, evaluate, and refuse to start rather
   than fall back. Only the voltage and temperature checks are ported; the
   rest need LeRobot bus internals.
3. **Calibration acceptance thresholds** — adopted as the M1.6 gate spec:
   intrinsics ≤ 1.0 px, hand-eye ≤ 5 mm / 0.02 rad, table-height error ≤ 3 mm,
   joint zero offset ≤ 0.15 rad, and a held-out touch-off within 5 mm.
4. **Jaw geometry from CAD** — adopted as the M1.5 approach: jaw angle to
   opening width from the URDF and meshes, with the measured empty-close
   aperture as the zero point. Not yet ported.
5. **The missing heartbeat** — a lesson rather than a feature: the bus-owning
   daemon (M6) must carry a periodic lease, not only an end-of-pipe hold.
