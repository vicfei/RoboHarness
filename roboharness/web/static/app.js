// app.js —— 网页遥控器主逻辑（设计文档 §8）。
// 规则：按一下走一步；长按连发（上一步成功才发下一步）；松手/失焦/隐藏即停；
// 不自动重试任何运动请求；运动按钮仅在 READY 且租约有效时可用。

import { Rpc, RpcError, subscribeEvents } from './rpc.js';

const rpc = new Rpc();

const state = {
  paired: false,
  caps: null,            // capabilities.get 的常量镜像
  gateway: { state: '—', busy: false },
  leaseHeld: false,
  jointStep: 0.10,
  toolStep: 4,
  lastRefusal: null,     // {kind, text}
  events: [],
  holdStops: [],         // 长按停止器
};

const $ = (id) => document.getElementById(id);

// ---------------- 配对 ----------------
function showPairing(msg) {
  $('pairing').style.display = 'flex';
  $('main').hidden = true;
  if (msg) $('pair-msg').textContent = msg;
  state.paired = false;
}

async function tryPair() {
  const code = $('pair-input').value.trim();
  if (!/^\d{6}$/.test(code)) { $('pair-msg').textContent = '配对码是 6 位数字'; return; }
  $('pair-btn').disabled = true;
  try {
    await rpc.call('session.pair', { code });
    state.paired = true;
    $('pairing').style.display = 'none';
    $('main').hidden = false;
    await boot();
  } catch (err) {
    $('pair-msg').textContent = err.code === -32000 ? err.message : '配对失败：' + err.message;
  } finally {
    $('pair-btn').disabled = false;
  }
}

// ---------------- 心跳与租约（§5.2）----------------
let heartbeatTimer = null;

async function acquireLease(silent) {
  try {
    await rpc.call('lease.acquire');
    state.leaseHeld = true;
  } catch (err) {
    state.leaseHeld = false;
    if (!silent) pushEventLocal('租约获取失败：' + err.message);
  }
  renderStatus();
}

function startHeartbeat() {
  stopHeartbeat();
  heartbeatTimer = setInterval(async () => {
    try {
      await rpc.call('lease.heartbeat');
      state.leaseHeld = true;
    } catch (err) {
      state.leaseHeld = false;   // 过期或易主：置灰按钮，等操作者显式重取
      renderStatus();
    }
  }, 500);
}

function stopHeartbeat() {
  if (heartbeatTimer) { clearInterval(heartbeatTimer); heartbeatTimer = null; }
}

// 页面隐藏主动停心跳（丢租约是有意行为，不用前台服务对抗——安卓线同款承诺）
document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    stopHeartbeat();
    stopAllHolds();
  } else if (state.paired) {
    acquireLease(true);
    startHeartbeat();
  }
});
window.addEventListener('blur', stopAllHolds);
window.addEventListener('pagehide', stopAllHolds);

// ---------------- 长按连发（§8 交互规则）----------------
function bindHold(btn, send) {
  let held = false, running = false, timer = null;

  function stop() { held = false; if (timer) { clearTimeout(timer); timer = null; } }
  state.holdStops.push(stop);

  async function fire() {
    if (running || !held) return;
    running = true;
    try {
      await send();
      if (held) timer = setTimeout(fire, 140);   // 上一步成功才发下一步
    } catch (err) {
      stop();                                      // 失败即停，绝不自动重试
    } finally {
      running = false;
    }
  }

  btn.addEventListener('pointerdown', (e) => { e.preventDefault(); held = true; fire(); });
  btn.addEventListener('pointerup', stop);
  btn.addEventListener('pointercancel', stop);
  btn.addEventListener('pointerleave', stop);
}

function stopAllHolds() { state.holdStops.forEach((f) => f()); }

