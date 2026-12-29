/**
 * 阶段 3 统一验收：真实 Chrome（CDP 直连）+ 单端口 8000 全流程 E2E（验收标准 J.1 / J.2 / J.3）。
 *
 * 运行前提（由外层 PowerShell 驱动）：
 *  - 单端口 8000 已启动（临时 DVDS_HOME，托管 frontend/dist 最新构建产物与 API）
 *  - 真实 Google Chrome 已以 --remote-debugging-port=<CDP_PORT> 启动
 *
 * 环境变量：
 *  APP_PORT, CDP_PORT, E2E_TMP, E2E_PROJ_DIR, E2E_SAVEAS_DIR, E2E_SHOT_DIR, E2E_ASSETS_DIR, E2E_PYTHON
 */
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { spawnSync } from 'node:child_process';

const APP_PORT = Number(process.env.APP_PORT || 8000);
const CDP_PORT = Number(process.env.CDP_PORT || 9333);
const BASE = `http://127.0.0.1:${APP_PORT}`;
const TMP = process.env.E2E_TMP;
const PROJ = process.env.E2E_PROJ_DIR;
const SAVEAS = process.env.E2E_SAVEAS_DIR;
const SHOT_DIR = process.env.E2E_SHOT_DIR;
const ASSETS_DIR = process.env.E2E_ASSETS_DIR;
const PYTHON = process.env.E2E_PYTHON;

fs.mkdirSync(SHOT_DIR, { recursive: true });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const results = [];
let ws = null;
let nextId = 1;
const pending = new Map();
const uncaughtExceptions = [];
const consoleErrors = [];

function record(step, ok, detail) {
  results.push({ step, ok: Boolean(ok), detail, at: new Date().toISOString() });
  try {
    fs.writeFileSync(path.join(TMP, 'e2e_progress.json'), JSON.stringify({ results, uncaughtExceptions, consoleErrors }, null, 2), 'utf8');
  } catch {}
  console.log(`${ok ? '[PASS]' : '[FAIL]'} ${step} :: ${typeof detail === 'string' ? detail : JSON.stringify(detail).slice(0, 600)}`);
  if (!ok) throw new Error(`E2E step failed: ${step}`);
}

async function send(method, params = {}) {
  const id = nextId++;
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      pending.delete(id);
      reject(new Error(`CDP timeout: ${method}`));
    }, 30000);
    pending.set(id, {
      resolve: (v) => { clearTimeout(timer); resolve(v); },
      reject: (e) => { clearTimeout(timer); reject(e); },
    });
    ws.send(JSON.stringify({ id, method, params }));
  });
}

async function evalJs(expression) {
  const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) {
    throw new Error('Page eval exception: ' + JSON.stringify(r.exceptionDetails).slice(0, 800));
  }
  return r.result ? r.result.value : undefined;
}

async function pressKey(key, code, vk, modifiers = 0) {
  await send('Input.dispatchKeyEvent', { type: 'keyDown', key, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, modifiers });
  await sleep(30);
  await send('Input.dispatchKeyEvent', { type: 'keyUp', key, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, modifiers });
  await sleep(220);
}

async function screenshot(name) {
  const r = await send('Page.captureScreenshot', { format: 'png' });
  const p = path.join(SHOT_DIR, name);
  fs.writeFileSync(p, Buffer.from(r.data, 'base64'));
  return p;
}

async function waitFor(expr, label, timeoutMs = 15000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    const v = await evalJs(expr);
    if (v) return v;
    await sleep(200);
  }
  throw new Error('waitFor timeout: ' + label + ' expr=' + expr.slice(0, 220));
}

async function clickSelector(sel) {
  const r = await evalJs(`(async () => {
    const resolveEl = () => {
      const raw = document.querySelector(${JSON.stringify(sel)});
      if (!raw) return null;
      if (raw.classList.contains('ant-input-number') && raw.querySelector('input')) return raw;
      return raw;
    };
    for (let i = 0; i < 60; i++) {
      const el = resolveEl();
      if (el) {
        el.scrollIntoView({ block: 'center', inline: 'center' });
        await new Promise((r) => setTimeout(r, 60));
        const rect = el.getBoundingClientRect();
        const st = getComputedStyle(el);
        const w = el.closest('.ant-modal-wrap');
        const wrapOk = !w || getComputedStyle(w).display !== 'none';
        if (rect.width > 0 && rect.height > 0 && st.display !== 'none' && !el.disabled && wrapOk) {
          el.click();
          return { ok: true };
        }
      }
      await new Promise((res) => setTimeout(res, 100));
    }
    return { err: 'not visible or missing' };
  })()`);
  if (!r || r.err) throw new Error('clickSelector failed: ' + sel + ' ' + JSON.stringify(r));
  await sleep(200);
}

async function clickByText({ selector = 'button', text, exact = true, inModal = false }) {
  const r = await evalJs(`(async () => {
    const norm = (s) => String(s || '').replace(/\\s+/g, '');
    const want = norm(${JSON.stringify(text)});
    const exact = ${exact};
    for (let attempt = 0; attempt < 50; attempt++) {
      let roots = [];
      if (${inModal}) {
        roots = Array.from(document.querySelectorAll('.ant-modal-content')).filter((m) => m.getBoundingClientRect().width > 0 && getComputedStyle(m.closest('.ant-modal-wrap')).display !== 'none');
        roots = roots.slice(-1);
      } else {
        roots = [document.body];
      }
      for (const root of roots) {
        const els = Array.from(root.querySelectorAll(${JSON.stringify(selector)})).filter((el) => {
          const rect = el.getBoundingClientRect();
          const st = getComputedStyle(el);
          if (rect.width <= 0 || rect.height <= 0 || st.display === 'none' || st.visibility === 'hidden' || el.disabled) return false;
          if (!${inModal}) {
            const w = el.closest('.ant-modal-wrap');
            if (w && getComputedStyle(w).display !== 'none') return false;
            const pop = el.closest('.ant-popover');
            if (pop && pop.getBoundingClientRect().width === 0) return false;
          }
          return true;
        });
        const found = els.filter((el) => {
          const t = norm(el.innerText || el.textContent);
          return exact ? t === want : t.includes(want);
        });
        if (found.length > 0) {
          found[0].scrollIntoView({ block: 'center' });
          found[0].click();
          return { ok: true, label: found[0].innerText.trim() };
        }
      }
      await new Promise((res) => setTimeout(res, 100));
    }
    return null;
  })()`);
  if (!r || !r.ok) throw new Error(`clickByText not found: ${text} selector=${selector} inModal=${inModal}`);
  await sleep(200);
  return r.label;
}

async function clickModalFooter(textList) {
  const pos = await evalJs(`(async () => {
    const norm = (s) => String(s || '').replace(/\\s+/g, '');
    const wants = ${JSON.stringify(textList)}.map(norm);
    for (let attempt = 0; attempt < 60; attempt++) {
      const modals = Array.from(document.querySelectorAll('.ant-modal-content')).filter((m) => {
        const r = m.getBoundingClientRect();
        return r.width > 0 && getComputedStyle(m.closest('.ant-modal-wrap')).display !== 'none';
      });
      const m = modals[modals.length - 1];
      if (m) {
        const btns = Array.from(m.querySelectorAll('.ant-modal-footer button, .ant-modal-confirm-btns button')).filter((b) => b.getBoundingClientRect().width > 0);
        for (const w of wants) {
          const b = btns.find((x) => norm(x.innerText) === w && !x.disabled) || btns.find((x) => norm(x.innerText).includes(w) && !x.disabled);
          if (b) { b.click(); return { ok: true, label: b.innerText }; }
        }
      }
      await new Promise((res) => setTimeout(res, 100));
    }
    return { err: 'button not found in visible modal' };
  })()`);
  if (!pos || pos.err) throw new Error('clickModalFooter failed ' + JSON.stringify(pos) + ' wanted ' + JSON.stringify(textList));
  await sleep(500);
  return pos.label;
}

async function closeVisibleModal() {
  const r = await evalJs(`(() => {
    const modals = Array.from(document.querySelectorAll('.ant-modal-content')).filter((m) => m.getBoundingClientRect().width > 0 && getComputedStyle(m.closest('.ant-modal-wrap')).display !== 'none');
    const m = modals[modals.length - 1];
    if (!m) return null;
    const txt = m.innerText;
    const b = m.querySelector('.ant-modal-footer button.ant-btn-primary, .ant-modal-confirm-btns button.ant-btn-primary, .ant-modal-footer button, .ant-modal-confirm-btns button') || m.querySelector('.ant-modal-close');
    if (b) b.click();
    return txt;
  })()`);
  await sleep(500);
  return r;
}

async function visibleModalText() {
  return evalJs(`(() => {
    const modals = Array.from(document.querySelectorAll('.ant-modal-content')).filter((m) => m.getBoundingClientRect().width > 0 && getComputedStyle(m.closest('.ant-modal-wrap')).display !== 'none');
    const m = modals[modals.length - 1];
    return m ? m.innerText : '';
  })()`);
}

function resolveInputJs(sel) {
  return `(() => { const raw = document.querySelector(${JSON.stringify(sel)}); if (!raw) return null; return raw.tagName === 'INPUT' ? raw : (raw.querySelector('input') || raw); })()`;
}

async function setInput(sel, value) {
  const r = await evalJs(`(() => {
    const el = ${resolveInputJs(sel)};
    if (!el) {
      const prefix = ${JSON.stringify(sel)}.split('[')[0];
      const nearby = Array.from(document.querySelectorAll('[data-testid]')).map((n) => n.getAttribute('data-testid')).filter((t) => t.includes('override') || t.includes('em-')).slice(0, 30);
      const anyTest = document.querySelectorAll('[data-testid]').length;
      return { err: 'not found ${sel}', totalTestIds: anyTest, nearby, allMatchTag: Array.from(document.querySelectorAll('[data-testid]')).filter((n) => n.getAttribute('data-testid').startsWith('em-')).slice(0, 12).map((n) => n.tagName + ':' + n.outerHTML.slice(0, 180)) };
    }
    el.scrollIntoView({ block: 'center', inline: 'center' });
    el.focus();
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, ${JSON.stringify(String(value))});
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return { value: el.value };
  })()`);
  if (r && r.err) throw new Error(`setInput failed ${sel}: ${JSON.stringify(r)}`);
  await sleep(180);
  await evalJs(`(() => { const el = ${resolveInputJs(sel)}; if (el) { el.dispatchEvent(new Event('change', { bubbles: true })); el.blur(); } return true; })()`);
  await sleep(160);
  return getVal(sel);
}

