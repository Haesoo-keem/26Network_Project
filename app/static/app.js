'use strict';
// 대시보드. 방·기기 목록과 식별값은 모두 API 응답에서 만든다.
// 서버·기기에서 온 문자열은 textContent 로만 화면에 넣는다.

const API = '/api/v1';
const HISTORY_MS = 5 * 60 * 1000;   // 그래프에 보이는 시간
const MAX_POINTS = 3000;            // 기기당 그래프 점 상한 (burst 10배에서도 5분치가 남게)
const MAX_ALERTS = 1000;            // 보관하는 경보 상한
const ALERTS_SHOWN = 3;             // 접었을 때 보이는 경보 수
const RENDER_MS = 500;              // 화면 갱신을 모아서 하는 간격
const LAYOUT_CHECK_MS = 15 * 1000;  // 방·종류가 바뀌었는지 확인하는 간격
const SVG_NS = 'http://www.w3.org/2000/svg';

const LABELS = {
  temperature: ['Temp', '°C'], humidity: ['Humidity', '%'], co2: ['CO2', 'ppm'], count: ['People', ''],
  capacity: ['Max', ''], power: ['Power', 'W'], energy: ['Total', 'Wh'], state: ['State', ''],
};
// 그래프가 없는 종류 (확대 화면에는 값 칸으로 보인다)
const INLINE_KINDS = ['door', 'vent', 'imu'];
// 센서 종류마다 다른 그림: [값 이름, 모양]
const CHARTS = {
  env: [['temperature', 'thermometer'], ['humidity', 'glass']],
  co2: [['co2', 'bars']],
  occupancy: [['count', 'number']],
  power: [['power', 'area']],
};
const CHART_W = 300;
const CHART_H = 80;
const FALL_SHOW_MS = 10 * 1000;    // 낙상이 온 뒤 빨갛게 보이는 시간
const BUCKET_MS = 10 * 1000;        // 막대 하나가 나타내는 시간
const GAP_MS = 15 * 1000;           // 이보다 오래 빈 구간은 잇지 않는다
const TEMP_MIN = 0;                 // 온도계 눈금
const TEMP_MAX = 50;
const ALERT_KINDS = ['env', 'co2', 'power', 'occupancy', 'door', 'imu'];   // 경보가 나는 센서 종류 (CONTRACT.md 5절)
const ALERT_TEXT = {
  overheat: 'Overheat', co2_high: 'High CO2', overload: 'Overload', over_capacity: 'Over limit',
  door_open_long: 'Door open', fall: 'Fall',
};

const $ = (id) => document.getElementById(id);

let session = 0;          // 로그아웃하면 올린다. 늦게 도착한 응답을 버리는 데 쓴다
let token = null;
let role = null;
let source = null;        // EventSource
let retryTimer = null;
const devices = new Map();   // device_id → 기기 상태와 화면 요소
const rooms = new Map();     // room → 요소
let alertsExpanded = false;
let filterKey = '';         // 거르기 목록을 다시 만들지 판단
const newAlerts = new Map();  // alert_id → 받은 시각 (목록에서 깜빡일 것)
const alertMap = new Map();  // alert_id → 경보
const dirty = new Set();
let alertsDirty = false;
let selected = null;               // 고른 방 (null 이면 전체 보기)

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

const hms = (ms) => new Date(ms).toTimeString().slice(0, 8);
const timeText = (ms) => new Date(ms).toLocaleTimeString('ko-KR', { hour12: false });

// ---- 로그인 ----

class LoggedOut extends Error {}

async function api(path, options = {}) {
  const mine = session;
  const headers = { Authorization: `Bearer ${token}`, ...options.headers };
  const res = await fetch(API + path, { ...options, headers });
  if (mine !== session) throw new LoggedOut();
  if (res.status === 401) {
    logout('Session expired. Please log in again.');
    throw new LoggedOut();
  }
  if (!res.ok) throw new Error(`Request failed (${res.status})`);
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
        ? 'Wrong ID or password.' : `Login failed (${res.status})`;
      return;
    }
    const body = await res.json();
    $('password').value = '';
    // 10-D3: sessionStorage (새로고침해도 유지, 탭을 닫으면 사라짐)
    sessionStorage.setItem('token', body.access_token);
    sessionStorage.setItem('role', body.role);
    start();
  } catch {
    $('login-error').textContent = 'Cannot reach the server.';
  }
});