// ---------------- 运动请求 ----------------
async function motion(method, params) {
  try {
    return await rpc.call(method, params);
  } catch (err) {
    if (err.code === -32022 || err.code === -32023) {
      state.lastRefusal = {
        kind: 'fuse',
        text: err.data && err.data.reason ? err.data.reason : err.message,
      };
      renderSafetyNote();
      refreshCaps();
    } else if (err.code === -32021 || err.code === -32602) {
      // 执行器拒绝（PRECHECK_REFUSED）与网关校验拒绝（参数越界）都算"被拒"
      state.lastRefusal = {
        kind: 'refusal',
        text: err.data && err.data.reason ? err.data.reason : err.message,
      };
      renderSafetyNote();
      pushEventLocal('被拒：' + state.lastRefusal.text);
    } else if (err.code === -32011 || err.code === -32013 || err.code === -32012) {
      pushEventLocal('指令未发出：' + err.message);
      renderStatus();
    } else {
      pushEventLocal('请求失败：' + err.message);
    }
    throw err;
  }
}

// ---------------- UI 构建 ----------------
function buildJointRows() {
  const wrap = $('joint-rows');
  wrap.innerHTML = '';
  for (const name of ['joint1', 'joint2', 'joint3', 'joint4', 'joint5']) {
    const [lo, hi] = state.caps.joint_limits[name];
    const row = document.createElement('div');
    row.className = 'joint-row';
    row.innerHTML = `
      <span class="jname">${name}</span>
      <div class="jbar" data-bar="${name}" data-lo="${lo}" data-hi="${hi}">
        <div class="fill"></div></div>
      <div class="jval"><b data-val="${name}">—</b>
        <button class="jog" data-joint="${name}" data-dir="-1" type="button">−</button>
        <button class="jog" data-joint="${name}" data-dir="1" type="button">＋</button>
      </div>`;
    wrap.appendChild(row);
  }
  wrap.querySelectorAll('button.jog').forEach((btn) => {
    const name = btn.dataset.joint, dir = Number(btn.dataset.dir);
    bindHold(btn, () => {
      const cur = currentJoint(name);
      return motion('motion.joint', {
        name, rad: round4(cur + dir * state.jointStep),
        interval_ms: state.caps.constants.joint_interval_ms_default,
      });
    });
    registerMotionButton(btn, () => `joint ${name} ${dir > 0 ? '+' : '−'}`);
  });
}

function buildStepChips(containerId, choices, unit, cur, set) {
  const wrap = $(containerId);
  wrap.innerHTML = '<span>步长</span>';
  for (const c of choices) {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'step-chip' + (c === cur ? ' sel' : '');
    chip.textContent = c + unit;
    chip.onclick = () => { set(c); buildStepChips(containerId, choices, unit, c, set); };
    wrap.appendChild(chip);
  }
}

function buildToolPad() {
  document.querySelectorAll('button[data-tool]').forEach((btn) => {
    const [axis, signStr] = btn.dataset.tool.split(':');
    const sign = Number(signStr);
    bindHold(btn, () => {
      const d = { dx: 0, dy: 0, dz: 0 };
      d[axis] = sign * state.toolStep;
      return motion('motion.tool_step', d);
    });
    registerMotionButton(btn, () => `tool ${axis}${sign > 0 ? '+' : '−'}`);
  });
}

function buildPoses() {
  const wrap = $('pose-buttons');
  wrap.innerHTML = '';
  const poses = state.caps.constants.named_poses;
  const names = Object.keys(poses);
  if (!names.length) { $('pose-hint').textContent = '白名单留空：P1 真机确认高位观察姿后由服务端常量下发（§13-2）。'; return; }
  $('pose-hint').textContent = '长按 1 s 确认后执行。';
  for (const name of names) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'motion';
    btn.textContent = name;
    let confirmTimer = null;
    btn.addEventListener('pointerdown', () => {
      confirmTimer = setTimeout(() => { motion('motion.pose', { name }); }, 1000);
    });
    const cancel = () => { if (confirmTimer) { clearTimeout(confirmTimer); confirmTimer = null; } };
    btn.addEventListener('pointerup', cancel);
    btn.addEventListener('pointercancel', cancel);
    state.holdStops.push(cancel);
    registerMotionButton(btn, () => `pose ${name}`);
    wrap.appendChild(btn);
  }
}

