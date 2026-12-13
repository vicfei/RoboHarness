# RoboHarness — Design v1 (2026-11-14)

> Inherits the Robot Use Agent route (AgenticRobot docs/06, renamed from
> RobotAgent 2026-11-16) and the real-hardware
> safety spec hardened on 2026-11-14 (see the Chinese integration log for the
> incident chain that produced it). This is the English design baseline.

## Goal

Tabletop tasks (pick / place / sort / push / compose) on low-cost real arms,
with **no model training**: a cloud LLM plans at low frequency, deterministic
primitives actuate, vision closes every loop, evidence records every step.

## Three-tier brain

```
Brain   (cloud, 1–3 calls/task)  DeepSeek-Vision / GLM-4V / Kimi — task → primitive JSON
Midbrain (on-device, resident)   Python harness ~300 MB: state machine, primitives,
                                 perception, verifier, safety, evidence
Reflex  (local, never LLM)       joint commands + current watchdog, ms-level
```

The harness runs resident on the robot computer (here a 4 GB Jetson Nano,
headless): serial is direct, and an already-issued sequence keeps executing
through Wi-Fi loss. The dev box only rsyncs code and pulls evidence.

`FrameSource` abstracts both camera placements validated so far: device-name
FFmpeg capture when the wrist cam is on the laptop, `/dev/videoN` direct read
when it is on the Jetson.

## Primitives (hardware-proven pieces)

| Primitive | What it does | 2026-11-15 status |
|---|---|---|
| `scan_for(spec)` | multi-stance sweep: joint ladder × yaw set, early exit on FOUND | validated |
| `center_on(spec)` | anchor-point visual servoing with **measured** sign probes | validated for observation alignment |
| `grasp()` | open → gated approach → close → angle/current/vision hold check → lift | **contact path locked**: image overlap did not prove jaw-pad depth; jaw-contact calibration required |
| `release(pose)` / `store_locked()` | place-and-retract; storage keeps torque **on** (freewheel storage collapsed the arm once) | release sequence proven; no object retained in current rerun |

## Verifier (three-state)

PASS / FAIL / UNCERTAIN from three channels: gripper angle (>0.12 rad while
closing = object held), close-phase current (fighting an object), and
before/after frame diff. A VLM may add an advisory note but is **never the
judge** — twice in one day it hallucinated a plug onto desk reflections.

## Failure modes

| Failure | Response | Self-healing |
|---|---|---|
| Driver protection latched (≈0 A) | task fuse; power-cycle required | no — human |
| Detection NONE / UNCERTAIN | re-scan from alternate stance (≤3) | yes |
| LLM timeout / quota | scripted fallback planner | yes |
| Wi-Fi loss | finish issued sequence, queue planning | yes |
| Grasp missed (4-evidence fail) | lift → re-scan → re-center → re-grasp (≤2) | yes |
| Residual skill unsafe or no-gain | disable plugin; deterministic primitive remains default | yes |

## Milestones

- **M1 primitive layer (no LLM)** — offline suite green; free-space autonomy and
  three-state perception validated on hardware. Hardware completion is blocked on
  the jaw-contact model (contact primitives locked rather than retried blindly).
- **M1.5 jaw-contact calibration** — finger segmentation + two-view pad-volume
  check + repeatable contact-current/z-offset identification; unlock contact.
  2026-12-07: the SO-101 side of this adopts NI-RUA's approach — jaw angle to
  opening width derived from the URDF and meshes, with the unit's measured
  empty-close aperture as the zero point and a bounded hold squeeze instead of
  pushing at the torque limit. Their development-unit values (empty close
  4.2–5.1 mm, full open 136.1 mm, 0.08 rad squeeze at ~20 % load) are priors to
  re-measure, not thresholds to import. Not yet ported.