$('alert-toggle').addEventListener('click', () => {
  alertsExpanded = !alertsExpanded;
  drawAlerts();
});
$('filter-reset').addEventListener('click', () => {
  $('filter-room').value = '';
  $('filter-type').value = '';
  drawAlerts();
});
for (const id of ['filter-room', 'filter-type']) {
  $(id).addEventListener('change', () => drawAlerts());
}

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
  newAlerts.clear();
  alertsExpanded = false;
  filterKey = '';
  $('filter-room').replaceChildren();
  $('filter-type').replaceChildren();
  dirty.clear();
  $('rooms').replaceChildren();
  $('charts').replaceChildren();
  select(null);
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
  await Promise.all([...devices.values()].filter((d) => d.kind !== 'imu').map(loadHistory));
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
  if (!INLINE_KINDS.includes(device.kind) && (stored || !device.seqs.has(seq))) {
    const points = device.points;
    if (device.seqs.has(seq)) points.splice(points.findIndex((p) => p.seq === seq), 1);
    device.seqs.add(seq);
    let i = points.length;
    while (i > 0 && points[i - 1].at > at) i -= 1;   // 이어받기·조회 결과가 섞여도 시간순
    points.splice(i, 0, { at, data, seq });
    while (points.length > MAX_POINTS) device.seqs.delete(points.shift().seq);
  }
  dirty.add(device);
}