function buildCapabilities() {
  const caps = state.caps.capabilities;
  const rows = [
    ['自由空间运动 (motion)', caps.motion, null],
    ['接触接近 (contact_approach)', caps.contact_approach, '锁定：事故 3 空合后待爪口几何标定'],
    ['低位恢复 (low_pose_recovery)', caps.low_pose_recovery, '锁定：事故 4 真机验收否决'],
  ];
  const wrap = $('cap-matrix');
  wrap.innerHTML = '';
  for (const [label, on, why] of rows) {
    const row = document.createElement('div');
    row.className = 'cap-row';
    row.innerHTML = `<span>${label}<div class="cap-why">${why || ''}</div></span>
      <span class="cap-val ${on ? 'on' : 'off'}">${on ? '可用' : '锁定'}</span>`;
    wrap.appendChild(row);
  }
}

// ---------------- 按钮可用性（客户端按常量计算置灰，§8）----------------
const motionButtons = [];

function registerMotionButton(btn, labelFn) {
  motionButtons.push({ btn, labelFn });
}

function motionDisabledReason(label) {
  const g = state.gateway;
  if (g.state === 'ESTOPPED') return '急停锁存';
  if (g.state === 'HALTED') return '已熔断，须清除';
  if (g.state === 'UNPREPARED') return '先自检';
  if (g.busy) return '执行中';
  if (!state.leaseHeld) return '无租约';
  return null;
}

function renderMotionButtons() {
  const reason = motionDisabledReason();
  for (const { btn } of motionButtons) {
    btn.disabled = reason !== null;
    btn.title = reason || '';
  }
  const toolLow = latestTelemetry && latestTelemetry.tool &&
    latestTelemetry.tool.z < state.caps.constants.tool_min_z_mm;
  document.querySelectorAll('button[data-tool]').forEach((btn) => {
    if (toolLow && !btn.disabled) {
      btn.disabled = true;
      btn.title = `z 低于 ${state.caps.constants.tool_min_z_mm} mm，笛卡尔微步禁用`;
    }
  });
  $('tool-hint').textContent = toolLow
    ? `工具 z 低于 ${state.caps.constants.tool_min_z_mm} mm：笛卡尔步已置灰（限位条外只走关节步）`
    : '';
}

// ---------------- 渲染 ----------------
let latestTelemetry = null;

function renderStatus() {
  const snap = { state: state.gateway.state, busy: state.gateway.busy };
  const badge = $('state-badge');
  badge.textContent = snap.state;
  badge.dataset.state = snap.state;
  const lease = $('lease-badge');
  lease.textContent = state.leaseHeld ? '租约 ✓' : '无租约';
  lease.className = 'badge' + (state.leaseHeld ? '' : ' dim');
  renderMotionButtons();
}

function renderTelemetry(t) {
  latestTelemetry = t;
  const age = $('age-badge');
  if (t.age_ms === null || t.age_ms === undefined) {
    age.textContent = '读数 —';
  } else {
    age.textContent = '读数 ' + (t.age_ms / 1000).toFixed(1) + ' s';
    age.className = 'badge' + (t.age_ms > 5000 ? '' : ' dim');
  }
  if (t.joints) {
    for (const [name, val] of Object.entries(t.joints)) {
      const valEl = document.querySelector(`[data-val="${name}"]`);
      if (valEl && name.startsWith('joint')) valEl.textContent = val.toFixed(3);
      const bar = document.querySelector(`[data-bar="${name}"]`);
      if (bar) {
        const lo = parseFloat(bar.dataset.lo), hi = parseFloat(bar.dataset.hi);
        const pct = Math.max(0, Math.min(100, ((val - lo) / (hi - lo)) * 100));
        bar.querySelector('.fill').style.left = `calc(${pct}% - 2px)`;
      }
    }
  }
  if (t.tool) {
    $('tool-x').textContent = t.tool.x.toFixed(1);
    $('tool-y').textContent = t.tool.y.toFixed(1);
    $('tool-z').textContent = t.tool.z.toFixed(1);
  }
  renderMotionButtons();
}

function renderSafetyNote() {
  const note = $('safety-note');
  if (!state.lastRefusal) { note.hidden = true; return; }
  note.hidden = false;
  note.className = 'note ' + state.lastRefusal.kind;
  note.textContent = (state.lastRefusal.kind === 'fuse' ? '熔断：' : '被拒：') + state.lastRefusal.text;
}