async function getVal(sel) {
  return evalJs(`(() => { const el = ${resolveInputJs(sel)}; return el ? el.value : undefined; })()`);
}

async function selectAntOption(selectTestId, optionTextIncludes) {
  const r = await evalJs(`(async () => {
    const wrap = document.querySelector('[data-testid="${selectTestId}"]');
    const s = wrap ? (wrap.classList.contains('ant-select') ? wrap.querySelector('.ant-select-selector') : wrap.querySelector('.ant-select-selector')) : null;
    if (!s) return { err: 'selector missing' };
    s.scrollIntoView({ block: 'center' });
    s.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true, view: window }));
    await new Promise((res) => setTimeout(res, 500));
    const opts = Array.from(document.querySelectorAll('.ant-select-dropdown:not(.ant-select-dropdown-hidden) .ant-select-item-option'));
    const target = opts.find((o) => o.innerText.includes(${JSON.stringify(optionTextIncludes)}));
    if (!target) return { err: 'option missing', opts: opts.map((o) => o.innerText) };
    target.click();
    await new Promise((res) => setTimeout(res, 380));
    return { ok: true };
  })()`);
  if (!r || !r.ok) throw new Error('selectAntOption failed: ' + selectTestId + ' ' + JSON.stringify(r));
  await sleep(150);
}

async function selectAntValueExact(selectTestId, valueStr) {
  // 通过点击选项文本（option 的 title 或文本等于 valueStr）选择精确值
  const r = await evalJs(`(async () => {
    const wrap = document.querySelector('[data-testid="${selectTestId}"]');
    const s = wrap ? wrap.querySelector('.ant-select-selector') : null;
    if (!s) return { err: 'selector missing' };
    s.scrollIntoView({ block: 'center' });
    s.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true, view: window }));
    await new Promise((res) => setTimeout(res, 450));
    const opts = Array.from(document.querySelectorAll('.ant-select-dropdown:not(.ant-select-dropdown-hidden) .ant-select-item-option'));
    const target = opts.find((o) => o.getAttribute('title') === ${JSON.stringify(valueStr)} || o.innerText.trim().startsWith(${JSON.stringify(valueStr)}));
    if (!target) return { err: 'option missing', opts: opts.map((o) => o.innerText) };
    target.click();
    await new Promise((res) => setTimeout(res, 350));
    return { ok: true };
  })()`);
  if (!r || !r.ok) throw new Error('selectAntValueExact failed: ' + selectTestId + ' ' + JSON.stringify(r));
  await sleep(150);
}

async function uploadToInputNearTestId(testId, filePath) {
  const ok = await evalJs(`(() => {
    const btn = document.querySelector('[data-testid="${testId}"]');
    if (!btn) return 'btn missing';
    const wrap = btn.closest('.ant-upload') || btn.parentElement;
    const input = wrap ? wrap.querySelector('input[type="file"]') : null;
    if (!input) return 'input missing';
    input.id = 'e2e-file-${testId}';
    return 'ok';
  })()`);
  if (ok !== 'ok') throw new Error('uploadToInputNearTestId ' + testId + ': ' + ok);
  const doc = await send('DOM.getDocument', { depth: 1 });
  const q = await send('DOM.querySelector', { nodeId: doc.root.nodeId, selector: `#e2e-file-${testId}` });
  if (!q.nodeId) throw new Error('DOM.querySelector nodeId=0 for input');
  await send('DOM.setFileInputFiles', { nodeId: q.nodeId, files: [filePath] });
  await sleep(500);
}

async function openTopMenuItem(label) {
  const pos = await evalJs(`(() => {
    const sub = Array.from(document.querySelectorAll('.ant-menu-horizontal > li.ant-menu-submenu')).find((x) => x.innerText.trim() === '文件');
    if (!sub) return null;
    const r = sub.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  })()`);
  if (!pos) throw new Error('horizontal 文件 submenu not found');
  await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: pos.x, y: pos.y });
  await sleep(900);
  const clicked = await evalJs(`(() => {
    const it = Array.from(document.querySelectorAll('.ant-menu-item')).find((x) => x.getBoundingClientRect().width > 0 && x.innerText.includes(${JSON.stringify(label)}) && !x.closest('.ant-layout-sider'));
    if (it) { it.click(); return it.innerText; }
    return null;
  })()`);
  if (!clicked) throw new Error('popup submenu item not found: ' + label);
  await sleep(500);
}

async function clickNav(label) {
  await clickByText({ selector: '.ant-layout-sider .ant-menu-item', text: label, exact: true });
  await sleep(550);
}

async function clickMotionTab(label) {
  await clickByText({ selector: '.ant-tabs-tab-btn', text: label, exact: true });
  await sleep(600);
}

async function apiJson(method, pathStr, body) {
  const res = await fetch(`${BASE}${pathStr}`, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const txt = await res.text();
  let json = null;
  try { json = JSON.parse(txt); } catch { json = { raw: txt }; }
  return { status: res.status, body: json };
}

function sha256File(p) {
  return crypto.createHash('sha256').update(fs.readFileSync(p)).digest('hex');
}

function findDbFile(dir) {
  const files = fs.readdirSync(dir).filter((f) => f.endsWith('.db') || f.endsWith('.sqlite3') || f.endsWith('.sqlite'));
  if (!files.length) throw new Error('project sqlite file not found in ' + dir);
  return path.join(dir, files[0]);
}

function dbQuery(dbPath, sql, params = []) {
  const pyCode = [
    'import sys, json, sqlite3',
    'req = json.loads(sys.stdin.read())',
    'conn = sqlite3.connect("file:" + req["db"].replace("\\\\", "/") + "?mode=ro", uri=True, timeout=10)',
    'conn.execute("PRAGMA query_only=ON")',
    'cur = conn.execute(req["sql"], req["params"])',
    'rows = cur.fetchall()',
    'conn.close()',
    'print(json.dumps(rows, ensure_ascii=False))',
  ].join('\n');
  const res = spawnSync(PYTHON, ['-X', 'utf8', '-c', pyCode], {
    input: JSON.stringify({ db: dbPath, sql, params }),
    encoding: 'utf-8',
    timeout: 20000,
  });
  if (res.status !== 0) throw new Error('dbQuery failed: ' + res.stderr);
  return JSON.parse(res.stdout.trim());
}

async function canvasVisualHash() {
  return evalJs(`(() => {
    const hosts = Array.from(document.querySelectorAll('[data-testid="scene-preview-canvas"]')).filter((h) => h.getBoundingClientRect().width > 0);
    const host = hosts[0];
    if (!host) return 'no-visible-canvas-host';
    const canvases = Array.from(host.querySelectorAll('canvas'));
    const c = canvases[canvases.length - 1] || host.querySelector('canvas');
    if (!c) return 'no-canvas';
    const s = c.toDataURL();
    let h = 2166136261;
    for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); }
    return (h >>> 0).toString(16) + '_' + s.length;
  })()`);
}

async function realMouseDragScenePoint(fromSceneX, fromSceneY, dxScreen, dyScreen, W, H) {
  const geom = await evalJs(`(() => {
    const host = document.querySelector('[data-testid="scene-preview-canvas"]');
    host.scrollIntoView({ block: 'center', inline: 'center' });
    const c = host.querySelector('canvas');
    const r = c.getBoundingClientRect();
    return { left: r.left, top: r.top, width: r.width, height: r.height };
  })()`);
  await sleep(200);
  const fit = Math.min(840 / W, 470 / H);
  // 相机观察点 (camX=0,camY=0) 位于画布中心 (W/2,H/2)，世界坐标 (wx,wy) 的屏幕位置 = left + (W/2 + wx - camX)*fit
  const sx = geom.left + (W / 2 + fromSceneX) * fit;
  const sy = geom.top + (H / 2 + fromSceneY) * fit;
  const ex = sx + dxScreen;
  const ey = sy + dyScreen;
  await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: sx, y: sy });
  await sleep(80);
  await send('Input.dispatchMouseEvent', { type: 'mousePressed', x: sx, y: sy, button: 'left', buttons: 1, clickCount: 1 });
  for (let s = 1; s <= 10; s++) {
    await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: sx + (dxScreen * s) / 10, y: sy + (dyScreen * s) / 10, button: 'left', buttons: 1 });
    await sleep(30);
  }
  await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: ex, y: ey, button: 'left', buttons: 0, clickCount: 1 });
  await sleep(450);
  return { sx, sy, ex, ey, fit, rect: geom };
}

