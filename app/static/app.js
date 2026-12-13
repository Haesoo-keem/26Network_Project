'use strict';
// 대시보드. 방·기기 목록과 식별값은 모두 API 응답에서 만든다.
// 서버·기기에서 온 문자열은 textContent 로만 화면에 넣는다.

const API = '/api/v1';
const HISTORY_MS = 5 * 60 * 1000;   // 그래프에 보이는 시간
const MAX_POINTS = 3000;            // 기기당 그래프 점 상한 (burst 10배에서도 5분치가 남게)
const MAX_ALERTS = 100;             // 경보 목록 상한
const RENDER_MS = 500;              // 화면 갱신을 모아서 하는 간격
const SVG_NS = 'http://www.w3.org/2000/svg';

const LABELS = {
  temperature: ['온도', '°C'], humidity: ['습도', '%'], co2: ['CO2', 'ppm'], count: ['인원', '명'],
  capacity: ['정원', '명'], power: ['전력', 'W'], energy: ['누적', 'Wh'], state: ['상태', ''], last_cmd: ['마지막 명령', ''],
};
const CHART_FIELDS = ['temperature', 'co2', 'count', 'power'];
const STATUS_TEXT = { online: '정상', stale: '데이터 멈춤', offline: '연결 끊김' };
const ALERT_TEXT = {
  overheat: '과열', co2_high: 'CO2 높음', overload: '과부하', over_capacity: '정원 초과',
  door_open_long: '문 열림 지속', fall: '낙상',
};

const $ = (id) => document.getElementById(id);

let session = 0;          // 로그아웃하면 올린다. 늦게 도착한 응답을 버리는 데 쓴다
let token = null;
let role = null;
let source = null;        // EventSource
let retryTimer = null;
const devices = new Map();   // device_id → 기기 상태와 화면 요소
const rooms = new Map();     // room → 요소
const alertMap = new Map();  // alert_id → 경보
const dirty = new Set();
let alertsDirty = false;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function svg(tag, attrs) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  return node;
}

const timeText = (ms) => new Date(ms).toLocaleTimeString('ko-KR', { hour12: false });

// ---- 로그인 ----

class LoggedOut extends Error {}

async function api(path, options = {}) {
  const mine = session;
  const headers = { Authorization: `Bearer ${token}`, ...options.headers };
  const res = await fetch(API + path, { ...options, headers });
  if (mine !== session) throw new LoggedOut();
  if (res.status === 401) {
    logout('로그인이 만료되었습니다. 다시 로그인해 주세요.');
    throw new LoggedOut();
  }
  if (!res.ok) throw new Error(`요청 실패 (${res.status})`);
  const body = await res.json();
  if (mine !== session) throw new LoggedOut();
  return body;
}