- **M1.6 second backend** — SO-100/101 state adapter now exists read-only; motion
  opens only after telemetry/FK/jaw gates are calibrated on that embodiment.
  2026-12-06: [so101-mjlab](landscape-notes/so101-mjlab.md) supplies a measured
  prior for exactly these gates — STS3215 12V sysid (same servo model as ours),
  tuned actuator params, and a 50 Hz deploy-loop reference; its shipped
  `policy.onnx` reproduced grasp+lift 5/5 in the deploy-style sim loop on our
  rig. Borrowed sysid is a *prior, not a pass*: gates still require own-unit
  spot checks (per-unit servo variance is real).
  2026-12-07: [NI-RUA](landscape-notes/ni-rua.md) is the closest public
  overlap — a harness already operating a real SO-101 — and supplies two
  things. Its STS3215 status-block read is ported into
  `roboharness/executor/sts3215.py` and wired into `SOArmExecutor` (per-joint
  load, voltage, temperature and current; offline tested, not yet read on our
  unit). Its S0–S6 calibration acceptance thresholds are adopted as this
  milestone's gate spec: camera intrinsics ≤ 1.0 px RMS, hand-eye ≤ 5 mm /
  0.02 rad, table-height error ≤ 3 mm, joint zero offset ≤ 0.15 rad, and a
  held-out touch-off within 5 mm on two points. Joint offsets are solved only
  after the operator has confirmed the touch images. The calibration code
  itself is not ported: it is tied
  to their gateway and a camera rig, and porting it without an arm to validate
  on would advertise work that is not verified.
  AgenticRobot (formerly RobotAgent, this repo's ancestor) aimed at the same
  agent-operates-SO-101 niche; it is kept as a reference implementation for
  this backend rather than a separate product.
  2026-12-11: [PEAR](landscape-notes/pear.md) supplies a second public
  reference for the SO-101 station gates — a commissioning gate that refuses
  motion while configuration is incomplete, a 3 mm (median) / 6 mm (every
  pose) accuracy acceptance, a 3.0 s control lease with a 0.1 s watchdog,
  and honest gripper outcomes (`STOPPED_BEFORE_CLOSED` is never a confirmed
  grasp). Its STS3215 telemetry is coarser than the ported 11-byte block
  (Status bits every ~0.2 s), which keeps our read path the richer one.
- **M1.7 residual RL pilot** — optional skill plugin for the contact-depth gap:
  first system-identify jaw geometry from the 2026-11-14 evidence, then train a
  bounded residual policy in the twin, then run a harness-wrapped real A/B trial.
  It never bypasses the executor or GoalVerifier. See
  [residual-rl-plan.md](residual-rl-plan.md).
- **M2 cloud brain** — DeepSeek planner + full supervisor/evidence chain;
  acceptance = "pick up the white object" end-to-end from one sentence.
- **M3 sim-rehearsed default** — every action sequence walks the local pybullet
  twin at `~/services/robotics/createblock-arm/sim/` (original meshes, HEADLESS
  WSL port) before the real arm; 5-task suite scoring.
- **M4 perception upgrade** — TensorRT detector replaces HSV; servo repeatability
  survey (predicted ±5–10 mm, to be measured).
- **M5 sim2real exhibit** — train a small DP alignment policy in the twin,
  deploy on the real arm (the sim-*rehearsed* claim upgrades to full sim2real).

### Field borrowings (microduck — see landscape-notes/microduck.md)

- **M6 bus-owning daemon** — one resident process owns `/dev/ttyTHS1`
  exclusively; the harness and any client talk to it over one JSON-RPC contract
  (the `robotd` pattern). Removes concurrent-writer hazards for good.
  First slice shipped (2026-12-13): the [web pilot](web-pilot-design-zh.md)
  delivers the JSON-RPC contract (`roboharness.web/1`), lease/heartbeat, and a
  single-flight gateway supervisor over the existing executor; the resident
  bus-owner itself stays in M6.
- **M7 health-gated deployment** — signed, versioned updates with automatic
  rollback on unhealthy startup (the `updaterd` pattern); replaces bare rsync.
- **M8 sim-as-same-code** — the pybullet twin runs the *same* task-loop code
  with a different body, retiring the parallel SimExecutor path (the
  `duck-sim` pattern).
- **M9 open-problems page** — promote the incident log into a maintained
  `docs/project/` section (design-decisions record alongside it).

### Field borrowings (NI-RUA — see landscape-notes/ni-rua.md)

- **STS3215 status block** — registers 60..70 read as one 11-byte block per
  joint. Landed 2026-12-07 in `roboharness/executor/sts3215.py`; a bus that
  cannot serve the block reports no telemetry, one that serves it and fails
  fuses.
- **Read-only power-on check** — evaluate, then refuse to start rather than
  fall back to a simulated arm. Voltage and temperature checks only for now.
- **M6 must carry a heartbeat** — NI-RUA's worker holds position when its
  owner's pipe closes but has no periodic lease, so a hung owner with an open
  pipe goes unnoticed. The bus-owning daemon above is where that gap gets
  closed on our side.

### Field borrowings (PEAR — see landscape-notes/pear.md)

- **Commissioning `???` gate** — motion is refused while any configuration
  value is still a placeholder or a calibration is missing (their
  `pear-station` refuse-to-move rule). Adopted as the M6/M7 vocabulary:
  incomplete configuration is a hard precondition, not a warning.
- **3 mm / 6 mm station acceptance** — the fingertip must stop within 3 mm
  of its target at the median pose and 6 mm at every pose before a station
  is trusted. A concrete, checkable number to sit beside NI-RUA's S0–S6
  thresholds in the M1.6 gate spec.
- **Lease 3.0 s + watchdog 0.1 s** — a second public data point for the M6
  heartbeat design (NI-RUA has none): control connections carry a lease,
  GUI presence a watchdog, and expiry means pause-and-hold, not free-run.
- **`STOPPED_BEFORE_CLOSED`** — outcome naming that never overclaims a
  grasp on a force-blind gripper. Vocabulary for our three-state verifier
  on the SO-101 backend (their comment is explicit: the servo keeps
  squeezing within its torque limit; stillness is not confirmation).
- *Not borrowed*: their model intelligence and serving stack — out of scope
  for this repo by the non-goals above; their five LMCache correctness
  patches against v0.5.9 are recorded on the serving-ops side instead.

## Backend contract

Executors are interchangeable only when their **capability truth** travels with
them (`roboharness.executor.backends`):

| Backend | State read | Motion | FK clearance | Current telemetry |
|---|---|---|---|---|
| CreateBlock 5-DOF | yes | yes, task-gated | yes | yes |
| SO-ARM100/101 | yes (LeRobot bus semantics) | **locked** | no shared model yet | yes (STS3215 status block; offline tested) |

SO-100/101 is therefore a read-only adapter today. The STS3215 status-block
read landed on 2026-12-07 (ported from NI-RUA, offline tested, not yet read on
our unit), so one of the three gates has its read path. Motion unlocks only
after all three are calibrated for that embodiment: current telemetry confirmed
on our unit, an FK/free-space clearance model, and a jaw-contact threshold with
visual evidence. A normalized 0–100 gripper value never implies `held`; object
retention needs independent evidence.

## Repository layout

`roboharness/executor/` safety layer + code runners ·
`roboharness/perception/` three-state detector + by-name frame sources ·
`roboharness/primitives/` the validated pipelines · `tests/` offline suite.