function addAlert(a) {
  if (alertMap.has(a.alert_id)) return;
  alertMap.set(a.alert_id, a);
  alertsDirty = true;
  const device = devices.get(a.device_id);
  if (device) dirty.add(device);   // imu 칸의 최근 낙상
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
    es.addEventListener('alert', (e) => {
      const alert = JSON.parse(e.data);
      if (!alertMap.has(alert.alert_id)) {   // 이어받기로 다시 온 것은 제외
        flash(alert.device_id);
        newAlerts.set(alert.alert_id, Date.now());
        if (alert.type === 'fall') startFall(alert.device_id);
      }
      addAlert(alert);
    });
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

// 켜 둔 화면에서 기기의 방·종류가 바뀌면 처음부터 다시 그린다 (실시간 이벤트에는 방이 없다)
setInterval(() => {
  if (!token) return;
  api('/devices').then((list) => {
    const moved = list.some((d) => {
      const old = devices.get(d.device_id);
      return old && (old.room !== d.room || old.kind !== d.type.toLowerCase());
    });
    if (moved) location.reload();   // 로그인 토큰은 sessionStorage 에 남아 다시 로그인하지 않는다
  }).catch(() => {});
}, LAYOUT_CHECK_MS);

function onReading(r) {
  const device = devices.get(r.device_id);
  if (device) addReading(device, r.seq, Date.now(), r.data);
}

// 낙상이 오면 10초 동안 imu 칸을 빨갛게 한다 (서버와 시계가 달라도 되게 받은 시각 기준)
function startFall(deviceId) {
  const device = devices.get(deviceId);
  if (!device) return;
  device.fallUntil = Date.now() + FALL_SHOW_MS;
  setTimeout(() => dirty.add(device), FALL_SHOW_MS + 100);
}

// 새 경보가 온 센서의 칸을 투명한 빨강으로 세 번 깜빡인다
function flash(deviceId) {
  const device = devices.get(deviceId);
  if (!device) return;
  const red = (alpha) => ({ boxShadow: `inset 0 0 0 999px rgba(220, 60, 61, ${alpha})` });
  for (const node of [device.ui.box, device.ui.card]) {
    node.animate([red(0), red(0.4), red(0)], { duration: 600, iterations: 3 });
  }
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
  if (!(error instanceof LoggedOut)) $('load-error').textContent = `Load failed: ${error.message}`;
}

// ---- 화면 요소 ----

function insertByName(parent, map, name, node, pick) {
  const after = [...map.keys()].filter((k) => k > name).sort()[0];
  parent.insertBefore(node, after ? pick(map.get(after)) : null);
}

function ensureRoom(name) {
  let room = rooms.get(name);
  if (!room) {
    const box = el('article', 'panel room');
    box.dataset.room = name;
    // 방 칸 어디를 눌러도 고른다. 제목은 키보드로도 누를 수 있게 버튼으로 둔다
    const head = el('h2');
    const pick = el('button', 'room-name', `Room ${name}`);
    pick.type = 'button';
    pick.setAttribute('aria-pressed', 'false');
    head.append(pick);
    box.addEventListener('click', (event) => {
      if (!event.target.closest('.control')) select(name);
    });
    const sensors = el('div', 'sensors');
    const inline = el('div', 'inline');
    box.append(head, sensors, inline);
    const group = el('section', 'chart-group');
    const cards = el('div', 'cards');
    group.append(el('h3', '', `Room ${name}`), cards);
    room = { box, pick, sensors, inline, group, cards };
    insertByName($('rooms'), rooms, name, box, (r) => r.box);
    insertByName($('charts'), rooms, name, group, (r) => r.group);
    rooms.set(name, room);
  }
  return room;
}

function ensureDevice(d) {
  let device = devices.get(d.device_id);
  if (device) return device;
  const kind = d.type.toLowerCase();
  device = { id: d.device_id, kind, room: d.room, status: d.status, data: null, updatedAt: 0,
    points: [], seqs: new Set(), charts: [], ui: {} };
  const room = ensureRoom(d.room);
  const inline = INLINE_KINDS.includes(kind);
  const box = el('div');
  const head = el('span', 'device-head');
  device.ui.badge = el('span', 'badge');
  head.append(el('span', 'name', d.device_id), device.ui.badge);
  device.ui.values = el('span', 'values');
  device.ui.updated = el('span', 'updated');
  box.append(head, device.ui.values);
  // viewer 에게는 제어 버튼을 만들지 않는다 (서버의 403 은 그대로다)
  device.ui.controls = [];
  if (kind === 'vent' && role === 'manager') box.append(makeControl(device));
  box.append(device.ui.updated);
  device.ui.box = box;
  (inline ? room.inline : room.sensors).append(box);
  makeCard(device, room);
  if (kind === 'vent' && role === 'manager') device.ui.info.append(makeControl(device));
  devices.set(d.device_id, device);
  dirty.add(device);
  showSelection();
  return device;
}

// ---- 보기 선택 ----

// 방을 고르면 방들은 왼쪽 한 줄로 모이고, 오른쪽에 그 방의 그래프를 모두 보인다
function select(room) {
  const wasAll = selected === null;
  selected = room;
  const picked = rooms.get(room);
  // 어느 방을 골라도 같은 크기가 되도록, 전체 보기에서 벗어날 때의 방 크기를 기억한다
  if (wasAll && picked) {
    const main = document.querySelector('.main');
    main.style.setProperty('--room-height', `${Math.max(...[...rooms.values()].map((r) => r.box.offsetHeight))}px`);
  }
  showSelection();
}

function showSelection() {
  $('chart-title').textContent = selected === null ? 'Overview' : `Room ${selected}`;
  $('show-all').hidden = selected === null;
  document.querySelector('.main').classList.toggle('focus', selected !== null);
  for (const device of devices.values()) {
    if (selected === null || device.room === selected) drawCharts(device);
  }
  for (const [name, room] of rooms) {
    room.pick.setAttribute('aria-pressed', String(name === selected));
    room.group.hidden = selected !== null && name !== selected;
    // 카드 수에 따라 카드 크기를 정한다 (CSS)
    const count = room.cards.children.length;
    room.cards.dataset.count = String(count);
    room.box.classList.toggle('few', count <= 3);   // 센서가 적은 방은 센서 칸을 한 줄에 하나씩
    room.cards.dataset.cols = String(count <= 2 ? 1 : count <= 4 ? 2 : 3);
    room.box.classList.toggle('small', selected !== null && name !== selected);
  }
}

$('show-all').addEventListener('click', () => select(null));

// ---- 그래프 ----

function makeCard(device, room) {
  const card = el('div', 'chart-card');
  const head = el('div', 'device-head');
  device.ui.cardBadge = el('span', 'badge');
  device.ui.last = el('span', 'last');
  head.append(el('span', 'name', device.id), device.ui.last, device.ui.cardBadge);
  card.append(head);
  if (INLINE_KINDS.includes(device.kind)) {
    device.ui.info = el('div', `info-body kind-${device.kind}`);
    device.ui.cardValues = el('div', 'values');
    device.ui.info.append(device.ui.cardValues);
    card.append(device.ui.info);
  }
  device.ui.card = card;
  room.cards.append(card);
  for (const [field, shape] of CHARTS[device.kind] || []) addChart(device, field, shape);
}

const MAKERS = { thermometer: makeThermometer, glass: makeGlass, number: makeNumber };

function addChart(device, field, shape) {
  const make = MAKERS[shape];
  const chart = make ? make(field) : makePlot(device, field, shape);
  if (shape === 'thermometer' || shape === 'glass') {
    const trend = makePlot(device, field, 'line');
    trend.wrap.classList.add('mini');
    // 숫자 없이 아주 연한 눈금선만
    trend.wrap.querySelector('svg').prepend(...[0.1, 0.37, 0.64].map((r) =>
      svg('line', { class: 'grid-line', x1: 0, x2: CHART_W, y1: CHART_H * r, y2: CHART_H * r })));
    chart.wrap.append(trend.wrap);
    const gauge = chart.draw;
    chart.draw = (points, now) => { gauge(points); trend.draw(points, now); };
  }
  device.charts.push(chart);
  let parent = device.ui.card;
  if (shape === 'thermometer' || shape === 'glass') {   // 온도계와 컵은 나란히
    parent = parent.querySelector('.gauges') || parent.appendChild(el('div', 'gauges'));
  }
  parent.append(chart.wrap);
}

function drawCharts(device) {
  if (selected !== null && device.room !== selected) return;
  const now = Date.now();
  const recent = device.points.filter((p) => now - p.at <= HISTORY_MS);
  // 표에 없는 종류의 센서: 첫 숫자 값을 선 그래프로
  if (!device.charts.length && recent.length) {
    const field = Object.keys(recent[0].data).find((f) => typeof recent[0].data[f] === 'number');
    if (field) addChart(device, field, 'line');
  }
  for (const chart of device.charts) {
    const points = recent.filter((p) => typeof p.data[chart.field] === 'number')
      .map((p) => ({ at: p.at, value: p.data[chart.field], data: p.data }));
    chart.draw(points, now);
  }
}

function rangeOf(points) {
  let low = Infinity;
  let high = -Infinity;
  for (const p of points) {
    low = Math.min(low, p.value);
    high = Math.max(high, p.value);
  }
  return [low, high];
}

const xAt = (at, now) => Math.max(0, CHART_W * (1 - (now - at) / HISTORY_MS));

function gaugeText(name) {
  const now = el('b', 'reading');
  const range = el('span', 'muted');
  const text = el('div', 'gauge-text');
  text.append(el('span', '', name), now, range);
  return { text, now, range };
}

// 습도: 컵에 물이 차는 모양 (0~100%)
function makeGlass(field) {
  const [name, unit] = LABELS[field];
  const wrap = el('div', 'gauge glass');
  const graph = svg('svg', { viewBox: '0 0 120 150', role: 'img' });
  // 컵: 위(y=20) 너비 80, 아래(y=140) 너비 56
  const half = (y) => 40 - (12 * (y - 20)) / 120;
  const water = svg('path', { class: 'water', d: '' });
  graph.append(svg('path', { class: 'inner', d: 'M10 20L22 140H78L90 20Z' }), water);
  // 20% 마다 눈금선과 숫자
  for (let v = 20; v <= 80; v += 20) {
    const y = 140 - (120 * v) / 100;
    const label = svg('text', { class: 'tick', x: 94, y: y + 3 });
    label.textContent = `${v}%`;
    graph.append(svg('line', { class: 'mark', x1: 50 - half(y), x2: 50 + half(y), y1: y, y2: y }), label);
  }
  const inside = svg('text', { class: 'inside', x: 50, y: 87 });   // 컵 안의 현재 값
  graph.append(svg('path', { class: 'rim', d: 'M10 20L22 140H78L90 20' }), inside);
  const { text, now, range } = gaugeText(name);
  wrap.append(graph, text);
  const draw = (points) => {
    if (!points.length) {
      water.setAttribute('d', '');
      inside.textContent = '';
      now.textContent = '-';
      range.textContent = 'No data';
    } else {
      const value = points[points.length - 1].value;
      const [low, high] = rangeOf(points);
      const y = 140 - (120 * Math.min(Math.max(value, 0), 100)) / 100;
      water.setAttribute('d', `M${50 - half(y)} ${y}Q${50 - half(y) / 2} ${y - 4} 50 ${y}T${50 + half(y)} ${y}L78 140H22Z`);
      now.textContent = `${value}${unit}`;
      inside.textContent = now.textContent;
      range.textContent = `5 min\n${low}~${high}${unit}`;
    }
    graph.setAttribute('aria-label', `${name} ${now.textContent}`);
  };
  return { field, wrap, draw };
}

// 재실 인원: '인원/정원'을 둘러싼 원 그래프가 정원 대비 인원만큼 채워진다
function makeNumber(field) {
  const wrap = el('div', 'stat');
  const graph = svg('svg', { class: 'ring', viewBox: '0 0 120 120', role: 'img' });
  const length = 2 * Math.PI * 50;
  const track = svg('circle', { class: 'ring-track', cx: 60, cy: 60, r: 50 });
  const fill = svg('circle', { class: 'ring-fill', cx: 60, cy: 60, r: 50, transform: 'rotate(-90 60 60)',
    'stroke-dasharray': `0 ${length}` });   // 12시 방향부터
  const over = svg('circle', { class: 'ring-over', cx: 60, cy: 60, r: 50, transform: 'rotate(-90 60 60)',
    'stroke-dasharray': `0 ${length}` });   // 정원을 넘은 만큼 12시부터 겹쳐 칠한다
  const now = svg('text', { class: 'ring-text', x: 60, y: 74 });
  // 10% 마다 구분선. 채운 색 위에도 보이게 마지막에 그린다
  const marks = Array.from({ length: 10 }, (_, i) =>
    svg('line', { class: 'ring-mark', x1: 60, x2: 60, y1: 2, y2: 18, transform: `rotate(${i * 36} 60 60)` }));
  const label = svg('text', { class: 'ring-label', x: 60, y: 48 });
  label.textContent = 'People / Max';
  graph.append(track, fill, over, ...marks, label, now);
  wrap.append(graph);
  const draw = (points) => {
    const last = points[points.length - 1];
    const capacity = last?.data.capacity;
    const full = capacity > 0 ? Math.max(last.value / capacity, 0) : 0;
    const ratio = Math.min(full, 1);
    const excess = Math.min(Math.max(full - 1, 0), 1);
    over.setAttribute('stroke-dasharray', `${length * excess} ${length}`);
    fill.setAttribute('stroke-dasharray', `${length * ratio} ${length}`);
    now.textContent = last ? `${last.value}/${capacity ?? '-'}` : 'No data';
    graph.setAttribute('aria-label', `People ${now.textContent}`);
  };
  return { field, wrap, draw };
}

function makeThermometer(field) {
  const [name, unit] = LABELS[field];
  const wrap = el('div', 'gauge thermometer');
  const graph = svg('svg', { viewBox: '0 0 80 150', role: 'img' });
  const yOf = (v) => 112 - (100 * (Math.min(Math.max(v, TEMP_MIN), TEMP_MAX) - TEMP_MIN)) / (TEMP_MAX - TEMP_MIN);
  const fill = svg('rect', { class: 'mercury', x: 25, y: 120, width: 10, height: 0 });
  graph.append(
    svg('rect', { class: 'tube', x: 22, y: 6, width: 16, height: 120, rx: 8 }),
    svg('circle', { class: 'tube', cx: 30, cy: 130, r: 16 }),
    fill,
    svg('circle', { class: 'mercury', cx: 30, cy: 130, r: 12 }),
  );
  for (let v = TEMP_MIN; v <= TEMP_MAX; v += 10) {
    const label = svg('text', { class: 'tick', x: 52, y: yOf(v) + 3 });
    label.textContent = String(v);
    graph.append(svg('line', { class: 'base', x1: 40, x2: 48, y1: yOf(v), y2: yOf(v) }), label);
  }
  const { text, now, range } = gaugeText(name);
  wrap.append(graph, text);
  const draw = (points) => {
    if (!points.length) {
      fill.setAttribute('height', 0);
      now.textContent = '-';
      range.textContent = 'No data';
    } else {
      const value = points[points.length - 1].value;
      const [low, high] = rangeOf(points);
      fill.setAttribute('y', yOf(value));
      fill.setAttribute('height', 125 - yOf(value));
      now.textContent = `${value}${unit}`;
      range.textContent = `5 min\n${low}~${high}${unit}`;
    }
    graph.setAttribute('aria-label', `${name} ${now.textContent}`);
  };
  return { field, wrap, draw };
}

// shape: line(선) · area(면적) · bars(10초 평균 막대)
function makePlot(device, field, shape) {
  const [name, unit] = LABELS[field] || [field, ''];
  const wrap = el('div', `chart ${shape}`);
  const graph = svg('svg', { viewBox: `0 0 ${CHART_W} ${CHART_H}`, preserveAspectRatio: 'none', role: 'img' });
  const area = svg('path', { class: 'area', d: '' });
  const line = svg('path', { class: 'line', d: '' });
  const cross = svg('line', { class: 'cross', x1: 0, x2: 0, y1: 0, y2: CHART_H, visibility: 'hidden' });
  graph.append(svg('line', { class: 'base', x1: 0, x2: CHART_W, y1: CHART_H - 1, y2: CHART_H - 1 }), area, line, cross);
  const tip = el('div', 'tooltip');
  tip.hidden = true;
  const range = el('span');
  const caption = el('div', 'caption');
  caption.append(el('span', '', shape === 'bars' ? '5 min · 10s avg' : 'Last 5 min'), range);
  const latest = el('div', 'latest');
  wrap.append(caption, graph, latest, tip);
  let shown = [];   // 마우스로 가리킬 수 있는 점

  const draw = (points, now) => {
    if (!points.length) {
      shown = [];
      area.setAttribute('d', '');
      line.setAttribute('d', '');
      range.textContent = `${name}: no data`;
      latest.textContent = '';
      return;
    }
    const [low, high] = rangeOf(points);
    // 선 그래프만 최솟값~최댓값을 꽉 채우고, 나머지는 0 부터 그린다
    const floor = shape === 'line' ? low : Math.min(0, low);
    const ceil = high;
    const span = ceil - floor || 1;
    const yOf = (v) => (ceil === floor ? CHART_H / 2 : CHART_H - 4 - ((CHART_H - 12) * (v - floor)) / span);
    let d = '';
    let fill = '';
    if (shape === 'bars') {
      const buckets = new Map();
      for (const p of points) {
        const key = Math.floor(p.at / BUCKET_MS);
        const bucket = buckets.get(key) || { sum: 0, count: 0 };
        bucket.sum += p.value;
        bucket.count += 1;
        buckets.set(key, bucket);
      }
      const width = (CHART_W * BUCKET_MS) / HISTORY_MS;
      shown = [];
      for (const [key, bucket] of buckets) {
        const value = Math.round(bucket.sum / bucket.count);
        const at = (key + 0.5) * BUCKET_MS;
        const x = CHART_W * (1 - (now - key * BUCKET_MS) / HISTORY_MS);
        const left = Math.max(0, x + 1);
        const right = Math.min(CHART_W, x + width - 1);
        if (right <= left) continue;
        fill += `M${left.toFixed(1)} ${CHART_H - 1}V${yOf(value).toFixed(1)}H${right.toFixed(1)}V${CHART_H - 1}Z`;
        shown.push({ at, value });
      }
    } else {
      shown = points;
      let previous = null;
      let start = 0;
      const close = () => {
        if (previous) fill += `V${CHART_H - 1}H${start.toFixed(1)}Z`;
      };
      for (const p of points) {
        const x = xAt(p.at, now);
        const y = yOf(p.value).toFixed(1);
        if (previous && p.at - previous.at <= GAP_MS) {
          const step = `L${x.toFixed(1)} ${y}`;
          d += step;
          fill += step;
        } else {
          close();
          start = x;
          d += `M${x.toFixed(1)} ${y}h0.1`;
          fill += `M${x.toFixed(1)} ${y}`;
        }
        previous = p;
      }
      close();
    }
    area.setAttribute('d', shape === 'line' ? '' : fill);
    line.setAttribute('d', d);
    range.textContent = `${name} ${low}~${high}${unit}`;
    latest.textContent = `Latest: ${points[points.length - 1].value}${unit}`;
    graph.setAttribute('aria-label', `${device.id} ${range.textContent}`);
  };

  graph.addEventListener('pointermove', (e) => {
    const rect = graph.getBoundingClientRect();
    const at = Date.now() - HISTORY_MS * (1 - (e.clientX - rect.left) / rect.width);
    let best = null;
    for (const p of shown) if (!best || Math.abs(p.at - at) < Math.abs(best.at - at)) best = p;
    if (!best) return;
    const x = xAt(best.at, Date.now());
    cross.setAttribute('x1', x);
    cross.setAttribute('x2', x);
    cross.setAttribute('visibility', 'visible');
    tip.replaceChildren(el('b', '', `${best.value}${unit}`), el('span', '', `${name} · ${hms(best.at)}`));
    tip.hidden = false;
    // 세로선 맨 위에 올려서 선·그래프와 겹치지 않게 한다
    const box = wrap.getBoundingClientRect();
    const half = tip.offsetWidth / 2;
    const left = rect.left - box.left + (x / CHART_W) * rect.width;
    tip.style.left = `${Math.min(Math.max(left, half + 4 - box.left), window.innerWidth - box.left - half - 4)}px`;   // 선의 가운데, 창 밖으로만 안 나가게
    tip.style.top = `${rect.top - box.top - 3}px`;
  });
  graph.addEventListener('pointerleave', () => {
    tip.hidden = true;
    cross.setAttribute('visibility', 'hidden');
  });
  return { field, wrap, draw };
}

// ---- 환기장치 제어 (manager) ----

function newKey() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

function makeControl(device) {
  const row = el('div', 'control');
  const on = el('button', 'on', 'ON');
  const off = el('button', 'off', 'OFF');
  on.type = off.type = 'button';
  const result = el('span', 'result');
  result.setAttribute('role', 'status');
  device.ui.controls.push({ on, off, result });
  const busy = (value) => { for (const c of device.ui.controls) c.on.disabled = c.off.disabled = value; };
  const tell = (text) => { for (const c of device.ui.controls) c.result.textContent = text; };
  const send = async (action) => {
    busy(true);
    tell(`${action.toUpperCase()}: sending… (max 15s)`);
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
        acked: '✓ Acked',
        state_confirmed: '✓ State confirmed',
        failed: '✕ Failed',
      }[body.result] || body.result;
      tell(`${action.toUpperCase()}: ${text} · ${hms(Date.now())}`);
      if (body.state) {
        device.data = { ...device.data, state: body.state };
        dirty.add(device);
      }
    } catch (error) {
      if (!(error instanceof LoggedOut)) tell(`✕ Error: ${error.message}`);
    } finally {
      busy(false);
    }
  };
  on.addEventListener('click', () => send('on'));
  off.addEventListener('click', () => send('off'));
  const toggle = el('div', 'switch');
  toggle.append(on, off);
  row.append(toggle, result);
  return row;
}