$('login-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  $('login-error').textContent = '';
  try {
    const res = await fetch(`${API}/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: $('username').value, password: $('password').value }),
    });
    if (!res.ok) {
      $('login-error').textContent = res.status === 401
        ? '아이디 또는 비밀번호가 틀립니다.' : `로그인 실패 (${res.status})`;
      return;
    }
    const body = await res.json();
    $('password').value = '';
    // 10-D3: sessionStorage (새로고침해도 유지, 탭을 닫으면 사라짐)
    sessionStorage.setItem('token', body.access_token);
    sessionStorage.setItem('role', body.role);
    start();
  } catch {
    $('login-error').textContent = '서버에 연결할 수 없습니다.';
  }
});

$('logout').addEventListener('click', () => logout(''));

function logout(message) {
  session += 1;
  token = role = null;
  sessionStorage.removeItem('token');
  sessionStorage.removeItem('role');
  if (source) source.close();
  source = null;
  clearTimeout(retryTimer);
  devices.clear();
  rooms.clear();
  alertMap.clear();
  dirty.clear();
  $('rooms').replaceChildren();
  $('alerts').replaceChildren();
  $('identity').textContent = '';
  $('dashboard').hidden = true;
  $('login').hidden = false;
  $('login-error').textContent = message;
}

async function start() {
  token = sessionStorage.getItem('token');
  role = sessionStorage.getItem('role');
  if (!token) return logout('');
  session += 1;
  $('login').hidden = true;
  $('dashboard').hidden = false;
  $('role').textContent = role === 'manager' ? '관리자 (manager)' : '조회 전용 (viewer)';
  setConnection('stale', '연결 중');
  alertsDirty = true;
  await connect();
}

// ---- 조회 ----

async function loadAll() {
  const [info, list, alertList] = await Promise.all([api('/info'), api('/devices'), api('/alerts')]);
  $('identity').textContent = `${info.prefix} · 학번 ${info.student_id}`;
  for (const d of list) {
    const device = ensureDevice(d);
    device.status = d.status;
    dirty.add(device);
  }
  for (const a of alertList.items) addAlert(a);
  await Promise.all([...devices.values()].filter((d) => d.type.toLowerCase() !== 'imu').map(loadHistory));
  $('load-error').textContent = '';
}

async function loadHistory(device) {
  const from = Date.now() - HISTORY_MS;
  let cursor = null;
  for (let page = 0; page < 10; page += 1) {
    const query = new URLSearchParams({ device_id: device.id, from: String(from), limit: '1000' });
    if (cursor) query.set('cursor', cursor);
    const body = await api(`/readings?${query}`);
    for (const r of body.items) addReading(device, r.seq, r.received_at, r.data, true);
    cursor = body.next;
    if (!cursor) break;
  }
}

// stored=true 면 at 이 서버 수신 시각이다. 실시간으로 먼저 받은 같은 값(도착 시각)을 바로잡는다
function addReading(device, seq, at, data, stored = false) {
  if (at >= device.updatedAt) {
    device.updatedAt = at;
    device.data = data;
  }
  const value = device.field ? data[device.field] : undefined;
  if (!device.field) {
    device.field = CHART_FIELDS.find((f) => typeof data[f] === 'number') || '';
    if (device.field) return addReading(device, seq, at, data, stored);
  } else if (typeof value === 'number' && (stored || !device.seqs.has(seq))) {
    const points = device.points;
    if (device.seqs.has(seq)) points.splice(points.findIndex((p) => p.seq === seq), 1);
    device.seqs.add(seq);
    let i = points.length;
    while (i > 0 && points[i - 1].at > at) i -= 1;   // 이어받기·조회 결과가 섞여도 시간순
    points.splice(i, 0, { at, value, seq });
    while (points.length > MAX_POINTS) device.seqs.delete(points.shift().seq);
  }
  dirty.add(device);
}

function addAlert(a) {
  if (alertMap.has(a.alert_id)) return;
  alertMap.set(a.alert_id, a);
  alertsDirty = true;
}

// ---- 실시간 (SSE) ----

async function connect() {
  const mine = session;
  if (source) source.close();
  source = null;
  try {
    // 주소에는 로그인 토큰 대신 5분짜리 SSE 전용 토큰을 싣는다
    const { token: sseToken } = await api('/auth/sse-token', { method: 'POST' });
    const es = new EventSource(`${API}/events?token=${encodeURIComponent(sseToken)}`);
    source = es;
    es.onopen = () => {
      setConnection('online', '실시간 연결됨');
      // 연결할 때마다 현재 값을 다시 조회해 놓친 것을 보충한다
      loadAll().catch(showError);
    };
    es.onerror = () => {
      setConnection('stale', '재연결 중');
      // CONNECTING 이면 브라우저가 스스로 다시 붙는다. CLOSED 면(토큰 만료 401 등) 새 토큰으로 만든다
      if (es.readyState === EventSource.CLOSED) reconnectLater();
    };
    es.addEventListener('reading', (e) => onReading(JSON.parse(e.data)));
    es.addEventListener('status', (e) => onStatus(JSON.parse(e.data)));
    es.addEventListener('alert', (e) => addAlert(JSON.parse(e.data)));
  } catch (error) {
    if (error instanceof LoggedOut || mine !== session) return;
    setConnection('offline', '연결 실패');
    reconnectLater();
  }
}

function reconnectLater() {
  clearTimeout(retryTimer);
  retryTimer = setTimeout(connect, 2000);
}

function onReading(r) {
  const device = devices.get(r.device_id);
  if (device) addReading(device, r.seq, Date.now(), r.data);
}

function onStatus(s) {
  const device = devices.get(s.device_id);
  if (!device) {
    loadAll().catch(showError);   // 처음 보는 기기: 목록을 다시 받는다
    return;
  }
  device.status = s.status;
  dirty.add(device);
}

function setConnection(kind, text) {
  $('connection').className = `badge ${kind}`;
  $('connection').textContent = text;
}

function showError(error) {
  if (!(error instanceof LoggedOut)) $('load-error').textContent = `불러오지 못했습니다: ${error.message}`;
}

// ---- 화면 요소 ----

function ensureRoom(name) {
  let room = rooms.get(name);
  if (!room) {
    room = el('article', 'panel room');
    room.dataset.room = name;
    room.append(el('h2', '', `방 ${name}`));
    const after = [...rooms.keys()].filter((k) => k > name).sort()[0];
    $('rooms').insertBefore(room, after ? rooms.get(after) : null);
    rooms.set(name, room);
  }
  return room;
}

function ensureDevice(d) {
  let device = devices.get(d.device_id);
  if (device) return device;
  device = { id: d.device_id, type: d.type, status: d.status, data: null, updatedAt: 0,
    field: '', points: [], seqs: new Set(), ui: {} };
  const box = el('div', 'device');
  const head = el('div', 'device-head');
  device.ui.badge = el('span', 'badge');
  head.append(el('span', 'name', d.device_id), device.ui.badge);
  device.ui.values = el('div', 'values');
  device.ui.updated = el('div', 'updated');
  box.append(head, device.ui.values);
  const kind = d.type.toLowerCase();
  if (kind !== 'imu' && kind !== 'door' && kind !== 'vent') box.append(makeChart(device));
  // viewer 에게는 제어 버튼을 만들지 않는다 (서버의 403 은 그대로다)
  if (kind === 'vent' && role === 'manager') box.append(makeControl(device));
  box.append(device.ui.updated);
  device.ui.box = box;
  ensureRoom(d.room).append(box);
  devices.set(d.device_id, device);
  dirty.add(device);
  return device;
}

function makeChart(device) {
  const wrap = el('div', 'chart');
  const graph = svg('svg', { viewBox: '0 0 300 48', preserveAspectRatio: 'none', role: 'img' });
  const line = svg('path', { class: 'line', d: '' });
  const cross = svg('line', { class: 'cross', x1: 0, x2: 0, y1: 0, y2: 48, visibility: 'hidden' });
  graph.append(svg('line', { class: 'base', x1: 0, x2: 300, y1: 47, y2: 47 }), line, cross);
  const tip = el('div', 'tooltip');
  tip.hidden = true;
  const caption = el('div', 'caption');
  const range = el('span');
  caption.append(el('span', '', '최근 5분'), range);
  wrap.append(graph, tip, caption);
  graph.addEventListener('pointermove', (e) => {
    const rect = graph.getBoundingClientRect();
    const at = Date.now() - HISTORY_MS * (1 - (e.clientX - rect.left) / rect.width);
    let best = null;
    for (const p of device.points) if (!best || Math.abs(p.at - at) < Math.abs(best.at - at)) best = p;
    if (!best) return;
    const x = Math.max(0, 300 * (1 - (Date.now() - best.at) / HISTORY_MS));
    cross.setAttribute('x1', x);
    cross.setAttribute('x2', x);
    cross.setAttribute('visibility', 'visible');
    const [name, unit] = LABELS[device.field];
    tip.textContent = `${best.value}${unit} · ${name} · ${timeText(best.at)}`;
    tip.style.left = `${Math.min(Math.max(x / 3, 20), 80)}%`;
    tip.hidden = false;
  });
  graph.addEventListener('pointerleave', () => {
    tip.hidden = true;
    cross.setAttribute('visibility', 'hidden');
  });
  Object.assign(device.ui, { graph, line, range });
  return wrap;
}

function drawChart(device) {
  const { line, range, graph } = device.ui;
  if (!line) return;
  const now = Date.now();
  const points = device.points.filter((p) => now - p.at <= HISTORY_MS);
  if (!points.length) {
    line.setAttribute('d', '');
    range.textContent = '데이터 없음';
    return;
  }
  let low = Infinity;
  let high = -Infinity;
  for (const p of points) {
    low = Math.min(low, p.value);
    high = Math.max(high, p.value);
  }
  const span = high - low || 1;
  let d = '';
  let previous = 0;
  for (const p of points) {
    const x = 300 * (1 - (now - p.at) / HISTORY_MS);
    const y = high === low ? 24 : 44 - (40 * (p.value - low)) / span;
    // 15초 넘게 빈 구간은 잇지 않는다 (고장 동안의 값을 있는 것처럼 그리지 않는다)
    d += `${previous && p.at - previous <= 15000 ? 'L' : 'M'}${x.toFixed(1)} ${y.toFixed(1)}`;
    if (!previous || p.at - previous > 15000) d += 'h0.1';
    previous = p.at;
  }
  line.setAttribute('d', d);
  const [name, unit] = LABELS[device.field];
  range.textContent = `${name} ${low}~${high}${unit}`;
  graph.setAttribute('aria-label', `${device.id} ${range.textContent}`);
}

// ---- 환기장치 제어 (manager) ----

function newKey() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

function makeControl(device) {
  const row = el('div', 'control');
  const on = el('button', '', '켜기');
  const off = el('button', '', '끄기');
  on.type = off.type = 'button';
  const result = el('span', 'result');
  result.setAttribute('role', 'status');
  const send = async (action) => {
    on.disabled = off.disabled = true;
    result.textContent = `${action} 요청 중… (최대 15초)`;
    const options = {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Idempotency-Key': newKey() },
      body: JSON.stringify({ action }),
    };
    const path = `/devices/${encodeURIComponent(device.id)}/commands`;
    try {
      let body;
      try {
        body = await api(path, options);
      } catch (error) {
        if (!(error instanceof TypeError)) throw error;
        body = await api(path, options);   // 연결 오류: 같은 키로 한 번 더 (명령은 다시 나가지 않는다)
      }
      const text = {
        acked: '✓ 기기가 응답함 (acked)',
        state_confirmed: '✓ 상태 값으로 확인 (state_confirmed)',
        failed: '✕ 실패 (failed)',
      }[body.result] || body.result;
      result.textContent = `${action}: ${text} · ${timeText(Date.now())}`;
      if (body.state) {
        device.data = { ...device.data, state: body.state };
        dirty.add(device);
      }
    } catch (error) {
      if (!(error instanceof LoggedOut)) result.textContent = `✕ 오류: ${error.message}`;
    } finally {
      on.disabled = off.disabled = false;
    }
  };
  on.addEventListener('click', () => send('on'));
  off.addEventListener('click', () => send('off'));
  row.append(on, off, result);
  return row;
}

// ---- 그리기 ----

function drawDevice(device) {
  const { box, badge, values, updated } = device.ui;
  box.className = `device ${device.status}`;
  badge.className = `badge ${device.status}`;
  badge.textContent = `${STATUS_TEXT[device.status] || device.status} (${device.status})`;
  const items = [];
  if (device.type.toLowerCase() === 'imu') {
    items.push(el('span', 'muted', '낙상은 경보 목록에 표시'));
  } else if (device.data) {
    for (const [key, value] of Object.entries(device.data)) {
      const [name, unit] = LABELS[key] || [key, ''];
      const item = el('span', '', name);
      item.append(el('b', '', `${value ?? '-'}${unit}`));
      items.push(item);
    }
  } else {
    items.push(el('span', 'muted', '최근 5분 값 없음'));
  }
  values.replaceChildren(...items);
  updated.textContent = device.updatedAt ? `마지막 값 ${timeText(device.updatedAt)}` : '';
  drawChart(device);
}

function drawAlerts() {
  const list = [...alertMap.values()].sort((a, b) => b.created_at - a.created_at);
  for (const old of list.splice(MAX_ALERTS)) alertMap.delete(old.alert_id);
  $('alert-count').textContent = `최근 ${list.length}건`;
  const items = list.map((a) => {
    const item = el('li');
    item.append(
      el('div', 'kind name', `${ALERT_TEXT[a.type] || a.type} (${a.type})`),
      el('div', '', `${a.device_id} · 방 ${a.room} · ${a.message}`),
      el('div', 'updated', new Date(a.created_at).toLocaleString('ko-KR', { hour12: false })),
    );
    return item;
  });
  $('alerts').replaceChildren(...(items.length ? items : [el('li', 'empty', '경보 없음')]));
}

setInterval(() => {
  if (!token) return;
  for (const device of dirty) drawDevice(device);
  dirty.clear();
  if (alertsDirty) drawAlerts();
  alertsDirty = false;
}, RENDER_MS);

// 값이 끊겨도 그래프의 시간축은 흐르게 하고, 시계를 갱신한다
setInterval(() => {
  if (!token) return;
  $('clock').textContent = timeText(Date.now());
  for (const device of devices.values()) drawChart(device);
}, 1000);

start();
