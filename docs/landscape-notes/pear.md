# Landscape note: mit-han-lab/PEAR

> Snapshot: 2026-12-11 (1,316 stars, Apache-2.0, published 2026-11-13;
> paper arXiv 2611.18562, v2 2026-11-20). Read from a local clone; nothing
> of theirs was executed and none of their numbers was reproduced.

## What it is

**A post-training engine that trains an open 27B reasoning model to drive
robots, plus the deployment station that runs it.** Song Han's group (MIT;
3 contributors, 18 commits, 961 files) trained Qwen3.8-27B with
reinforcement learning entirely in simulation, with zero demonstrations:
GRPO on an asynchronously patched verl (55 patches) with DAPO group
filtering and score centering, no KL and no reference policy. The model
emits one fenced ```json block per turn — the next end-effector pose
increment — and nothing else; tool schemas never enter the prompt, and the
reward is the environment's success bit.

Their paper's phrase "without any harness" means **no skill/primitive layer
between the model and the robot**, not no safety layer: the robot station
that executes those poses is itself a carefully built harness (below).

- Scale: ~50,000 H100-equivalent GPU-hours (their runs: 32 nodes × 8 H100;
  the current engine estimates 30k with MTP speculative decoding, −40%).
  Episodes average 94k tokens over ~20 rounds with 39–59 images; LMCache
  offloads the prefix KV cache to CPU at ≥95% hit rate on H100 nodes.
- Serving: one-GPU vLLM with custom decode megakernels (NVFP4 on
  Blackwell; DFlash2 draft — 921 tok/s on a GB300, 262 tok/s on an RTX
  5090). Blackwell-only; irrelevant to our H20/8GB hardware.
- Weights: a four-model HF collection (full, LIBERO-only, NVFP4, DFlash2)
  is published — **but the repository states no license for the weights**;
  the code's Apache-2.0 does not cover them.

## Evidence, in three layers

| Layer | What exists | Weight |
|---|---|---|
| Simulation | LIBERO 1.6 → 74.4% (xhigh effort; GPT-6.1 Sol: 48.1 medium / 76.2 max; π0.5 VLA still 96.9). Zero-shot: LIBERO-Long 0.4 → 39.0; RoboDojo (new simulator, new robot) 10.7 → 39.9, and 71.2 / 78.8 on two tasks after continued RL | Medium — full eval configs ship, but no result JSONs; numbers live on their cluster |
| Real robot | **YAM dual-arm only: 30 trials, 18/30 = 60%** (base 0/30; LIBERO-only checkpoint 23%). Per-trial videos; failure = >25 rounds or >32k reasoning tokens in one round | Medium — per-trial videos and fixed criteria, but two tasks, one robot, no CIs |
| General capability | Nine reasoning/coding/vision benchmarks: every 95% interval includes zero | The claim "RL did not erode the base model" is properly hedged |

**SO-101 appears nowhere in the paper.** It is a deployment embodiment of
the station code, not a validated result. Cite their SO-101 support as
engineering, never as evidence.

## Honesty events worth keeping

- **Qwen3.8-27B-PEAR-Fast was withdrawn for retraining** (2026-12-03,
  commit 88675f7) after announcing "cuts the chain of thought by ~60%
  without hurting accuracy" — the length-penalty recipe stays in the repo.
  A live example of length-penalty RL damaging reasoning quality.
- The paper's MTP acceptance figure (2.4 draft tokens) has no in-repo
  provenance; training runs with `test_freq: -1` (in-training validation
  was too expensive for the rollout pool — their comment, verbatim).

## Safety model of the station, checked in source

Solid: motion is refused while any config value is still a `???`
placeholder or a calibration is missing; deployment acceptance is the
fingertip stopping within **3 mm at the median pose and 6 mm at every
pose**; Ruckig generates every trajectory with dedicated STOP deceleration
constants; three layers of position limits; tracking, stability-window,
deadline and staleness (0.1 s) fuses; a GUI watchdog (0.1 s) and a control
lease (3.0 s) pause the robot; a model-call timeout stops it; faults latch
and hold the measured pose.

Weak, by this repo's standard: **no physical e-stop integration** — the
README tells the operator to fit one; STS3215 current is read only as
Status bits every ~0.2 s (no per-cycle numeric telemetry — coarser than
the 11-byte status block this repo already ports); the SO-101 gripper is
force-blind — a close ends on stillness, honestly named
`STOPPED_BEFORE_CLOSED` ("never a confirmed grasp"), with the comment
"the servo keeps squeezing within its torque limit"; joint velocity is
finite-differenced from quantized positions.

## Relation to this repo

The first **open-weights-model × real-robot-station** entry in this
landscape. NI-RUA drives an SO-101 with a closed-source coding agent; PEAR
trains its own open weights and deploys them on the same servo bus through
lerobot. They are upstream of the model, not competitors to the executor:
their station solves the same M6-class problems this repo does
(commissioning gates, leases, watchdogs, limits) for an arm whose model
supplies the intelligence — this repo is the authority layer for $200 arms
that have no such model. Their paper benchmarks against GPT-6 Astra and
Claude Fable 5.2; that is a different race.

## What RoboHarness borrows (tracked in harness-design.md)

1. **Commissioning `???` gate** — refuse motion while configuration is
   incomplete; adopted as the M6/M7 gate vocabulary.
2. **3 mm / 6 mm accuracy acceptance** — a concrete, checkable station
   acceptance number to sit beside NI-RUA's S0–S6 thresholds in M1.6.
3. **Lease 3.0 s + watchdog 0.1 s** — a second public data point for the
   M6 heartbeat/lease design (NI-RUA having none).
4. **`STOPPED_BEFORE_CLOSED`** — outcome naming that never overclaims a
   grasp; vocabulary for our three-state verifier.
5. **LMCache×vLLM correctness patches** — not a repo borrowing: their five
   fixes against LMCache v0.5.9 are recorded on the serving-ops side as
   evidence for the pending LMCache decision.