// ---- 그리기 ----

function drawDevice(device) {
  const { box, badge, values, updated } = device.ui;
  const inline = INLINE_KINDS.includes(device.kind);
  box.className = `device ${inline ? `fixed kind-${device.kind}` : 'sensor'} ${device.status}`;
  const marks = [badge, device.ui.cardBadge].filter(Boolean);
  for (const mark of marks) {
    mark.className = `badge ${device.status}`;
    mark.textContent = device.status;
  }
  device.ui.card.className = `chart-card ${inline ? 'info' : ''} ${device.status}`;
  if (device.kind === 'vent') {
    for (const node of [box, device.ui.card]) {
      node.classList.toggle('running', device.data?.state === 'on');
      node.classList.toggle('stopped', device.data?.state === 'off');
    }
  }
  const items = [];
  if (device.kind === 'imu') {
    // drawFall 에서 채운다
  } else if (device.data) {
    let entries = Object.entries(device.data).filter(([key]) => key !== 'last_cmd');   // 명령 ID 는 보이지 않는다
    if (device.kind === 'door') items.push(doorPicture(device.data.state));
    // 재실 인원은 '인원/정원' 한 줄로
    if (device.kind === 'occupancy') {
      const { count, capacity } = device.data;
      entries = [['count', `${count ?? '-'}/${capacity ?? '-'}`]];
    }
    for (const [key, value] of entries) {
      const [name, unit] = LABELS[key] || [key, ''];
      const item = el('span', '', name);
      item.append(el('b', '', `${value ?? '-'}${unit}`));
      items.push(item);
    }
  } else {
    items.push(el('span', 'muted', 'No data (5 min)'));
  }
  if (device.kind !== 'imu') values.replaceChildren(...items);
  const time = device.updatedAt ? new Date(device.updatedAt).toTimeString().slice(0, 8) : '';
  updated.textContent = time ? `last: ${time}` : '';
  device.ui.last.textContent = time ? `last: ${time}` : '';
  if (device.kind === 'imu') {
    drawFall(device);
  } else if (inline) {
    device.ui.cardValues.replaceChildren(...items.map((item) => item.cloneNode(true)));
  }
  drawCharts(device);
}