async function connectCdp() {
  for (let i = 0; i < 60; i++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${CDP_PORT}/json/list`)).json();
      const page = list.find((t) => t.type === 'page' && t.url.includes(`127.0.0.1:${APP_PORT}`)) || list.find((t) => t.type === 'page');
      if (page) {
        ws = new WebSocket(page.webSocketDebuggerUrl);
        await new Promise((resolve, reject) => {
          ws.addEventListener('open', resolve, { once: true });
          ws.addEventListener('error', reject, { once: true });
        });
        ws.addEventListener('message', (ev) => {
          const msg = JSON.parse(String(ev.data));
          if (msg.id && pending.has(msg.id)) {
            const p = pending.get(msg.id);
            pending.delete(msg.id);
            if (msg.error) p.reject(new Error(JSON.stringify(msg.error)));
            else p.resolve(msg.result);
          } else if (msg.method === 'Runtime.exceptionThrown') {
            uncaughtExceptions.push(msg.params.exceptionDetails?.exception?.description || JSON.stringify(msg.params.exceptionDetails));
          } else if (msg.method === 'Runtime.consoleAPICalled' && msg.params.type === 'error') {
            consoleErrors.push(msg.params.args.map((a) => a.value ?? a.description ?? '').join(' '));
          }
        });
        return;
      }
    } catch {
      // retry
    }
    await sleep(300);
  }
  throw new Error('Cannot connect to Chrome CDP');
}

function frameToUsRationalHalfUp(frameIdx, fpsNum, fpsDen) {
  // start_us = round_half_up(frameIdx * fpsDen * 1_000_000 / fpsNum)
  const n = BigInt(frameIdx) * BigInt(fpsDen) * 1000000n;
  const d = BigInt(fpsNum);
  return Number((n * 2n + d) / (2n * d));
}

async function main() {
  await connectCdp();
  await send('Page.enable');
  await send('Runtime.enable');
  await send('DOM.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1680, height: 1000, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url: `${BASE}/#home` });
  await sleep(1800);

  // ---------- J.1 导航严格 6 项、5 真实页、video 诚实占位 ----------
  await waitFor(`document.body.innerText.includes('后端正常')`, 'backend healthy', 25000);
  const navLabels = await evalJs(`Array.from(document.querySelectorAll('.ant-layout-sider .ant-menu-item')).map((el) => el.innerText.trim())`);
  const expectedOrder = ['项目主页', '角色资产', '场景资产', '动作与表情', '视频制作', '素材库'];
  record('J1-left-nav-exact-6-order', JSON.stringify(navLabels) === JSON.stringify(expectedOrder), { navLabels, expectedOrder });

  await clickNav('视频制作');
  const videoInfo = await evalJs(`(() => {
    const mc = document.querySelector('[data-testid="main-content"]');
    const btns = Array.from(mc.querySelectorAll('button')).filter((b) => b.getBoundingClientRect().width > 0).map((b) => b.innerText.trim());
    return { text: mc.innerText, btns, tag: document.querySelector('[data-testid="placeholder-stage-tag"]')?.innerText };
  })()`);
  record('J1-video-placeholder-honest-stage5-no-dead-buttons', videoInfo.text.includes('未实现') && videoInfo.text.includes('计划阶段 5') && videoInfo.btns.every((b) => b === '返回项目主页'), { videoInfo });

  // ---------- 2. 浏览器创建项目（DB v4 / schema_version=1） ----------
  await clickNav('项目主页');
  await clickByText({ selector: 'button', text: '新建项目', exact: true });
  await waitFor(`!!document.querySelector('[data-testid="dialog-dir-input"]')`, 'create dialog');
  await setInput('[data-testid="dialog-dir-input"]', PROJ);
  await setInput('[data-testid="dialog-create-name"]', '阶段3全流程验收项目');
  await clickModalFooter(['创建并打开']);
  await waitFor(`(async () => { const r = await fetch('/api/v1/projects/current'); if (!r.ok) return false; const j = await r.json(); return j.project && j.open_directory && j.open_directory.replace(/\\\\/g, '/') === ${JSON.stringify(PROJ.replace(/\\/g, '/'))}; })()`, 'project opened via API', 25000);
  const cur0 = (await apiJson('GET', '/api/v1/projects/current')).body;
  const projectId = cur0.project.id;
  const projRevInitial = cur0.project.revision;
  const fpsNum = cur0.project.settings.fps_num;
  const fpsDen = cur0.project.settings.fps_den;
  record('I-create-project-db-v4-schema-v1', cur0.db_schema_version === 4, { projectId, db_schema_version: cur0.db_schema_version, schema_version: cur0.project.schema_version, fps: `${fpsNum}/${fpsDen}`, projW: cur0.project.settings.width, projH: cur0.project.settings.height });
  const DB_FILE = findDbFile(PROJ);

  // J.1 项目打开后逐一确认 5 个真实页组件挂载且无未实现占位
  const realPageChecks = {};
  await clickNav('项目主页');
  realPageChecks['项目主页'] = !(await evalJs(`document.querySelector('[data-testid="main-content"]')?.innerText || ''`)).includes('未实现 · 计划阶段') && !(await evalJs(`!!document.querySelector('[data-testid="placeholder-stage-tag"]')`));
  await clickNav('角色资产');
  await waitFor(`!!document.querySelector('[data-testid="character-page"]')`, 'character real page after project open', 10000);
  realPageChecks['角色资产'] = !(await evalJs(`!!document.querySelector('[data-testid="placeholder-stage-tag"]')`));
  await clickNav('场景资产');
  await waitFor(`!!document.querySelector('[data-testid="scene-assembly-page"]')`, 'scene real page after project open', 10000);
  realPageChecks['场景资产'] = !(await evalJs(`!!document.querySelector('[data-testid="placeholder-stage-tag"]')`));
  await clickNav('动作与表情');
  await waitFor(`!!document.querySelector('[data-testid="motion-expression-page"]')`, 'motion real page after project open', 10000);
  realPageChecks['动作与表情'] = !(await evalJs(`!!document.querySelector('[data-testid="placeholder-stage-tag"]')`));
  await clickNav('素材库');
  await waitFor(`!!document.querySelector('[data-testid="asset-upload-btn"]')`, 'library real page after project open', 10000);
  realPageChecks['素材库'] = !(await evalJs(`!!document.querySelector('[data-testid="placeholder-stage-tag"]')`));
  record('J1-five-real-pages-rendered-no-placeholder', Object.values(realPageChecks).every(Boolean), realPageChecks);

  // ---------- 3. 素材库 UI 上传 5 张不同尺寸/颜色 PNG ----------
  await clickNav('素材库');
  await waitFor(`!!document.querySelector('[data-testid="asset-upload-btn"]')`, 'asset upload btn');
  const imgFiles = ['scene_bg_sky.png', 'char_body_blue.png', 'face_normal_yellow.png', 'face_happy_pink.png', 'prop_orange_box.png'];
  for (let i = 0; i < imgFiles.length; i++) {
    await uploadToInputNearTestId('asset-upload-btn', path.join(ASSETS_DIR, imgFiles[i]));
    await waitFor(`(async () => { const r = await fetch('/api/v1/projects/${projectId}/assets?asset_type=image&limit=50'); const j = await r.json(); return (j.items || []).length >= ${i + 1}; })()`, `asset ${i + 1} imported`, 20000);
    await sleep(300);
  }
  const assetsRes = await apiJson('GET', `/api/v1/projects/${projectId}/assets?asset_type=image&limit=50`);
  const aItems = assetsRes.body.items || [];
  const bgAsset = aItems.find((a) => a.name.includes('scene_bg_sky'));
  const bodyAsset = aItems.find((a) => a.name.includes('char_body_blue'));
  const faceAAsset = aItems.find((a) => a.name.includes('face_normal_yellow'));
  const faceBAsset = aItems.find((a) => a.name.includes('face_happy_pink'));
  const propAsset = aItems.find((a) => a.name.includes('prop_orange_box'));
  record('C-upload-5-real-images-via-library-ui', Boolean(bgAsset && bodyAsset && faceAAsset && faceBAsset && propAsset && aItems.length === 5), { count: aItems.length, ids: { bg: bgAsset?.asset_id, body: bodyAsset?.asset_id, faceA: faceAAsset?.asset_id, faceB: faceBAsset?.asset_id, prop: propAsset?.asset_id } });

  // ---------- 4. 角色页组装身体 + 面部部件并手动保存 ----------
  await clickNav('角色资产');
  await clickSelector('[data-testid="create-character-btn"]');
  await setInput('[data-testid="new-character-name-input"]', '主角阿斗');
  await setInput('[data-testid="new-character-lod-input"]', 'lod0');
  await clickModalFooter(['确定']);
  await waitFor(`document.querySelector('[data-testid="character-name-input"]')?.value === '主角阿斗'`, 'character opened');
  await clickSelector('[data-testid="open-asset-picker-btn"]');
  await waitFor(`!!document.querySelector('[data-testid="add-asset-part-${bodyAsset.asset_id}"]')`, 'asset picker cards');
  await clickSelector(`[data-testid="add-asset-part-${bodyAsset.asset_id}"]`);
  await sleep(250);
  await clickSelector(`[data-testid="add-asset-part-${faceAAsset.asset_id}"]`);
  await sleep(250);
  await clickSelector('[data-testid="finish-add-parts-btn"]');
  await sleep(400);
  await clickSelector('[data-testid="save-character-btn"]');
  await waitFor(`document.querySelector('[data-testid="character-revision-tag"]')?.innerText.includes('r2')`, 'character saved r2', 20000);
  const charList = (await apiJson('GET', `/api/v1/projects/${projectId}/characters?limit=50`)).body.items || [];
  const charId = charList[0].character_id;
  const charDetail0 = (await apiJson('GET', `/api/v1/projects/${projectId}/characters/${charId}`)).body;
  const faceCompId = charDetail0.components.find((c) => c.asset_id === faceAAsset.asset_id).component_id;
  const charRevAfterCreate = charDetail0.revision;
  record('E-character-assembled-2-parts-saved-r2', charDetail0.components.length === 2 && charRevAfterCreate === 2, { charId, charRev: charRevAfterCreate, faceCompId });

  // ---------- 5. 表情映射 happy(换图+旋转) / sad(位移覆盖) 保存 + 画布视觉切换 + 角色 revision 不变 ----------
  await clickNav('动作与表情');
  await clickMotionTab('角色表情映射');
  await waitFor(`document.querySelector('[data-testid="em-char-revision-tag"]')?.innerText.includes('r2')`, 'em target character loaded r2', 15000);
  await selectAntValueExact('em-edit-expression-select', 'happy');
  await selectAntOption(`em-asset-select-${faceCompId}`, faceBAsset.name);
  await setInput(`[data-testid="em-override-rot-${faceCompId}"]`, 15);
  await clickSelector('[data-testid="save-expression-map-btn"]');
  await waitFor(`document.querySelector('[data-testid="em-revision-tag"]')?.innerText.includes('r1')`, 'happy em saved r1', 15000);
  await selectAntValueExact('em-preview-expression-select', 'normal');
  await sleep(700);
  const normalHash = await canvasVisualHash();
  const normalFaceAsset = await evalJs(`document.querySelector('[data-testid="em-preview-comp"][data-comp-id="${faceCompId}"]')?.getAttribute('data-asset-id')`);
  await selectAntValueExact('em-preview-expression-select', 'happy');
  await sleep(700);
  const happyHash = await canvasVisualHash();
  const happyFaceAsset = await evalJs(`document.querySelector('[data-testid="em-preview-comp"][data-comp-id="${faceCompId}"]')?.getAttribute('data-asset-id')`);
  await screenshot('01_em_happy_override_preview.png');

  await selectAntValueExact('em-edit-expression-select', 'sad');
  await setInput(`[data-testid="em-override-x-${faceCompId}"]`, -24);
  await clickSelector('[data-testid="save-expression-map-btn"]');
  await waitFor(`document.querySelector('[data-testid="em-revision-tag"]')?.innerText.includes('r2')`, 'sad em saved r2', 15000);
  await selectAntValueExact('em-preview-expression-select', 'sad');
  await sleep(700);
  const sadHash = await canvasVisualHash();
  const sadFaceAsset = await evalJs(`document.querySelector('[data-testid="em-preview-comp"][data-comp-id="${faceCompId}"]')?.getAttribute('data-asset-id')`);
  await screenshot('02_em_sad_override_preview.png');

  const charAfterEm = (await apiJson('GET', `/api/v1/projects/${projectId}/characters/${charId}`)).body;
  const emRefCount = dbQuery(DB_FILE, "SELECT COUNT(*) FROM asset_references WHERE source_type='expression_part' AND target_asset_id=?", [faceBAsset.asset_id])[0][0];
  record('F-em-happy-sad-saved-preview-changes-canvas-and-char-rev-unchanged',
    normalFaceAsset === faceAAsset.asset_id && happyFaceAsset === faceBAsset.asset_id && sadFaceAsset === faceAAsset.asset_id &&
    normalHash !== happyHash && happyHash !== sadHash && normalHash !== sadHash &&
    charAfterEm.revision === charRevAfterCreate && emRefCount >= 1,
    { normalFaceAsset, happyFaceAsset, sadFaceAsset, normalHash, happyHash, sadHash, charRev: charAfterEm.revision, expressionPartRefRows: emRefCount });

  // ---------- 6. 场景页：新建场景继承项目尺寸、加节点、真实鼠标拖动只改草稿、Ctrl+Z/Y、跨页不串栈 ----------
  await clickNav('场景资产');
  await clickSelector('[data-testid="new-scene-btn"]');
  await setInput('[data-testid="new-scene-name-input"]', '验收主场景');
  await clickModalFooter(['创建场景']);
  await waitFor(`document.querySelector('[data-testid="scene-revision-tag"]')?.innerText.includes('r1')`, 'scene created r1', 15000);
  const sceneId = await evalJs(`document.querySelector('[data-testid="scene-assembly-page"]')?.getAttribute('data-scene-id')`);
  const scCreated = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body;
  record('C-new-scene-default-dims-equal-project', scCreated.width === cur0.project.settings.width && scCreated.height === cur0.project.settings.height, { sceneId, w: scCreated.width, h: scCreated.height, projW: cur0.project.settings.width, projH: cur0.project.settings.height });

  await selectAntOption('bg-asset-select', bgAsset.name);
  await clickSelector('[data-testid="add-background-node-btn"]');
  await sleep(200);
  await selectAntOption('char-pick-select', '主角阿斗');
  await clickSelector('[data-testid="add-character-node-btn"]');
  await sleep(200);
  await selectAntOption('prop-asset-select', propAsset.name);
  await clickSelector('[data-testid="add-prop-node-btn"]');
  await sleep(300);

  const chips = await evalJs(`Array.from(document.querySelectorAll('[data-testid="scene-node-chip"]')).map((e) => ({ id: e.getAttribute('data-node-id'), text: e.innerText.trim() }))`);
  const propChip = chips.find((c) => c.text.includes(propAsset.name));
  const charChip = chips.find((c) => c.text.includes('主角阿斗'));
  await clickSelector(`[data-testid="scene-node-chip"][data-node-id="${charChip.id}"]`);
  await setInput('[data-testid="node-prop-x"]', -350);
  await clickSelector(`[data-testid="scene-node-chip"][data-node-id="${propChip.id}"]`);
  await sleep(250);
  const x0 = Number(await getVal('[data-testid="node-prop-x"]'));
  const y0 = Number(await getVal('[data-testid="node-prop-y"]'));
  const dbRevBeforeDrag = dbQuery(DB_FILE, 'SELECT revision FROM scenes WHERE scene_id=?', [sceneId])[0][0];

  const dragInfo = await realMouseDragScenePoint(x0, y0, 48, 26, scCreated.width, scCreated.height);
  const xAfterDrag = Number(await getVal('[data-testid="node-prop-x"]'));
  const yAfterDrag = Number(await getVal('[data-testid="node-prop-y"]'));
  const dirtyAfterDrag = await evalJs(`!!document.querySelector('[data-testid="scene-dirty-tag"]')`);
  const dbRevAfterDrag = dbQuery(DB_FILE, 'SELECT revision FROM scenes WHERE scene_id=?', [sceneId])[0][0];
  await screenshot('03_scene_drag_draft_dirty.png');
  record('C-canvas-real-mouse-drag-only-local-draft-not-db', Math.abs(xAfterDrag - x0) > 10 && (Math.abs(xAfterDrag - x0) > 1e-3 || Math.abs(yAfterDrag - y0) > 1e-3) && dirtyAfterDrag && dbRevAfterDrag === dbRevBeforeDrag && dbRevBeforeDrag === 1, { x0, y0, xAfterDrag, yAfterDrag, dirtyAfterDrag, dbRevBeforeDrag, dbRevAfterDrag, dragInfo });

  await evalJs(`document.activeElement && document.activeElement.blur()`);
  await pressKey('z', 'KeyZ', 90, 2);
  const xAfterUndo = Number(await getVal('[data-testid="node-prop-x"]'));
  await pressKey('y', 'KeyY', 89, 2);
  const xAfterRedo = Number(await getVal('[data-testid="node-prop-x"]'));
  record('C-scene-ctrl-z-y-undo-redo-local-draft', Math.abs(xAfterUndo - x0) < 0.01 && Math.abs(xAfterRedo - xAfterDrag) < 0.01, { x0, xAfterUndo, xAfterRedo, xAfterDrag });

  // 跨页隔离：切角色页改部件 X=777，切回场景 Ctrl+Z 只撤场景自身栈、角色草稿 777 不被场景撤销影响
  await clickNav('角色资产');
  if ((await getVal('[data-testid="character-name-input"]')) !== '主角阿斗') {
    await clickSelector(`[data-testid="character-item-${charId}"]`);
  }
  await evalJs(`(() => { const t = Array.from(document.querySelectorAll('.ant-tree-node-content-wrapper'))[0]; if (t) t.click(); return true; })()`);
  await sleep(300);
  const charXOrig = Number(await getVal('[data-testid="pos-x-input"]'));
  await setInput('[data-testid="pos-x-input"]', 777);
  await clickNav('场景资产');
  const sceneXBeforeUndo2 = Number(await getVal('[data-testid="node-prop-x"]'));
  await pressKey('z', 'KeyZ', 90, 2);
  const sceneXAfterUndo2 = Number(await getVal('[data-testid="node-prop-x"]'));
  await clickNav('角色资产');
  const charXAfterSceneUndo = Number(await getVal('[data-testid="pos-x-input"]'));
  // 在角色页按 Ctrl+Z 撤销 777 恢复干净草稿
  await evalJs(`document.activeElement && document.activeElement.blur()`);
  await pressKey('z', 'KeyZ', 90, 2);
  const charXAfterCharUndo = Number(await getVal('[data-testid="pos-x-input"]'));
  record('J3-cross-scope-undo-isolation-scene-vs-character', charXOrig !== 777 && charXAfterSceneUndo === 777 && Math.abs(charXAfterCharUndo - charXOrig) < 0.01 && sceneXAfterUndo2 !== sceneXBeforeUndo2, { charXOrig, charXAfterSceneUndo, charXAfterCharUndo, sceneXBeforeUndo2, sceneXAfterUndo2 });

  // 保存场景：场景 revision 1->2（或按实际撤销后草稿保存），JSON 落盘，项目/角色 revision 不变
  await clickNav('场景资产');
  const sceneRevBeforeSave = dbQuery(DB_FILE, 'SELECT revision FROM scenes WHERE scene_id=?', [sceneId])[0][0];
  await clickSelector('[data-testid="save-scene-btn"]');
  await waitFor(`!document.querySelector('[data-testid="scene-dirty-tag"]')`, 'scene draft saved clean', 20000);
  const sceneDefAfterSave = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body;
  const sceneJsonOnDisk = JSON.parse(fs.readFileSync(path.join(PROJ, 'scenes', `${sceneId}.json`), 'utf8'));
  const projRevAfterSceneSave = (await apiJson('GET', '/api/v1/projects/current')).body.project.revision;
  const charRevAfterSceneSave = (await apiJson('GET', `/api/v1/projects/${projectId}/characters/${charId}`)).body.revision;
  record('E-scene-manual-save-rev-plus1-json-and-independent-revisions',
    sceneDefAfterSave.revision === sceneRevBeforeSave + 1 && sceneJsonOnDisk._snapshot.revision === sceneDefAfterSave.revision &&
    sceneJsonOnDisk.data.nodes.length === 3 && projRevAfterSceneSave === projRevInitial && charRevAfterSceneSave === charRevAfterCreate,
    { beforeRev: sceneRevBeforeSave, afterRev: sceneDefAfterSave.revision, diskJsonRev: sceneJsonOnDisk._snapshot.revision, nodeCount: sceneJsonOnDisk.data.nodes.length, projRevBefore: projRevInitial, projRevAfter: projRevAfterSceneSave, charRev: charRevAfterSceneSave });

  // ---------- 7. 道具素材替换 v2 -> 场景仍绑 v1 + 新版本提示 -> 显式升级保存 v2 且引用同步、ETag/304 ----------
  await clickNav('素材库');
  await uploadToInputNearTestId(`asset-replace-btn-${propAsset.asset_id}`, path.join(ASSETS_DIR, 'prop_purple_box.png'));
  await waitFor(`document.querySelector('[data-testid="asset-current-rev-${propAsset.asset_id}"]')?.innerText.includes('v2')`, 'prop asset current revision v2', 20000);

  const v1Url = `${BASE}/api/v1/projects/${projectId}/assets/${propAsset.asset_id}/content?asset_revision=1`;
  const v1Full = await fetch(v1Url);
  const r1Buf = Buffer.from(await v1Full.arrayBuffer());
  const etag1 = v1Full.headers.get('etag');
  const r1Cond = await fetch(v1Url, { headers: { 'If-None-Match': etag1 } });
  const v1ShaMatches = crypto.createHash('sha256').update(r1Buf).digest('hex') === sha256File(path.join(ASSETS_DIR, 'prop_orange_box.png'));

  await clickNav('场景资产');
  await clickSelector('[data-testid="refresh-scene-assets-btn"]');
  await sleep(700);
  await clickSelector(`[data-testid="scene-node-chip"][data-node-id="${propChip.id}"]`);
  await sleep(300);
  const boundRevTagBefore = await evalJs(`document.querySelector('[data-testid="node-asset-revision-tag"]')?.innerText`);
  const newerTagVisible = await evalJs(`!!document.querySelector('[data-testid="scene-node-new-version-tag"]')`);
  await clickSelector('[data-testid="upgrade-scene-node-asset-btn"]');
  await sleep(300);
  const boundRevTagAfterClick = await evalJs(`document.querySelector('[data-testid="node-asset-revision-tag"]')?.innerText`);
  const apiAssetRevBeforeSave = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body.nodes.find((n) => n.node_id === propChip.id).asset_revision;
  await clickSelector('[data-testid="save-scene-btn"]');
  await waitFor(`!document.querySelector('[data-testid="scene-dirty-tag"]')`, 'scene saved after upgrade', 20000);
  const sceneAfterUpgrade = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body;
  const propSavedRev = sceneAfterUpgrade.nodes.find((n) => n.node_id === propChip.id).asset_revision;
  const refTargetRevs = dbQuery(DB_FILE, "SELECT target_asset_revision FROM asset_references WHERE target_asset_id=? AND source_type IN ('scene_prop','background_image') ORDER BY target_asset_revision", [propAsset.asset_id]).map((r) => r[0]);
  record('D-pin-v1-new-version-prompt-explicit-upgrade-v2-refs-sync-etag304',
    v1Full.status === 200 && v1ShaMatches && r1Cond.status === 304 &&
    boundRevTagBefore.includes('v1') && newerTagVisible && boundRevTagAfterClick.includes('v2') &&
    apiAssetRevBeforeSave === 1 && propSavedRev === 2 && refTargetRevs.length === 1 && refTargetRevs[0] === 2,
    { statusV1: v1Full.status, v1ShaMatches, condStatus: r1Cond.status, boundRevTagBefore, boundRevTagAfterClick, apiAssetRevBeforeSave, propSavedRev, refTargetRevs });
  await screenshot('04_scene_upgraded_to_v2.png');

  // ---------- 8. 时间轴：添加 motion/expression/camera_zoom、硬重叠拒绝、消除重叠+铺入模板后保存成功 ----------
  await clickNav('动作与表情');
  await clickMotionTab('场景时间轴');
  await waitFor(`!!document.querySelector('[data-testid="add-timeline-event-btn"]')`, 'timeline scene loaded', 15000);
  const scNow = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body;
  const charNode = scNow.nodes.find((n) => n.node_kind === 'character_instance');
  const charNodeId = charNode.node_id;
  const charNodeName = charNode.name;
  const sceneRevBeforeTl = scNow.revision;

  // motion #1 区间 [0, 2M) µs target_x=900
  await selectAntValueExact('new-event-kind-select', 'motion');
  await selectAntOption('new-event-target-select', `${charNodeName} (character_instance)`);
  await selectAntValueExact('new-event-channel-select', 'position');
  await clickSelector('[data-testid="add-timeline-event-btn"]');
  await setInput('[data-testid="ev-param-target_x"]', 900);
  await setInput('[data-testid="ev-duration-us"]', 2000000);
  await setInput('[data-testid="ev-start-us"]', 0);
  // motion #2 初始 [0, 1M) 与 motion #1 硬重叠
  await clickSelector('[data-testid="add-timeline-event-btn"]');
  await setInput('[data-testid="ev-start-us"]', 100000);
  await setInput('[data-testid="ev-duration-us"]', 1000000);
  const secondPosEvId = await evalJs(`document.querySelector('[data-testid="timeline-event-editor"]')?.getAttribute('data-selected-event-id')`);

  // expression 事件 happy [500k, 2M) µs（不同 channel 与 motion 重叠合法）
  await selectAntValueExact('new-event-kind-select', 'expression');
  await selectAntOption('new-event-target-select', `${charNodeName} (character_instance)`);
  await clickSelector('[data-testid="add-timeline-event-btn"]');
  await setInput('[data-testid="ev-start-us"]', 500000);
  await setInput('[data-testid="ev-duration-us"]', 1500000);
  await selectAntValueExact('ev-param-expression', 'happy');
  // camera_zoom 事件 [0, 1M) µs
  await selectAntValueExact('new-event-kind-select', 'camera');
  await clickSelector('[data-testid="add-timeline-event-btn"]');
  await setInput('[data-testid="ev-start-us"]', 0);
  await setInput('[data-testid="ev-duration-us"]', 1000000);
  await setInput('[data-testid="ev-param-target_zoom"]', 1.4);

  const overlapBeforeClick = await evalJs(`Array.from(document.querySelectorAll('[data-hard-overlap="true"]')).map((e) => e.getAttribute('data-event-id'))`);
  await clickSelector('[data-testid="save-timeline-btn"]');
  await waitFor(`!!document.querySelector('[data-testid="timeline-overlap-modal-content"]')`, 'timeline hard overlap modal', 12000);
  const overlapModalText = await evalJs(`document.querySelector('[data-testid="timeline-overlap-modal-content"]').innerText`);
  const overlapTitleText = await evalJs(`document.querySelector('[data-testid="timeline-overlap-modal-content"]')?.closest('.ant-modal-content')?.querySelector('.ant-modal-title')?.innerText || ''`);
  await screenshot('05_timeline_overlap_rejected.png');
  const tlDbRevAfterRejected = dbQuery(DB_FILE, 'SELECT COALESCE(MAX(revision), 0) FROM scene_timelines WHERE scene_id=?', [sceneId])[0][0];
  const overlapContainsEvIds = overlapModalText.includes(secondPosEvId.slice(0, 18));
  await clickSelector('[data-testid="timeline-overlap-close-btn"]');

  // 调整第二 motion 起点到 3,000,000 µs（区间 [3M, 4M)）消除硬重叠；并把游标移到 5,000,000 铺入动作模板
  await clickSelector(`[data-event-id="${secondPosEvId}"]`);
  await setInput('[data-testid="ev-start-us"]', 3000000);
  const hardOverlapRemaining = await evalJs(`document.querySelectorAll('[data-hard-overlap="true"]').length`);
  await setInput('[data-testid="timeline-cursor-us-input"]', 5000000);
  await selectAntOption('preset-target-node-select', propAsset.name);
  await clickSelector('[data-testid="instantiate-preset-btn"]');
  await sleep(400);
  await clickSelector('[data-testid="save-timeline-btn"]');
  await waitFor(`document.querySelector('[data-testid="timeline-revision-tag"]')?.innerText.includes('r1') && !document.querySelector('[data-testid="timeline-dirty-tag"]')`, 'timeline saved r1 after fixing overlap', 20000);

  const tlView1 = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/timeline`)).body;
  const tlJsonOnDisk1 = JSON.parse(fs.readFileSync(path.join(PROJ, 'scenes', `${sceneId}.timeline.json`), 'utf8'));
  const sceneRevAfterTlSave = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body.revision;

  // 片段另存自定义动作模板 + 显式对齐到帧（确保帧对齐，随后保存时间轴 r2）
  const motionEventsForChar = tlView1.events.filter((e) => e.target_instance_id === charNodeId && e.event_kind === 'motion');
  const firstMotionEv = motionEventsForChar.slice().sort((a, b) => (a.span.mode === 'microsecond' ? a.span.start_us : a.span.start_frame * 33333) - (b.span.mode === 'microsecond' ? b.span.start_us : b.span.start_frame * 33333))[0];
  await clickSelector(`[data-event-id="${firstMotionEv.id}"]`);
  await clickSelector('[data-testid="align-event-to-frame-btn"]');
  await clickSelector('[data-testid="fragment-to-preset-btn"]');
  let customPresetCount = 0;
  for (let i = 0; i < 30; i++) {
    const pr = (await apiJson('GET', `/api/v1/projects/${projectId}/action-presets`)).body;
    customPresetCount = (pr.custom_items || []).length;
    if (customPresetCount >= 1) break;
    await sleep(300);
  }
  await clickSelector('[data-testid="save-timeline-btn"]');
  await waitFor(`!document.querySelector('[data-testid="timeline-dirty-tag"]')`, 'timeline saved r2 clean after fragment preset', 20000);
  const tlView = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/timeline`)).body;

  record('G-timeline-events-template-preset-overlap-409-rejected-then-fixed-saved-json-and-scene-rev-independent',
    overlapBeforeClick.length >= 2 && overlapTitleText.includes('TIMELINE_OVERLAP_CONFLICT') && overlapContainsEvIds && tlDbRevAfterRejected === 0 && hardOverlapRemaining === 0 &&
    tlView1.revision === 1 && tlView.revision >= 2 && tlJsonOnDisk1._snapshot.revision === 1 &&
    sceneRevAfterTlSave === sceneRevBeforeTl && customPresetCount >= 1,
    { overlapBeforeClick, overlapTitleText, overlapModalBody: overlapModalText.slice(0, 160), overlapContainsEvIds, tlDbRevAfterRejected, hardOverlapRemaining, tlRev1: tlView1.revision, tlRevAfterFragment: tlView.revision, tlDiskRev: tlJsonOnDisk1._snapshot.revision, sceneRevBeforeTl, sceneRevAfterTlSave, customPresetCount, eventCount: tlView.events.length });

  // ---------- 9. 实时预览：播放/暂停/停止、游标拖到中点与表情区间、拖回0恢复、+1帧精确步进、预览不改 dirty ----------
  // 重新读取对齐到帧后保存的时间轴事件，精确计算第一 motion 区间与表情区间中点
  const tlSavedNow = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/timeline`)).body;
  const charMotions = tlSavedNow.events.filter((e) => e.target_instance_id === charNodeId && e.event_kind === 'motion');
  const m0 = charMotions[0].span.mode === 'microsecond'
    ? { s: charMotions[0].span.start_us, e: charMotions[0].span.start_us + charMotions[0].span.duration_us }
    : { s: frameToUsRationalHalfUp(charMotions[0].span.start_frame, fpsNum, fpsDen), e: frameToUsRationalHalfUp(charMotions[0].span.start_frame + charMotions[0].span.duration_frames, fpsNum, fpsDen) };
  const charExprEv = tlSavedNow.events.find((e) => e.target_instance_id === charNodeId && e.event_kind === 'expression');
  const expRange = charExprEv.span.mode === 'microsecond'
    ? { s: charExprEv.span.start_us, e: charExprEv.span.start_us + charExprEv.span.duration_us }
    : { s: frameToUsRationalHalfUp(charExprEv.span.start_frame, fpsNum, fpsDen), e: frameToUsRationalHalfUp(charExprEv.span.start_frame + charExprEv.span.duration_frames, fpsNum, fpsDen) };
  const midMotionT = Math.round((m0.s + m0.e) / 2);
  const midExprT = Math.round((expRange.s + expRange.e) / 2);

  await setInput('[data-testid="timeline-cursor-us-input"]', 0);
  await sleep(450);
  const readEvalNode = () => evalJs(`(() => {
    const el = document.querySelector('[data-testid="eval-node-summary"][data-node-id="${charNodeId}"]');
    return el ? { x: Number(el.getAttribute('data-x')), y: Number(el.getAttribute('data-y')), expr: el.getAttribute('data-expr') } : null;
  })()`);
  const static0 = await readEvalNode();
  const hashStatic0 = await canvasVisualHash();

  await setInput('[data-testid="timeline-cursor-us-input"]', midMotionT);
  await sleep(500);
  const atMotionMid = await readEvalNode();
  const hashMotionMid = await canvasVisualHash();

  await setInput('[data-testid="timeline-cursor-us-input"]', midExprT);
  await sleep(500);
  const atExpr = await readEvalNode();
  const hashExpr = await canvasVisualHash();
  await screenshot('06_timeline_preview_expr_interval.png');

  await setInput('[data-testid="timeline-cursor-us-input"]', 0);
  await sleep(450);
  const backTo0 = await readEvalNode();
  const hashBack0 = await canvasVisualHash();

  // +1帧 精确步进两次
  await setInput('[data-testid="timeline-cursor-us-input"]', 0);
  await clickSelector('[data-testid="timeline-next-frame-btn"]');
  const cursorF1 = Number(await getVal('[data-testid="timeline-cursor-us-input"]'));
  await clickSelector('[data-testid="timeline-next-frame-btn"]');
  const cursorF2 = Number(await getVal('[data-testid="timeline-cursor-us-input"]'));
  const expF1 = frameToUsRationalHalfUp(1, fpsNum, fpsDen);
  const expF2 = frameToUsRationalHalfUp(2, fpsNum, fpsDen);

  // 播放/暂停/停止
  await setInput('[data-testid="timeline-cursor-us-input"]', 0);
  await clickSelector('[data-testid="timeline-play-btn"]');
  await sleep(750);
  const playBtnTxt = await evalJs(`document.querySelector('[data-testid="timeline-play-btn"]')?.innerText`);
  const cursorDuringPlay = Number(await getVal('[data-testid="timeline-cursor-us-input"]'));
  await clickSelector('[data-testid="timeline-pause-btn"]');
  const cursorAtPause = Number(await getVal('[data-testid="timeline-cursor-us-input"]'));
  await sleep(400);
  const cursorAfterPauseWait = Number(await getVal('[data-testid="timeline-cursor-us-input"]'));
  await clickSelector('[data-testid="timeline-stop-btn"]');
  const cursorAfterStop = Number(await getVal('[data-testid="timeline-cursor-us-input"]'));
  const tlDirtyAfterAllPreview = await evalJs(`Boolean(document.querySelector('[data-testid="timeline-dirty-tag"]'))`);

  record('H-timeline-realtime-preview-play-pause-frame-step-restore-zero-no-draft-dirty',
    Math.abs(atMotionMid.x - static0.x) > 5 && hashMotionMid !== hashStatic0 &&
    atExpr.expr === 'happy' && static0.expr !== 'happy' && hashExpr !== hashStatic0 &&
    Math.abs(backTo0.x - static0.x) < 1e-3 && backTo0.expr === static0.expr && hashBack0 === hashStatic0 &&
    cursorF1 === expF1 && cursorF2 === expF2 &&
    playBtnTxt.includes('播放中') && cursorDuringPlay > 0 && cursorAfterPauseWait === cursorAtPause && cursorAfterStop === 0 &&
    tlDirtyAfterAllPreview === false,
    { static0, atMotionMid, atExpr, backTo0, hashStatic0, hashMotionMid, hashExpr, hashBack0, cursorF1, expF1, cursorF2, expF2, playBtnTxt, cursorDuringPlay, cursorAtPause, cursorAfterPauseWait, cursorAfterStop, tlDirtyAfterAllPreview });

  // ---------- 10. 角色删除保护 CHARACTER_IN_USE 弹窗 ----------
  await clickNav('角色资产');
  if ((await getVal('[data-testid="character-name-input"]')) !== '主角阿斗') {
    await clickSelector(`[data-testid="character-item-${charId}"]`);
    await sleep(500);
  }
  await clickSelector('[data-testid="delete-character-btn"]');
  await waitFor(`!!document.querySelector('.ant-popover button.ant-btn-primary, .ant-popconfirm button.ant-btn-primary')`, 'character delete popconfirm', 8000);
  await evalJs(`(() => { const b = document.querySelector('.ant-popconfirm button.ant-btn-primary') || document.querySelector('.ant-popover button.ant-btn-primary'); b.click(); return true; })()`);
  await waitFor(`!!document.querySelector('[data-testid="char-in-use-error"]')`, 'CHARACTER_IN_USE modal visible', 12000);
  const inUseText = await evalJs(`(() => { const el = document.querySelector('[data-testid="char-in-use-error"]'); const modal = el?.closest('.ant-modal-content') || el; return modal ? modal.innerText : ''; })()`);
  await screenshot('07_character_in_use_blocked.png');
  await closeVisibleModal();
  const charStillExists = (await apiJson('GET', `/api/v1/projects/${projectId}/characters/${charId}`)).status === 200;
  record('E-character-in-use-protected-with-modal-and-kept-in-db', inUseText.includes('CHARACTER_IN_USE') && (inUseText.includes('验收主场景') || inUseText.includes(sceneId)) && charStillExists, { inUseText: inUseText.slice(0, 300), charStillExists });

  // ---------- 11. 删除被时间轴引用的角色实例节点 -> 确认弹窗 -> 同事务清理事件与 JSON 同步 ----------
  await clickNav('场景资产');
  await waitFor(`document.querySelector('[data-testid="scene-assembly-page"]')?.getAttribute('data-scene-id') === '${sceneId}'`, 'scene assembly shows target scene', 15000);
  await clickSelector(`[data-testid="scene-node-chip"][data-node-id="${charNodeId}"]`);
  const sceneRevBeforeDelNode = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body.revision;
  const tlRevBeforeDelNode = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/timeline`)).body.revision;
  await clickSelector('[data-testid="delete-scene-node-btn"]');
  await waitFor(`!!document.querySelector('[data-testid="orphan-node-confirm-content"]')`, 'orphan timeline node confirm modal', 12000);
  const orphanConfirmText = await evalJs(`document.querySelector('[data-testid="orphan-node-confirm-content"]').innerText`);
  await clickSelector('[data-testid="confirm-delete-referenced-node-btn"]');
  await sleep(2000);
  // 若有清理成功的 info 弹窗则关闭
  await closeVisibleModal();
  await waitFor(`(async () => { const r = await fetch('/api/v1/projects/${projectId}/scenes/${sceneId}'); const j = await r.json(); return j.revision === ${sceneRevBeforeDelNode + 1}; })()`, 'scene revision +1 after confirmed orphan cleanup', 15000);
  const scAfterDel = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body;
  const tlAfterDel = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/timeline`)).body;
  const scDiskAfterDel = JSON.parse(fs.readFileSync(path.join(PROJ, 'scenes', `${sceneId}.json`), 'utf8'));
  const tlDiskAfterDel = JSON.parse(fs.readFileSync(path.join(PROJ, 'scenes', `${sceneId}.timeline.json`), 'utf8'));
  record('G-delete-referenced-node-confirm-cleans-events-rev-plus1-and-syncs-json',
    orphanConfirmText.includes('1') && !scAfterDel.nodes.some((n) => n.node_id === charNodeId) &&
    !tlAfterDel.events.some((e) => e.target_instance_id === charNodeId) &&
    scAfterDel.revision === sceneRevBeforeDelNode + 1 && tlAfterDel.revision === tlRevBeforeDelNode + 1 &&
    scDiskAfterDel._snapshot.revision === scAfterDel.revision && tlDiskAfterDel._snapshot.revision === tlAfterDel.revision,
    { orphanConfirmText: orphanConfirmText.slice(0, 200), sceneRevBefore: sceneRevBeforeDelNode, sceneRevAfter: scAfterDel.revision, tlRevBefore: tlRevBeforeDelNode, tlRevAfter: tlAfterDel.revision, remainingEventsOnChar: tlAfterDel.events.filter((e) => e.target_instance_id === charNodeId).length });

  // 补充实测：场景页同事务清理已使服务端时间轴前进到 r3，常驻时间轴页内存草稿仍为旧 base_revision；
  // 触发一次过期写入验证 409 冲突弹窗（服务端不被覆盖）并点“加载服务端最新版本”同步草稿。
  await clickNav('动作与表情');
  await clickMotionTab('场景时间轴');
  await waitFor(`!!document.querySelector('[data-testid="timeline-duration-us-input"]')`, 'timeline visible after node deletion', 15000);
  const durInputBefore = Number(await getVal('[data-testid="timeline-duration-us-input"]'));
  await setInput('[data-testid="timeline-duration-us-input"]', durInputBefore + 1000);
  await clickSelector('[data-testid="save-timeline-btn"]');
  await waitFor(`!!document.querySelector('[data-testid="timeline-conflict-reload-btn"]')`, 'timeline stale-write conflict modal', 12000);
  const tlConflictAlertText = await evalJs(`document.querySelector('[data-testid="timeline-conflict-reload-btn"]').closest('.ant-modal-content').innerText`);
  await screenshot('07b_timeline_revision_conflict_409.png');
  await clickSelector('[data-testid="timeline-conflict-reload-btn"]');
  await waitFor(`!document.querySelector('[data-testid="timeline-dirty-tag"]')`, 'timeline reloaded clean from server after conflict', 10000);
  const tlRevAfterConflictReload = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/timeline`)).body.revision;
  record('G-timeline-stale-draft-save-409-revision-conflict-and-reload-latest',
    tlConflictAlertText.includes('revision') && tlRevAfterConflictReload === tlAfterDel.revision,
    { tlConflictAlertText: tlConflictAlertText.slice(0, 200), tlRevAfterConflictReload });

  // ---------- 12. 手动备份 -> 改场景+改时间轴+留未保存草稿 -> 浏览器恢复 -> 数据回备份态且 Ctrl+Z 失效 ----------
  const propNodeId = propChip.id;
  const backupTargetScene = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body;
  const backupTargetTl = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/timeline`)).body;
  const propNodeBeforeBkp = backupTargetScene.nodes.find((n) => n.node_id === propNodeId);

  await clickNav('项目主页');
  await clickByText({ selector: '.ant-tabs-tab-btn', text: '备份、恢复与自动保存', exact: false });
  await waitFor(`document.body.innerText.includes('立即创建手动备份')`, 'backup tab visible');
  await clickByText({ selector: 'button', text: '立即创建手动备份', exact: false });
  let manualBkpId = null;
  for (let i = 0; i < 40; i++) {
    await sleep(400);
    const bl = (await apiJson('GET', '/api/v1/projects/backups')).body;
    const bks = bl.backups || bl.items || [];
    const mb = bks.find((b) => b.kind === 'manual');
    if (mb) { manualBkpId = mb.backup_id; break; }
  }
  if (!manualBkpId) record('I-manual-backup-created-before-scene-edit', false, 'manual backup id not found');
  await closeVisibleModal();

  // 备份后修改场景并保存 + 再留未保存场景草稿
  await clickNav('场景资产');
  await clickSelector(`[data-testid="scene-node-chip"][data-node-id="${propNodeId}"]`);
  await setInput('[data-testid="node-prop-x"]', Number(propNodeBeforeBkp.transform.x) + 260);
  await clickSelector('[data-testid="save-scene-btn"]');
  await waitFor(`!document.querySelector('[data-testid="scene-dirty-tag"]')`, 'post-backup scene edit saved', 20000);
  const scRevAfterPostBkpEdit = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body.revision;
  await setInput('[data-testid="node-prop-x"]', Number(propNodeBeforeBkp.transform.x) + 999); // 未保存脏草稿进入场景撤销栈

  // 备份后修改时间轴：删除一个事件并保存 + 改 duration_us 未保存脏草稿
  await clickNav('动作与表情');
  await clickMotionTab('场景时间轴');
  await waitFor(`!!document.querySelector('[data-testid="timeline-event-editor"], [data-testid="timeline-duration-us-input"]')`, 'timeline loaded for post-backup edit', 15000);
  const anyBarId = await evalJs(`document.querySelector('[data-testid^="timeline-bar-"]')?.getAttribute('data-event-id')`);
  if (anyBarId) {
    await clickSelector(`[data-event-id="${anyBarId}"]`);
    await clickSelector('[data-testid="delete-timeline-event-btn"]');
    await clickSelector('[data-testid="save-timeline-btn"]');
    await waitFor(`!document.querySelector('[data-testid="timeline-dirty-tag"]')`, 'post-backup timeline deletion saved', 20000);
  }
  await setInput('[data-testid="timeline-duration-us-input"]', Number(backupTargetTl.duration_us) + 111000); // 未保存时间轴脏草稿
  const tlRevAfterPostBkpEdit = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/timeline`)).body.revision;

  // 浏览器恢复手动备份
  await clickNav('项目主页');
  await clickByText({ selector: '.ant-tabs-tab-btn', text: '备份、恢复与自动保存', exact: false });
  await sleep(700);
  const clickedRestore = await evalJs(`(() => {
    const rows = Array.from(document.querySelectorAll('tr')).filter((tr) => tr.innerText.includes('manual') && tr.innerText.includes('恢复此备份'));
    const row = rows[0];
    if (!row) return false;
    const b = Array.from(row.querySelectorAll('button')).find((x) => x.innerText.includes('恢复此备份'));
    if (!b) return false;
    b.click();
    return true;
  })()`);
  if (!clickedRestore) throw new Error('restore button row not found');
  await sleep(600);
  await clickModalFooter(['确认恢复（先生成恢复前保护备份）']);
  await waitFor(`(async () => {
    const rs = await fetch('/api/v1/projects/${projectId}/scenes/${sceneId}');
    const rt = await fetch('/api/v1/projects/${projectId}/scenes/${sceneId}/timeline');
    if (!rs.ok || !rt.ok) return false;
    const s = await rs.json(); const t = await rt.json();
    return s.revision === ${backupTargetScene.revision} && t.revision === ${backupTargetTl.revision};
  })()`, 'scene and timeline restored to exact backup revisions', 35000);
  await sleep(1500);

  const scRestored = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body;
  const tlRestored = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/timeline`)).body;
  const scRestoredDisk = JSON.parse(fs.readFileSync(path.join(PROJ, 'scenes', `${sceneId}.json`), 'utf8'));
  const tlRestoredDisk = JSON.parse(fs.readFileSync(path.join(PROJ, 'scenes', `${sceneId}.timeline.json`), 'utf8'));

  await clickNav('场景资产');
  // 恢复后已自动重挂载并自动选中首个场景；若没有则点列表项
  const curSceneIdUi = await evalJs(`document.querySelector('[data-testid="scene-assembly-page"]')?.getAttribute('data-scene-id')`);
  if (curSceneIdUi !== sceneId) await clickSelector(`[data-testid="scene-list-item"][data-scene-id="${sceneId}"]`);
  await clickSelector(`[data-testid="scene-node-chip"][data-node-id="${propNodeId}"]`);
  const propXUiAfterRestore = Number(await getVal('[data-testid="node-prop-x"]'));
  const savedTagAfterRestore = await evalJs(`!!document.querySelector('[data-testid="scene-saved-tag"]') && !document.querySelector('[data-testid="scene-dirty-tag"]')`);
  await pressKey('z', 'KeyZ', 90, 2);
  const propXUiAfterCtrlZRestore = Number(await getVal('[data-testid="node-prop-x"]'));
  const scRevAfterCtrlZRestore = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body.revision;

  const bkpNodesExact = JSON.stringify(backupTargetScene.nodes) === JSON.stringify(scRestored.nodes);
  const bkpEventsIdsRestored = JSON.stringify([...backupTargetTl.events.map((e) => e.id)].sort()) === JSON.stringify([...tlRestored.events.map((e) => e.id)].sort());
  record('I-backup-restore-roundtrip-exact-revisions-json-synced-and-all-stacks-cleared',
    bkpNodesExact && bkpEventsIdsRestored &&
    scRestoredDisk._snapshot.revision === backupTargetScene.revision && tlRestoredDisk._snapshot.revision === backupTargetTl.revision &&
    Math.abs(propXUiAfterRestore - Number(propNodeBeforeBkp.transform.x)) < 1e-3 && savedTagAfterRestore &&
    Math.abs(propXUiAfterCtrlZRestore - Number(propNodeBeforeBkp.transform.x)) < 1e-3 && scRevAfterCtrlZRestore === backupTargetScene.revision,
    { bkpSceneRev: backupTargetScene.revision, afterEditSceneRev: scRevAfterPostBkpEdit, restoredSceneRev: scRestored.revision, bkpTlRev: backupTargetTl.revision, afterEditTlRev: tlRevAfterPostBkpEdit, restoredTlRev: tlRestored.revision, propXUiAfterRestore, propXUiAfterCtrlZRestore, savedTagAfterRestore, bkpNodesExact, bkpEventsIdsRestored });
  await screenshot('08_scene_after_backup_restore.png');

  // ---------- 13. 正常关闭 -> 篡改 scene.json 与 .timeline.json 为乱码 -> 重开自动修复并弹快照修复提示 ----------
  await clickByText({ selector: 'button', text: '关闭项目', exact: true });
  await sleep(1500);
  await clickByTextGuardIfPresent();
  const curAfterClose = await apiJson('GET', '/api/v1/projects/current');
  const closedClean = curAfterClose.status !== 200 || !curAfterClose.body.project;
  const scJsonPath = path.join(PROJ, 'scenes', `${sceneId}.json`);
  const tlJsonPath = path.join(PROJ, 'scenes', `${sceneId}.timeline.json`);
  fs.writeFileSync(scJsonPath, '{ CORRUPTED SCENE JSON FOR STAGE3 TEST ###', 'utf8');
  fs.writeFileSync(tlJsonPath, 'BROKEN TIMELINE JSON @@@', 'utf8');

  await clickByText({ selector: 'button', text: '打开项目', exact: true });
  await waitFor(`!!document.querySelector('[data-testid="dialog-dir-input"]')`, 'open dialog after corruption');
  await setInput('[data-testid="dialog-dir-input"]', PROJ);
  await clickModalFooter(['检查并打开']);
  await waitFor(`(async () => { const r = await fetch('/api/v1/projects/current'); if (!r.ok) return false; const j = await r.json(); return Boolean(j.project && j.project.id === '${projectId}'); })()`, 'project reopened after scene/timeline JSON corruption', 30000);
  await waitFor(`!!document.querySelector('[data-testid="open-snapshot-repair-notice"]')`, 'snapshot repair notice visible in UI', 20000);
  await sleep(500);
  const repairNoticeText = await evalJs(`document.querySelector('[data-testid="open-snapshot-repair-notice"]').innerText`);
  await screenshot('09_reopen_snapshot_repair_notice.png');
  await clickModalFooter(['知道了']);
  await sleep(600);

  const repairedScJson = JSON.parse(fs.readFileSync(scJsonPath, 'utf8'));
  const repairedTlJson = JSON.parse(fs.readFileSync(tlJsonPath, 'utf8'));
  const apiScAfterRepair = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body;
  const apiTlAfterRepair = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/timeline`)).body;
  record('E-corrupted-scene-and-timeline-json-rebuilt-from-sqlite-on-open-with-ui-warning',
    closedClean &&
    repairedScJson._snapshot.revision === apiScAfterRepair.revision && repairedScJson.data.nodes.length === apiScAfterRepair.nodes.length &&
    repairedTlJson._snapshot.revision === apiTlAfterRepair.revision && repairedTlJson.data.events.length === apiTlAfterRepair.events.length &&
    repairNoticeText.includes('修复') && !repairNoticeText.includes('场景与时间轴快照修复 0 份'),
    { closedClean, repairNoticeText, scDiskRev: repairedScJson._snapshot.revision, scDbRev: apiScAfterRepair.revision, tlDiskRev: repairedTlJson._snapshot.revision, tlDbRev: apiTlAfterRepair.revision, tlEventsRestored: repairedTlJson.data.events.length });

  // ---------- 14. 浏览器另存为 -> 关闭原项目并打开副本 -> 新 project_id/origin_project_id、数据与图片齐全 ----------
  const beforeSaveAsScene = apiScAfterRepair;
  const beforeSaveAsTl = apiTlAfterRepair;
  const beforeSaveAsEm = (await apiJson('GET', `/api/v1/projects/${projectId}/characters/${charId}/expression-map`)).body;
  const beforeSaveAsPresets = (await apiJson('GET', `/api/v1/projects/${projectId}/action-presets`)).body;

  await openTopMenuItem('另存为');
  await waitFor(`!!document.querySelector('[data-testid="dialog-dir-input"]')`, 'save-as dialog');
  await setInput('[data-testid="dialog-dir-input"]', SAVEAS);
  await clickModalFooter(['执行另存为']);
  await sleep(400);
  await clickModalFooter(['确认另存为']);
  await waitFor(`document.body.innerText.includes('另存为成功')`, 'save-as success modal', 30000);
  const saveAsModalText = await evalJs(`Array.from(document.querySelectorAll('.ant-modal-content')).filter((m) => m.getBoundingClientRect().width > 0).map((m) => m.innerText).join('\\n')`);
  const pidMatches = saveAsModalText.match(/proj_[0-9a-f]{32}/g) || [];
  const newProjectId = pidMatches.find((x) => x !== projectId) || null;
  await closeVisibleModal();

  await clickByText({ selector: 'button', text: '关闭项目', exact: true });
  await sleep(1500);
  await clickByText({ selector: 'button', text: '打开项目', exact: true });
  await waitFor(`!!document.querySelector('[data-testid="dialog-dir-input"]')`, 'open copy dialog');
  await setInput('[data-testid="dialog-dir-input"]', SAVEAS);
  await clickModalFooter(['检查并打开']);
  await waitFor(`(async () => { const r = await fetch('/api/v1/projects/current'); if (!r.ok) return false; const j = await r.json(); return j.project && j.project.id === '${newProjectId}'; })()`, 'save-as copy opened', 30000);
  await sleep(1200);
  await closeVisibleModal(); // 若副本打开也有修复提示则关闭

  const copyCur = (await apiJson('GET', '/api/v1/projects/current')).body;
  const copyScene = (await apiJson('GET', `/api/v1/projects/${newProjectId}/scenes/${sceneId}`)).body;
  const copyTl = (await apiJson('GET', `/api/v1/projects/${newProjectId}/scenes/${sceneId}/timeline`)).body;
  const copyEm = (await apiJson('GET', `/api/v1/projects/${newProjectId}/characters/${charId}/expression-map`)).body;
  const copyPresets = (await apiJson('GET', `/api/v1/projects/${newProjectId}/action-presets`)).body;
  const copyChars = (await apiJson('GET', `/api/v1/projects/${newProjectId}/characters?limit=50`)).body.items || [];
  const copyScJson = JSON.parse(fs.readFileSync(path.join(SAVEAS, 'scenes', `${sceneId}.json`), 'utf8'));
  const copyCharJson = JSON.parse(fs.readFileSync(path.join(SAVEAS, 'characters', `${charId}.json`), 'utf8'));

  const copyLibAssets = (await apiJson('GET', `/api/v1/projects/${newProjectId}/assets?asset_type=image&limit=100`)).body.items || [];
  // 图片不可变版本文件逐一在磁盘核对相对路径与 SHA-256（不受原项目已关闭会话影响）
  const listRelFiles = (rootDir) => {
    const out = [];
    const walk = (cur, rel) => {
      if (!fs.existsSync(cur)) return;
      for (const ent of fs.readdirSync(cur, { withFileTypes: true })) {
        const p = path.join(cur, ent.name);
        const r = rel ? `${rel}/${ent.name}` : ent.name;
        if (ent.isDirectory()) walk(p, r);
        else out.push(r);
      }
    };
    walk(rootDir, '');
    return out.sort();
  };
  const origAssetFiles = listRelFiles(path.join(PROJ, 'assets'));
  const copyAssetFileSet = new Set(listRelFiles(path.join(SAVEAS, 'assets')));
  let checkedVersionFiles = 0;
  let versionHashMismatches = 0;
  for (const rel of origAssetFiles) {
    const origP = path.join(PROJ, 'assets', rel);
    const copyP = path.join(SAVEAS, 'assets', rel);
    if (rel.endsWith('.png') || rel.endsWith('.jpg') || rel.endsWith('.jpeg') || rel.endsWith('.webp')) {
      checkedVersionFiles++;
      if (!copyAssetFileSet.has(rel) || !fs.existsSync(copyP) || sha256File(origP) !== sha256File(copyP)) versionHashMismatches++;
    }
  }
  const copyLibAssetCount = copyLibAssets.length;

  const emEqual = JSON.stringify(beforeSaveAsEm.expressions) === JSON.stringify(copyEm.expressions);
  const customNamesMatch = JSON.stringify((beforeSaveAsPresets.custom_items || []).map((p) => p.name).sort()) === JSON.stringify((copyPresets.custom_items || []).map((p) => p.name).sort());
  record('I-save-as-browser-new-project-id-origin-and-all-stage3-data-images-json-intact',
    Boolean(newProjectId && copyCur.project.id === newProjectId && copyCur.project.id !== projectId && copyCur.project.provenance?.origin_project_id === projectId &&
      copyScene.revision === beforeSaveAsScene.revision && JSON.stringify(copyScene.nodes) === JSON.stringify(beforeSaveAsScene.nodes) &&
      copyTl.revision === beforeSaveAsTl.revision && JSON.stringify(copyTl.events.map((e) => e.id).sort()) === JSON.stringify(beforeSaveAsTl.events.map((e) => e.id).sort()) &&
      emEqual && customNamesMatch && (copyPresets.custom_items || []).length >= 1 &&
      copyChars.some((c) => c.character_id === charId) &&
      copyScJson._snapshot.revision === copyScene.revision && copyCharJson._snapshot.revision != null &&
      checkedVersionFiles >= 6 && versionHashMismatches === 0 && copyLibAssetCount === 5),
    { newProjectId, origin_project_id: copyCur.project.provenance?.origin_project_id, sceneRevMatch: copyScene.revision === beforeSaveAsScene.revision, tlRevMatch: copyTl.revision === beforeSaveAsTl.revision, emEqual, customNamesMatch, customPresetCountCopy: (copyPresets.custom_items || []).length, checkedVersionFiles, versionHashMismatches, copyLibAssetCount, copyScDiskRev: copyScJson._snapshot.revision });

  await clickNav('场景资产');
  await sleep(900);
  await screenshot('10_saveas_copy_scene_opened.png');
  await clickByText({ selector: 'button', text: '关闭项目', exact: true });
  await sleep(1500);

  const summary = {
    totalSteps: results.length,
    passed: results.filter((r) => r.ok).length,
    failed: results.filter((r) => !r.ok).length,
    uncaughtExceptionsCount: uncaughtExceptions.length,
    uncaughtExceptions: uncaughtExceptions.slice(0, 10),
    consoleErrorsCount: consoleErrors.length,
    consoleErrors: consoleErrors.slice(0, 20),
    results,
  };
  fs.writeFileSync(path.join(TMP, 'e2e_results.json'), JSON.stringify(summary, null, 2), 'utf8');
  console.log('E2E SUMMARY:', JSON.stringify({ total: summary.totalSteps, passed: summary.passed, failed: summary.failed, uncaught: summary.uncaughtExceptionsCount, consoleErrors: summary.consoleErrorsCount }));
  try { ws.close(); } catch {}
  process.exit(summary.failed > 0 || uncaughtExceptions.length > 0 || consoleErrors.length > 0 ? 2 : 0);
}

async function clickByTextGuardIfPresent() {
  const guardOpen = await evalJs(`Array.from(document.querySelectorAll('.ant-modal-content')).some((m) => m.getBoundingClientRect().width > 0 && m.innerText.includes('未保存'))`);
  if (guardOpen) {
    await clickSelector('[data-testid="char-close-discard-btn"]');
    await sleep(1200);
  }
}

main().catch(async (err) => {
  console.error('E2E FAILED:', err && err.stack ? err.stack : String(err));
  console.error('UNCAUGHT:', JSON.stringify(uncaughtExceptions.slice(0, 5)), 'CONSOLE_ERR:', JSON.stringify(consoleErrors.slice(0, 5)));
  try { await screenshot('99_e2e_failure.png'); } catch {}
  try { fs.writeFileSync(path.join(TMP, 'e2e_results.json'), JSON.stringify({ fatalError: String(err && err.stack ? err.stack : err), uncaughtExceptions, consoleErrors, results }, null, 2), 'utf8'); } catch {}
  try { ws.close(); } catch {}
  process.exit(1);
});
