# Landscape note: vssinghh/so101-mjlab

> Snapshot: 2026-12-06, locally cloned and run. Referenced by official mjlab
> `docs/source/research.rst`.

## What it is

**SO-ARM101 manipulation sim2real, end to end, in one small repo**: an mjlab
task (`Mjlab-Lift-Cube-SO101`), a measured actuator model, shipped trained
policy, and a real-arm deploy loop. 5 arm joints + 1 rotary jaw; 50 Hz control.

- **Task**: reach, grasp, lift 2.8–4.55 cm objects to randomized 3D targets.
  24D obs = 6 joint pos + 6 joint vel + 3 ee→cube + 3 cube→goal + 6 prev actions.
- **Actuator model** — the interesting part for us: Feetech **STS3215 12V
  step-response sysid** (`checkpoints/sysid_sts3215.json`, 369 KB, 50 Hz).
  Shared tuned params: `kp=18.33, kd=1.34, frictionloss=0.20, armature=0.0211`;
  effort limits 1.47 N·m (arm) / 1.20 N·m (gripper). **Same servo model as our
  SO-101.**
- **Training**: 2048 parallel envs × 1000 PPO iters (49.15M steps); domain
  randomization over object size/mass/friction, PD gains, effort limits, and
  0–2 step actuator delay (20 randomized fields confirmed in the env dump).
- **Shipped policy**: `checkpoints/policy.onnx` (712 KB) — trained, not a stub.
- **Deploy**: `deploy_real.py` reads 6 STS3215 encoders → ONNX → joint targets
  over 1 Mbps USB serial, 50 Hz. `--dry-run` runs the identical closed loop
  against a single MuJoCo env (cube is *virtual*: tracked at the jaw-pad
  midpoint once jaws stall — a design simplification, not physics).

## Local validation (2026-12-06, RTX 4060 8GB / WSL2, mjlab 1.6.1)

| Check | Result |
|---|---|
| `play --agent zero` (WSLg native viewer) | runs; env manager dump matches README claims field-for-field |
| `so101-deploy --dry-run` (headless, 400 steps) | grasp before step 45; cube z −0.036 → **0.132** (goal 0.115) held to step 399 |
| `scripts/view_onnx_policy.py` (our addition: same loop in a passive viewer) | **5/5 episodes**: grasp at step 15, +8 cm lift by step 23; deterministic |

Stack notes for this rig: torch must be pinned cu128
(`torch==2.9.1 torchvision==0.24.1` from the pytorch cu128 index; nvshmem too —
the PyPI wheel lacks `libnvshmem_host.so.3`); stock `uv run` reverts manual
pins (use `.venv/bin` or `--no-sync`). See machine memory
`wsl-fake-libcuda-hazard` for the two WSL landmines found on the way.

## Relation to this repo

Not a competitor — it is the **M1.6 evidence source**. RoboHarness M1.6 needs
telemetry/FK/jaw gates calibrated on the SO-100/101 embodiment; this repo
supplies a measured prior for exactly those quantities on the same servo model,
plus a hardware-proven 50 Hz loop to pattern the read-only adapter's evidence
class against. What RoboHarness adds on top stays ours: gates, verifier,
failure accounting — so101-mjlab has none of that (it is a policy repo, not a
harness).

## What RoboHarness borrows (feeds M1.6)

1. **STS3215 sysid prior** — 369 KB measured step responses replace
   from-scratch actuator identification; gates still require **own-unit spot
   checks** (borrowed sysid is a prior, not a pass — per-unit servo variance is
   real).
2. **Actuator truth for the twin** — tuned kp/kd/frictionloss/armature and
   effort limits as starting values for our SO-101 backend dynamics.
3. **50 Hz deploy-loop reference** — encoder→policy→serial structure and the
   `--dry-run` same-code rehearsal pattern for the motion-unlock evidence.