// 문 그림: open 이면 열린 문, 아니면 닫힌 문
function doorPicture(state) {
  const open = state === 'open';
  const graph = svg('svg', { class: 'door-picture', viewBox: '0 0 60 80', role: 'img', 'aria-label': open ? 'Open door' : 'Closed door' });
  if (open) {
    graph.append(
      svg('rect', { class: 'opening', x: 10, y: 6, width: 40, height: 68 }),
      svg('path', { class: 'leaf', d: 'M50 6L28 14V79L50 74Z' }),
      svg('circle', { class: 'knob', cx: 33, cy: 46, r: 2.5 }),
    );
  } else {
    graph.append(
      svg('rect', { class: 'leaf', x: 10, y: 6, width: 40, height: 68 }),
      svg('circle', { class: 'knob', cx: 17, cy: 42, r: 2.5 }),
    );
  }
  graph.append(svg('path', { class: 'frame', d: 'M8 76V4H52V76M2 76H58' }));
  return graph;
}

// imu 는 측정값을 실시간으로 받지 않으므로 낙상 경보로 상태를 보인다.
// 방 칸에는 가장 최근 기록 하나, 큰 칸에는 최근 2건. 낙상 직후에는 빨갛게 표시한다
function drawFall(device) {
  const falls = [...alertMap.values()].filter((a) => a.device_id === device.id && a.type === 'fall')
    .sort((a, b) => b.created_at - a.created_at);
  const active = Date.now() < (device.fallUntil || 0);
  for (const node of [device.ui.box, device.ui.card]) node.classList.toggle('alarm', active);
  const record = (a, i) => {
    const node = el('span', i === 0 ? 'record newest' : 'record', `${hms(a.created_at)} · Accel `);
    node.append(el('span', 'g', alertValue(a)));   // 값만 따로 색을 줄 수 있게
    return node;
  };
  const state = () => (active ? [el('span', 'fall-state on', 'Fall detected')] : []);
  const empty = () => el('span', 'muted', 'No falls');
  const last = falls[0];
  device.ui.values.replaceChildren(...state(), ...(last
    ? [el('span', '', `Last fall ${hms(last.created_at)}`), el('span', '', 'Accel '), ] : [empty()]));
  if (last) device.ui.values.lastChild.append(el('b', '', alertValue(last)));
  const log = el('span', 'fall-log');
  log.append(...(falls.length ? [el('span', 'muted', 'Recent falls'), ...falls.slice(0, 2).map(record)] : [empty()]));
  device.ui.cardValues.replaceChildren(...state(), log);
}