function pushEvent(ev) {
  state.events.unshift(ev);
  state.events = state.events.slice(0, 200);
  renderEvents();
}

function pushEventLocal(text) { pushEvent({ kind: 'info', text }); }

function renderEvents() {
  const list = $('event-list');
  list.innerHTML = '';
  for (const ev of state.events) {
    const li = document.createElement('li');
    const tag = document.createElement('span');
    tag.className = ev.kind === 'info' ? 'tag taginfo' : `tag ${ev.kind}`;
    tag.textContent = ev.kind;
    li.appendChild(tag);
    li.appendChild(document.createTextNode(ev.text));
    list.appendChild(li);
  }
  $('event-count').textContent = `(${state.events.length}/200)`;
}

function currentJoint(name) {
  if (latestTelemetry && latestTelemetry.joints) return latestTelemetry.joints[name] || 0;
  return 0;
}

const round4 = (v) => Math.round(v * 10000) / 10000;

// ---------------- SSE ----------------
function connectEvents() {
  subscribeEvents({
    onOpen: () => setConn('on', '已连接'),
    onDown: () => setConn('warn', '事件流断开（浏览器自动重连）'),
    onTelemetry: renderTelemetry,
    onStatus: (snap) => {
      state.gateway = snap;
      renderStatus();
    },
    onEvent: pushEvent,
  });
}

function setConn(cls, text) {
  $('conn-dot').className = 'dot ' + cls;
  $('conn-text').textContent = text;
}

// ---------------- 顶栏与安全按钮 ----------------
function bindTopbar() {
  $('estop-btn').onclick = async () => {
    try { await rpc.call('estop'); } catch (err) { pushEventLocal('急停请求失败：' + err.message); }
  };
  $('prepare-btn').onclick = async () => {
    try {
      await rpc.call('robot.prepare');
      state.lastRefusal = null; renderSafetyNote();
    } catch (err) { pushEventLocal('自检未通过：' + (err.data && err.data.reason || err.message)); }
  };
  $('reset-btn').onclick = async () => {
    try {
      await rpc.call('robot.reset');
      state.lastRefusal = null; renderSafetyNote();
    } catch (err) { pushEventLocal('清除熔断未通过：' + (err.data && err.data.reason || err.message)); }
  };
  $('estop-reset-btn').onclick = async () => {
    try { await rpc.call('estop.reset'); } catch (err) { pushEventLocal('解除急停失败：' + err.message); }
  };
  $('read-btn').onclick = async () => {
    try { await rpc.call('state.read'); } catch (err) { pushEventLocal('读状态失败：' + err.message); }
  };
}

// ---------------- 启动 ----------------
async function refreshCaps() {
  try {
    state.caps = await rpc.call('capabilities.get');
    state.gateway = state.caps.gateway;
    renderStatus();
  } catch (err) { /* 401 已由 rpc 层处理 */ }
}

async function boot() {
  await refreshCaps();
  buildStepChips('joint-steps', state.caps.constants.joint_step_choices_rad, ' rad',
    state.jointStep, (v) => { state.jointStep = v; });
  buildStepChips('tool-steps', state.caps.constants.tool_step_choices_mm, ' mm',
    state.toolStep, (v) => { state.toolStep = v; });
  buildJointRows();
  buildToolPad();
  buildPoses();
  buildCapabilities();
  bindTopbar();
  connectEvents();
  await acquireLease(true);
  startHeartbeat();
  setInterval(refreshCaps, 5000);
}

rpc.onUnauthorized = () => showPairing('会话已失效，请重新配对');

(async function init() {
  $('pair-btn').onclick = tryPair;
  $('pair-input').addEventListener('keydown', (e) => { if (e.key === 'Enter') tryPair(); });
  try {
    const caps = await rpc.call('capabilities.get');
    state.paired = true;
    state.caps = caps;
    $('pairing').style.display = 'none';
    $('main').hidden = false;
    await boot();
  } catch (err) {
    showPairing('');
  }
})();