// 서버의 경보 설명(한글)에서 값만 뽑는다
function alertValue(a) {
  const n = a.message.match(/\d+(?:\.\d+)?/g) || [];
  if (a.type === 'over_capacity') return `${n[0]}/${n[1]}`;
  const unit = { overheat: '°C', co2_high: 'ppm', overload: 'W', fall: 'g' }[a.type];
  return unit ? `${n[n.length - 1]}${unit}` : '';
}

function fillSelect(select, all, values, label) {
  const keep = select.value;
  select.replaceChildren(...[['', all], ...values.map((v) => [v, label(v)])].map(([value, text]) => {
    const option = el('option', '', text);
    option.value = value;
    return option;
  }));
  select.value = values.includes(keep) ? keep : '';
}

// 방·센서 종류 거르기 목록. 열려 있는 목록이 닫히지 않게 내용이 바뀔 때만 다시 만든다
function fillFilters() {
  const kinds = [...new Set([...devices.values()].map((d) => d.kind))].filter((k) => ALERT_KINDS.includes(k)).sort();
  const names = [...rooms.keys()].sort();
  const key = `${names.join(',')}|${kinds.join(',')}`;
  if (key === filterKey) return;
  filterKey = key;
  fillSelect($('filter-room'), 'All rooms', names, (v) => `Room ${v}`);
  fillSelect($('filter-type'), 'All sensors', kinds, (v) => v);
}

function drawAlerts() {
  const all = [...alertMap.values()].sort((a, b) => b.created_at - a.created_at);
  for (const old of all.splice(MAX_ALERTS)) alertMap.delete(old.alert_id);
  $('alert-count').textContent = `${all.length} total`;
  $('alert-filters').hidden = !alertsExpanded;
  $('alert-toggle').hidden = all.length <= ALERTS_SHOWN;
  $('alert-toggle').textContent = alertsExpanded ? 'Show less' : 'Show all';
  $('alert-toggle').setAttribute('aria-expanded', String(alertsExpanded));
  let list = all.slice(0, ALERTS_SHOWN);
  if (alertsExpanded) {
    fillFilters();
    const room = $('filter-room').value;
    const kind = $('filter-type').value;
    list = all.filter((a) => (!room || a.room === room) && (!kind || devices.get(a.device_id)?.kind === kind));
  }
  const items = list.map((a) => {
    const item = el('li');
    const at = new Date(a.created_at);
    item.append(
      el('div', 'kind name', ALERT_TEXT[a.type] || a.type),
      el('div', '', [a.device_id, `Room ${a.room}`, alertValue(a)].filter(Boolean).join(' · ')),
      el('div', 'updated', `${at.getMonth() + 1}/${at.getDate()} ${hms(a.created_at)}`),
    );
    return item;
  });
  $('alerts').replaceChildren(...(items.length ? items : [el('li', 'empty', 'No alerts')]));
  // 새로 온 경보는 센서 칸과 같이 세 번 깜빡인다. 도중에 목록을 다시 그려도 이어서 깜빡인다
  list.forEach((a, i) => {
    const elapsed = Date.now() - (newAlerts.get(a.alert_id) ?? 0);
    if (elapsed >= 1800) {
      newAlerts.delete(a.alert_id);
      return;
    }
    const red = (alpha) => ({ backgroundColor: `rgba(220, 60, 61, ${alpha})` });
    items[i].animate([red(0), red(0.14), red(0)], { duration: 600, iterations: 3 }).currentTime = elapsed;
  });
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
  for (const device of devices.values()) if (device.ui.card) drawCharts(device);
}, 1000);

start();
