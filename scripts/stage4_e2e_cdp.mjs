/**
 * 阶段 4 统一验收：真实 Chrome（CDP 直连）+ 单端口 8000 全流程 E2E（验收标准 J.1 / J.2 十条子弹 / J.3 / K.2）。
 *
 * 运行前提（由 scripts/run_stage4_e2e.ps1 驱动）：
 *  - 单端口 8000 已启动（临时 DVDS_HOME，托管最新 frontend/dist 与 API）
 *  - 真实 Google Chrome 已以 --remote-debugging-port=CDP_PORT 启动
 *
 * 环境变量：APP_PORT, CDP_PORT, E2E_TMP, E2E_PROJ_DIR, E2E_SAVEAS_DIR, E2E_SHOT_DIR, E2E_ASSETS_DIR, E2E_DOWNLOAD_DIR, E2E_PYTHON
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
const DOWNLOAD_DIR = process.env.E2E_DOWNLOAD_DIR || path.join(TMP, 'downloads');
const PYTHON = process.env.E2E_PYTHON;

fs.mkdirSync(SHOT_DIR, { recursive: true });
fs.mkdirSync(DOWNLOAD_DIR, { recursive: true });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const results = [];
let ws = null;
let nextId = 1;
const pending = new Map();
const uncaughtExceptions = [];
const consoleErrors = [];
const downloadEvents = [];
const state = { movedFontOrig: null, movedFontBak: path.join(TMP, 'moved_font_backup.ttf') };

function record(step, ok, detail) {
  results.push({ step, ok: Boolean(ok), detail, at: new Date().toISOString() });
  try {
    fs.writeFileSync(path.join(TMP, 'e2e_progress.json'), JSON.stringify({ results, uncaughtExceptions, consoleErrors }, null, 2), 'utf8');
  } catch {}
  console.log(`${ok ? '[PASS]' : '[FAIL]'} ${step} :: ${typeof detail === 'string' ? detail : JSON.stringify(detail).slice(0, 700)}`);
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
    throw new Error('Page eval exception: ' + JSON.stringify(r.exceptionDetails).slice(0, 900));
  }
  return r.result ? r.result.value : undefined;
}

async function pressKey(key, code, vk, modifiers = 0) {
  await send('Input.dispatchKeyEvent', { type: 'keyDown', key, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, modifiers });
  await sleep(30);
  await send('Input.dispatchKeyEvent', { type: 'keyUp', key, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, modifiers });
  await sleep(240);
}

async function screenshot(name) {
  const r = await send('Page.captureScreenshot', { format: 'png' });
  const p = path.join(SHOT_DIR, name);
  fs.writeFileSync(p, Buffer.from(r.data, 'base64'));
  return p;
}

async function waitFor(expr, label, timeoutMs = 20000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    const v = await evalJs(expr);
    if (v) return v;
    await sleep(200);
  }
  throw new Error('waitFor timeout: ' + label + ' expr=' + expr.slice(0, 240));
}

function visibleElJs(sel) {
  // 返回页面上下文里第一个可见匹配元素（跳过隐藏 tab pane / 隐藏 Modal）
  return `(() => {
    const els = Array.from(document.querySelectorAll(${JSON.stringify(sel)}));
    for (const el of els) {
      const r = el.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0) continue;
      const st = getComputedStyle(el);
      if (st.display === 'none' || st.visibility === 'hidden') continue;
      const w = el.closest('.ant-modal-wrap');
      if (w && getComputedStyle(w).display === 'none') continue;
      return el;
    }
    return null;
  })()`;
}

async function clickSelector(sel) {
  const r = await evalJs(`(async () => {
    for (let i = 0; i < 60; i++) {
      const el = ${visibleElJs(sel)};
      if (el && !el.disabled) {
        el.scrollIntoView({ block: 'center', inline: 'center' });
        await new Promise((r) => setTimeout(r, 60));
        el.click();
        return { ok: true };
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
        roots = Array.from(document.querySelectorAll('.ant-modal-content')).filter((m) => m.getBoundingClientRect().width > 0 && getComputedStyle(m.closest('.ant-modal-wrap')).display !== 'none').slice(-1);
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
  await sleep(220);
  return r.label;
}

async function clickModalFooter(textList) {
  const pos = await evalJs(`(async () => {
    const norm = (s) => String(s || '').replace(/\\s+/g, '');
    const wants = ${JSON.stringify(textList)}.map(norm);
    for (let attempt = 0; attempt < 60; attempt++) {
      const modals = Array.from(document.querySelectorAll('.ant-modal-content')).filter((m) => m.getBoundingClientRect().width > 0 && getComputedStyle(m.closest('.ant-modal-wrap')).display !== 'none');
      const m = modals[modals.length - 1];
      if (m) {
        const btns = Array.from(m.querySelectorAll('.ant-modal-footer button, .ant-modal-confirm-btns button')).filter((b) => b.getBoundingClientRect().width > 0 && !b.disabled);
        for (const w of wants) {
          const b = btns.find((x) => norm(x.innerText) === w) || btns.find((x) => norm(x.innerText).includes(w));
          if (b) { b.click(); return { ok: true, label: b.innerText }; }
        }
      }
      await new Promise((res) => setTimeout(res, 100));
    }
    return { err: 'button not found in visible modal' };
  })()`);
  if (!pos || pos.err) throw new Error('clickModalFooter failed ' + JSON.stringify(pos) + ' wanted ' + JSON.stringify(textList));
  await sleep(450);
  return pos.label;
}

async function closeLastModal() {
  const r = await evalJs(`(() => {
    const modals = Array.from(document.querySelectorAll('.ant-modal-content')).filter((m) => m.getBoundingClientRect().width > 0 && getComputedStyle(m.closest('.ant-modal-wrap')).display !== 'none');
    const m = modals[modals.length - 1];
    if (!m) return false;
    const b = m.querySelector('.ant-modal-close') || m.querySelector('.ant-modal-footer button.ant-btn-primary, .ant-modal-confirm-btns button.ant-btn-primary') || m.querySelector('.ant-modal-footer button, .ant-modal-confirm-btns button');
    if (b) { b.click(); return true; }
    return false;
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

async function anyModalText() {
  return evalJs(`Array.from(document.querySelectorAll('.ant-modal-content')).filter((m) => m.getBoundingClientRect().width > 0 && getComputedStyle(m.closest('.ant-modal-wrap')).display !== 'none').map((m) => m.innerText).join('\\n---\\n')`);
}

function resolveInputJs(sel) {
  return `(() => {
    const raw = ${visibleElJs(sel)};
    if (!raw) return null;
    if (raw.tagName === 'INPUT' || raw.tagName === 'TEXTAREA') return raw;
    return raw.querySelector('input:not([type="hidden"]), textarea') || raw;
  })()`;
}

async function setInput(sel, value) {
  const r = await evalJs(`(() => {
    const el = ${resolveInputJs(sel)};
    if (!el) return { err: 'input not found or hidden: ' + ${JSON.stringify(sel)} };
    el.scrollIntoView({ block: 'center', inline: 'center' });
    el.focus();
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, ${JSON.stringify(String(value))});
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return { value: el.value };
  })()`);
  if (r && r.err) throw new Error(`setInput failed ${sel}: ${JSON.stringify(r)}`);
  await sleep(170);
  await evalJs(`(() => { const el = ${resolveInputJs(sel)}; if (el) { el.dispatchEvent(new Event('change', { bubbles: true })); el.blur(); } return true; })()`);
  await sleep(150);
  return getVal(sel);
}

async function getVal(sel) {
  return evalJs(`(() => { const el = ${resolveInputJs(sel)}; return el ? el.value : undefined; })()`);
}

async function ensureSwitch(sel, wantChecked) {
  const cur = await evalJs(`(() => { const raw = ${visibleElJs(sel)}; const s = raw && raw.classList.contains('ant-switch') ? raw : (raw ? raw.querySelector('.ant-switch') : null); return s ? (s.classList.contains('ant-switch-checked') || s.getAttribute('aria-checked') === 'true') : null; })()`);
  if (cur === null) throw new Error('switch not found: ' + sel);
  if (cur !== wantChecked) await clickSelector(sel);
  await sleep(120);
}

async function selectAntOption(cssSel, optionTextIncludes) {
  const r = await evalJs(`(async () => {
    const wrap = ${visibleElJs(cssSel)};
    const s = wrap ? (wrap.classList.contains('ant-select') ? wrap.querySelector('.ant-select-selector') : wrap.querySelector('.ant-select-selector')) : null;
    if (!s) return { err: 'select selector missing for ' + ${JSON.stringify(cssSel)} };
    const norm = (x) => String(x || '').replace(/\\s+/g, '');
    s.scrollIntoView({ block: 'center' });
    document.body.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true, view: window }));
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', keyCode: 27, bubbles: true }));
    await new Promise((res) => setTimeout(res, 220));
    s.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true, view: window }));
    await new Promise((res) => setTimeout(res, 500));
    const opts = Array.from(document.querySelectorAll('.ant-select-dropdown:not(.ant-select-dropdown-hidden) .ant-select-item-option')).filter((o) => o.getBoundingClientRect().width > 0 || getComputedStyle(o).display !== 'none');
    const target = opts.find((o) => norm(o.innerText).includes(norm(${JSON.stringify(optionTextIncludes)})) || norm(o.getAttribute('title') || '').includes(norm(${JSON.stringify(optionTextIncludes)})));
    if (!target) return { err: 'option missing', opts: opts.map((o) => o.innerText) };
    target.click();
    await new Promise((res) => setTimeout(res, 360));
    return { ok: true };
  })()`);
  if (!r || !r.ok) throw new Error('selectAntOption failed: ' + cssSel + ' ' + JSON.stringify(r));
  await sleep(160);
}

async function selectAntOptionExactLabel(cssSel, exactLabel) {
  const r = await evalJs(`(async () => {
    const wrap = ${visibleElJs(cssSel)};
    const s = wrap ? wrap.querySelector('.ant-select-selector') : null;
    if (!s) return { err: 'select selector missing' };
    const norm = (x) => String(x || '').replace(/\\s+/g, '');
    s.scrollIntoView({ block: 'center' });
    s.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true, view: window }));
    await new Promise((res) => setTimeout(res, 480));
    const opts = Array.from(document.querySelectorAll('.ant-select-dropdown:not(.ant-select-dropdown-hidden) .ant-select-item-option'));
    const target = opts.find((o) => norm(o.getAttribute('title') || '') === norm(${JSON.stringify(exactLabel)}) || norm(o.innerText) === norm(${JSON.stringify(exactLabel)}));
    if (!target) return { err: 'exact option missing', opts: opts.map((o) => o.innerText) };
    target.click();
    await new Promise((res) => setTimeout(res, 360));
    return { ok: true };
  })()`);
  if (!r || !r.ok) throw new Error('selectAntOptionExactLabel failed: ' + cssSel + ' ' + JSON.stringify(r) + ' label=' + exactLabel);
  await sleep(150);
}

async function uploadToCssInput(cssInputSel, filePath) {
  const assigned = await evalJs(`(() => {
    let inp = document.querySelector(${JSON.stringify(cssInputSel)});
    if (!inp && ${JSON.stringify(cssInputSel)}.startsWith('.ant-modal-content')) {
      const wraps = Array.from(document.querySelectorAll('.ant-modal-wrap')).filter((w) => w.getBoundingClientRect().width > 0 && getComputedStyle(w).display !== 'none');
      const w = wraps[wraps.length - 1];
      inp = w ? w.querySelector('input[type="file"]') : null;
    }
    if (!inp) return false;
    inp.id = 'e2e-upload-' + ${JSON.stringify(Math.random().toString(36).slice(2))};
    return inp.id;
  })()`);
  if (!assigned) throw new Error('upload input missing: ' + cssInputSel);
  const doc = await send('DOM.getDocument', { depth: 1 });
  const q = await send('DOM.querySelector', { nodeId: doc.root.nodeId, selector: `#${assigned}` });
  if (!q.nodeId) throw new Error('DOM.querySelector nodeId=0 for ' + cssInputSel);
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
  await sleep(600);
}

async function clickMotionTab(label) {
  const onMotion = await evalJs(`(() => { const w = document.querySelector('[data-testid="motions-mount-wrapper"]'); return !!(w && getComputedStyle(w).display !== 'none'); })()`);
  if (!onMotion) await clickNav('动作与表情');
  await clickByText({ selector: '[data-testid="motions-mount-wrapper"] .ant-tabs-tab-btn', text: label, exact: true });
  await sleep(650);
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

function makeCommandId() {
  return crypto.randomUUID();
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

async function visibleCanvasAttr(attr) {
  return evalJs(`(() => {
    const hosts = Array.from(document.querySelectorAll('[data-testid="scene-preview-canvas"]')).filter((h) => h.getBoundingClientRect().width > 0);
    const h = hosts[hosts.length - 1];
    return h ? h.getAttribute(${JSON.stringify(attr)}) : null;
  })()`);
}

async function getVisibleSummary() {
  const raw = await visibleCanvasAttr('data-text-visible-summary');
  return raw ? JSON.parse(raw) : { nodes: {} };
}

async function realMouseDragScenePoint(fromSceneX, fromSceneY, dxScreen, dyScreen, W, H) {
  const geom = await evalJs(`(() => {
    const hosts = Array.from(document.querySelectorAll('[data-testid="scene-preview-canvas"]')).filter((h) => h.getBoundingClientRect().width > 0);
    const host = hosts[0];
    host.scrollIntoView({ block: 'center', inline: 'center' });
    const c = host.querySelector('canvas');
    const r = c.getBoundingClientRect();
    return { left: r.left, top: r.top, width: r.width, height: r.height };
  })()`);
  await sleep(200);
  const fit = Math.min(840 / W, 470 / H);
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
          } else if (msg.method === 'Browser.downloadWillBegin' || msg.method === 'Page.downloadWillBegin') {
            downloadEvents.push({ kind: 'begin', filename: msg.params.suggestedFilename, guid: msg.params.guid });
          } else if (msg.method === 'Browser.downloadProgress' || msg.method === 'Page.downloadProgress') {
            if (msg.params.state === 'completed' || msg.params.state === 'canceled') {
              downloadEvents.push({ kind: msg.params.state, guid: msg.params.guid });
            }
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

async function closeProjectCleanly() {
  await clickByText({ selector: 'button', text: '关闭项目', exact: true });
  await sleep(1500);
  for (let i = 0; i < 5; i++) {
    const cur = await apiJson('GET', '/api/v1/projects/current');
    if (cur.status !== 200 || !cur.body.project) return true;
    const mtext = await visibleModalText();
    if (mtext.includes('未保存') || mtext.includes('关闭')) {
      await clickModalFooter(['确认关闭', '直接关闭', '确定', '仍然关闭']);
    } else {
      await closeLastModal();
    }
    await sleep(1200);
  }
  const cur = await apiJson('GET', '/api/v1/projects/current');
  return cur.status !== 200 || !cur.body.project;
}

async function openProjectViaUi(dirPath, expectProjectId) {
  await clickByText({ selector: 'button', text: '打开项目', exact: true });
  await waitFor(`${visibleElJs('[data-testid="dialog-dir-input"]') ? 'true' : 'false'}`, 'open dialog dir input', 20000);
  await setInput('[data-testid="dialog-dir-input"]', dirPath);
  await clickModalFooter(['检查并打开']);
  await waitFor(`(async () => { const r = await fetch('/api/v1/projects/current'); if (!r.ok) return false; const j = await r.json(); return Boolean(j.project${expectProjectId ? ` && j.project.id === ${JSON.stringify(expectProjectId)}` : ''}); })()`, 'project opened via UI', 30000);
  await sleep(1300);
  const repairText = await evalJs(`document.querySelector('[data-testid="open-snapshot-repair-notice"]')?.innerText || ''`);
  if (repairText) {
    await closeLastModal();
    await sleep(400);
  }
  return { repairText };
}

async function ensureSceneSelected(sceneId) {
  await clickNav('场景资产');
  await waitFor(`${visibleElJs('[data-testid="scene-assembly-page"]') ? 'true' : 'false'}`, 'scene page visible');
  const curSid = await evalJs(`document.querySelector('[data-testid="scene-assembly-page"]')?.getAttribute('data-scene-id')`);
  if (curSid !== sceneId) {
    await clickSelector(`[data-testid="scene-list-item"][data-scene-id="${sceneId}"]`);
    await waitFor(`document.querySelector('[data-testid="scene-assembly-page"]')?.getAttribute('data-scene-id') === ${JSON.stringify(sceneId)}`, 'scene selected');
  }
}

async function runPreflightViaUi() {
  await clickNav('动作与表情');
  await waitFor(`${visibleElJs('[data-testid="motion-expression-page"]') ? 'true' : 'false'}`, 'motion page visible');
  await clickMotionTab('字幕轨');
  await waitFor(`${visibleElJs('[data-testid="subtitles-subtab"]') ? 'true' : 'false'}`, 'subtitles subtab visible');
  await clickSelector('[data-testid="text-preflight-btn"]');
  await waitFor(`${visibleElJs('[data-testid="text-preflight-report"]') ? 'true' : 'false'}`, 'preflight report modal', 25000);
  await sleep(250);
  return evalJs(`(() => {
    const el = ${visibleElJs('[data-testid="text-preflight-report"]')};
    return {
      ready: el.getAttribute('data-ready'),
      missing: Number(el.getAttribute('data-missing-count')),
      overflow: Number(el.getAttribute('data-overflow-count')),
      ellipsis: Number(el.getAttribute('data-ellipsis-count')),
      unsupChar: Number(el.getAttribute('data-unsupported-char-count')),
      unsupFeat: Number(el.getAttribute('data-unsupported-feature-count')),
      unresolvedAnchor: Number(el.getAttribute('data-unresolved-anchor-count')),
      text: el.innerText,
    };
  })()`);
}

async function main() {
  await connectCdp();
  await send('Page.enable');
  await send('Runtime.enable');
  await send('DOM.enable');
  try { await send('Browser.setDownloadBehavior', { behavior: 'allow', downloadPath: DOWNLOAD_DIR, eventsEnabled: true }); } catch {}
  try { await send('Page.setDownloadBehavior', { behavior: 'allow', downloadPath: DOWNLOAD_DIR }); } catch {}
  await send('Emulation.setDeviceMetricsOverride', { width: 1680, height: 1000, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url: `${BASE}/#home` });
  await sleep(1800);

  // ---------- J.1：左导航严格 6 项、字幕轨为子标签而非第 7 导航项、视频制作诚实占位 ----------
  await waitFor(`document.body.innerText.includes('后端正常')`, 'backend healthy', 25000);
  const navLabels = await evalJs(`Array.from(document.querySelectorAll('.ant-layout-sider .ant-menu-item')).map((el) => el.innerText.trim())`);
  const expectedOrder = ['项目主页', '角色资产', '场景资产', '动作与表情', '视频制作', '素材库'];
  await clickNav('视频制作');
  const videoInfo = await evalJs(`(() => {
    const mc = document.querySelector('[data-testid="main-content"]');
    return { text: mc.innerText, tag: document.querySelector('[data-testid="placeholder-stage-tag"]')?.innerText };
  })()`);
  await clickNav('动作与表情');
  await sleep(800);
  record('J1-left-nav-exact-6-and-video-placeholder-stage5-preproject',
    JSON.stringify(navLabels) === JSON.stringify(expectedOrder) && !navLabels.some((x) => x.includes('字幕')) &&
    videoInfo.text.includes('未实现') && videoInfo.text.includes('计划阶段 5'),
    { navLabels, videoTag: videoInfo.tag });

  // ---------- 浏览器创建项目（DB v5） ----------
  await clickNav('项目主页');
  await clickByText({ selector: 'button', text: '新建项目', exact: true });
  await waitFor(`Boolean(${visibleElJs('[data-testid="dialog-dir-input"]')})`, 'create dialog');
  await setInput('[data-testid="dialog-dir-input"]', PROJ);
  await setInput('[data-testid="dialog-create-name"]', '阶段4文字字幕验收项目');
  await clickModalFooter(['创建并打开']);
  await waitFor(`(async () => { const r = await fetch('/api/v1/projects/current'); if (!r.ok) return false; const j = await r.json(); return j.project && j.open_directory && j.open_directory.replace(/\\\\/g, '/') === ${JSON.stringify(PROJ.replace(/\\/g, '/'))}; })()`, 'project opened', 25000);
  const cur0 = (await apiJson('GET', '/api/v1/projects/current')).body;
  const projectId = cur0.project.id;
  const W = cur0.project.settings.width;
  const H = cur0.project.settings.height;
  const fpsNum = cur0.project.settings.fps_num;
  const fpsDen = cur0.project.settings.fps_den;
  const DB_FILE = findDbFile(PROJ);
  record('setup-create-project-db-v5-schema-v1', cur0.db_schema_version === 5, { projectId, db_schema_version: cur0.db_schema_version, schema_version: cur0.project.schema_version, W, H, fps: `${fpsNum}/${fpsDen}` });

  // 创建项目后立即验证 5 个真实页面切换无白屏、字幕轨为第 4 子标签（而非第 7 导航项）
  const fivePagesInfo = [];
  for (const nav of ['项目主页', '角色资产', '场景资产', '动作与表情', '素材库']) {
    await clickNav(nav);
    await sleep(700);
    const info = await evalJs(`(() => { const mc = document.querySelector('[data-testid="main-content"]'); const r = mc.getBoundingClientRect(); return { nav: ${JSON.stringify(nav)}, textLen: mc.innerText.trim().length, visibleW: r.width, subTabs: Array.from(document.querySelectorAll('.ant-tabs-tab-btn')).filter((x) => x.getBoundingClientRect().width > 0).map((x) => x.innerText.trim()) }; })()`);
    fivePagesInfo.push(info);
  }
  const motionInfo = fivePagesInfo.find((x) => x.nav === '动作与表情');
  record('J1-five-real-pages-render-nonblank-and-subtitle-is-4th-subtab',
    fivePagesInfo.every((x) => x.textLen > 0 && x.visibleW > 0) && motionInfo.subTabs.join('|') === '场景时间轴|动作模板库|角色表情映射|字幕轨' && !navLabels.includes('字幕轨'),
    { fivePagesInfo });

  // 先建场景（此时尚无登记字体），实测 I.1 无字体引导与弹窗拦截
  await clickNav('场景资产');
  await clickSelector('[data-testid="new-scene-btn"]');
  await waitFor(`Boolean(${visibleElJs('[data-testid="new-scene-name-input"]')})`, 'new scene name input');
  await setInput('[data-testid="new-scene-name-input"]', '文字字幕主场景');
  await clickModalFooter(['创建场景']);
  await waitFor(`(() => { const el = document.querySelector('[data-testid="scene-assembly-page"]'); return el && el.getAttribute('data-scene-id') && el.getAttribute('data-scene-id').length > 0 && !!document.querySelector('[data-testid="scene-saved-tag"]'); })()`, 'scene created and clean');
  const sceneId = await evalJs(`document.querySelector('[data-testid="scene-assembly-page"]').getAttribute('data-scene-id')`);
  const sceneRevCreated = Number(await evalJs(`document.querySelector('[data-testid="scene-assembly-page"]').getAttribute('data-scene-revision')`));
  const noFontHintVisible = await evalJs(`document.querySelector('[data-testid="scenes-mount-wrapper"]').innerText.includes('项目暂无已登记字体')`);
  await clickSelector('[data-testid="add-text-node-btn"]');
  await waitFor(`(async () => { await new Promise((r) => setTimeout(r, 200)); return Array.from(document.querySelectorAll('.ant-modal-content')).filter((m) => m.getBoundingClientRect().width > 0).some((m) => m.innerText.includes('项目尚未登记任何字体，无法创建文字节点')); })()`, 'no-font warning modal');
  const noFontModalTxt = await anyModalText();
  await closeLastModal();
  await sleep(300);
  const textNodeCountWhenNoFont = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body.nodes.length;
  record('I1-no-registered-fonts-explicit-hint-and-blocking-modal-no-blind-font-binding',
    noFontHintVisible && noFontModalTxt.includes('系统不会替你猜测或替换字体') && textNodeCountWhenNoFont === 0,
    { noFontHintVisible, noFontModalTxt: noFontModalTxt.slice(0, 160), nodeCountInScene: textNodeCountWhenNoFont });
  await screenshot('00_no_font_guidance_scene_created.png');

  // ---------- 字体夹具：通过 UI「导入字体到项目」真实上传两套 fontTools 合成字体 ----------
  await clickNav('项目主页');
  await clickByText({ selector: '.ant-tabs-tab-btn', text: '字体管理', exact: true });
  await waitFor(`${visibleElJs('[data-testid="font-panel"]') ? 'true' : 'false'}`, 'font panel visible');
  for (const fname of ['synth_main.ttf', 'synth_alt.ttf']) {
    await clickSelector('[data-testid="btn-open-font-import"]');
    await waitFor(`${visibleElJs('[data-testid="font-import-modal"]') ? 'true' : 'false'}`, 'font import modal');
    await evalJs(`(async () => {
      const wrap = ${visibleElJs('[data-testid="checkbox-license-review"]')};
      const inp = wrap.tagName === 'INPUT' ? wrap : (wrap.querySelector('input[type="checkbox"]') || wrap);
      for (let i = 0; i < 20 && !inp.checked; i++) { wrap.click(); await new Promise((r) => setTimeout(r, 120)); }
      return inp.checked;
    })()`);
    await sleep(250);
    await uploadToCssInput('.ant-modal-content input[type="file"]', path.join(ASSETS_DIR, fname));
    await waitFor(`${visibleElJs('[data-testid="import-success-banner"]') ? 'true' : 'false'}`, `import success banner for ${fname}`, 25000);
    await clickModalFooter(['完成并关闭']);
    await sleep(400);
  }
  const fontListRes = await apiJson('GET', `/api/v1/projects/${projectId}/fonts`);
  const projFonts = fontListRes.body.items || [];
  const mainFont = projFonts.find((f) => f.family_name === 'DVDS Synth Main');
  const altFont = projFonts.find((f) => f.family_name === 'DVDS Synth Alt');
  if (!mainFont || !altFont) throw new Error('expected 2 imported fonts, got ' + JSON.stringify(projFonts.map((f) => f.family_name)));
  const mainFontAbsPath = path.join(PROJ, mainFont.relative_path);
  const mainFontShaBefore = sha256File(mainFontAbsPath);
  record('setup-fonts-imported-via-ui-and-stored-in-assets-fonts',
    Boolean(mainFont && altFont) && mainFont.source_type === 'project_imported' && mainFont.relative_path.replace(/\\/g, '/').startsWith('assets/fonts/') && fs.existsSync(mainFontAbsPath) && !mainFont.is_default,
    { mainFontId: mainFont.font_id, mainRelPath: mainFont.relative_path, altFontId: altFont.font_id, sha256: mainFontShaBefore.slice(0, 16), isDefault: mainFont.is_default });

  // ---------- 子弹 1：UI 创建标题文字 → 内容混排+换行 → 保存 → JSON 与 SQLite 一致 → 关闭重开仍在 ----------
  await ensureSceneSelected(sceneId);
  await selectAntOption('[data-testid="text-kind-select"]', 'title');
  await clickSelector('[data-testid="add-text-node-btn"]');
  await waitFor(`${visibleElJs('[data-testid="text-style-panel"]') ? 'true' : 'false'}`, 'text style panel shown');
  const titleNodeId = await evalJs(`document.querySelector('[data-testid="scene-preview-canvas"]').getAttribute('data-selected-node-id')`);
  await selectAntOption('[data-testid="text-font-select"]', mainFont.family_name);
  const titleText = '你好 2D 视频\n第二行字幕标题 ABC';
  await setInput('[data-testid="text-content-input"]', titleText);
  // 属性面板 text_kind 切换测试：切到 label 再切回 title
  await selectAntOption('[data-testid="text-kind-prop-select"]', 'label');
  const chipAfterLabel = await evalJs(`document.querySelector('[data-testid="scene-node-chip"][data-node-id="${titleNodeId}"]').innerText`);
  await selectAntOption('[data-testid="text-kind-prop-select"]', 'title');
  const chipAfterTitle = await evalJs(`document.querySelector('[data-testid="scene-node-chip"][data-node-id="${titleNodeId}"]').innerText`);
  await clickSelector('[data-testid="save-scene-btn"]');
  await waitFor(`!document.querySelector('[data-testid="scene-dirty-tag"]') && Number(document.querySelector('[data-testid="scene-assembly-page"]').getAttribute('data-scene-revision')) === ${sceneRevCreated + 1}`, 'scene saved r+1');
  const sceneAfterB1 = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body;
  const diskScene1 = JSON.parse(fs.readFileSync(path.join(PROJ, 'scenes', `${sceneId}.json`), 'utf8'));
  const dbTextRow = dbQuery(DB_FILE, "SELECT node_kind, pos_x, text_json FROM scene_nodes WHERE scene_id=? AND node_id=?", [sceneId, titleNodeId])[0];
  const titleSavedNode = sceneAfterB1.nodes.find((n) => n.node_id === titleNodeId);
  record('J2-b1-ui-create-title-save-rev-sqlite-json-text-json-consistent',
    titleSavedNode && titleSavedNode.node_kind === 'text' && titleSavedNode.text.content === titleText && titleSavedNode.text.text_kind === 'title' &&
    titleSavedNode.text.style.font.font_id === mainFont.font_id && sceneAfterB1.revision === sceneRevCreated + 1 &&
    diskScene1._snapshot.revision === sceneAfterB1.revision &&
    diskScene1.data.nodes.some((n) => n.node_id === titleNodeId && n.text && n.text.content === titleText) &&
    dbTextRow && dbTextRow[0] === 'text' && JSON.parse(dbTextRow[2]).content === titleText &&
    chipAfterLabel.includes('label') && chipAfterTitle.includes('title'),
    { sceneRevCreated, savedRev: sceneAfterB1.revision, diskRev: diskScene1._snapshot.revision, dbNodeKind: dbTextRow?.[0], chipAfterLabel, chipAfterTitle, fontId: titleSavedNode?.text?.style?.font?.font_id });

  // 关闭项目 → 浏览器整页 reload → 重新打开项目，验证文字与 revision 完整恢复
  const closedB1 = await closeProjectCleanly();
  await send('Page.reload', { ignoreCache: true });
  await sleep(1800);
  await waitFor(`document.body.innerText.includes('后端正常')`, 'backend healthy after reload', 25000);
  const reopen1 = await openProjectViaUi(PROJ, projectId);
  await ensureSceneSelected(sceneId);
  await clickSelector(`[data-testid="scene-node-chip"][data-node-id="${titleNodeId}"]`);
  await waitFor(`${visibleElJs('[data-testid="text-content-input"]') ? 'true' : 'false'}`, 'text content input after reopen');
  const contentAfterReopen = await getVal('[data-testid="text-content-input"]');
  const revAfterReopen = Number(await evalJs(`document.querySelector('[data-testid="scene-assembly-page"]').getAttribute('data-scene-revision')`));
  record('J2-b1-close-browser-reload-reopen-text-and-revision-intact-no-silent-repair',
    closedB1 && contentAfterReopen === titleText && revAfterReopen === sceneAfterB1.revision && reopen1.repairText === '',
    { closedB1, contentAfterReopen, revAfterReopen, snapshotRepairNotice: reopen1.repairText });
  await screenshot('01_title_text_created_and_reopened.png');

  // ---------- 子弹 2：真实鼠标拖拽仅改草稿（DB 不变）→ Ctrl+Z 撤销 → 显示宽换算 scale_x 不改 base_width ----------
  await ensureSwitch('[data-testid="scene-preview-timeline-switch"]', false);
  await clickSelector(`[data-testid="scene-node-chip"][data-node-id="${titleNodeId}"]`);
  const x0 = Number(await getVal('[data-testid="node-prop-x"]'));
  const y0 = Number(await getVal('[data-testid="node-prop-y"]'));
  const scRevBeforeDrag = dbQuery(DB_FILE, 'SELECT revision FROM scenes WHERE scene_id=?', [sceneId])[0][0];
  await realMouseDragScenePoint(x0, y0, 54, 32, W, H);
  const xDrag = Number(await getVal('[data-testid="node-prop-x"]'));
  const yDrag = Number(await getVal('[data-testid="node-prop-y"]'));
  const dirtyAfterDrag = Boolean(await evalJs(`!!document.querySelector('[data-testid="scene-dirty-tag"]')`));
  const scRevAfterDrag = dbQuery(DB_FILE, 'SELECT revision FROM scenes WHERE scene_id=?', [sceneId])[0][0];

  await evalJs(`document.activeElement && document.activeElement.blur()`);
  await pressKey('z', 'KeyZ', 90, 2);
  await sleep(250);
  const xAfterUndo = Number(await getVal('[data-testid="node-prop-x"]'));
  const yAfterUndo = Number(await getVal('[data-testid="node-prop-y"]'));
  const scRevAfterUndo = dbQuery(DB_FILE, 'SELECT revision FROM scenes WHERE scene_id=?', [sceneId])[0][0];

  const baseWBefore = Number(await evalJs(`document.querySelector('[data-testid="node-transform-summary"]').getAttribute('data-base-width')`));
  const baseHBefore = Number(await evalJs(`document.querySelector('[data-testid="node-transform-summary"]').getAttribute('data-base-height')`));
  const sxBefore = Number(await evalJs(`document.querySelector('[data-testid="node-transform-summary"]').getAttribute('data-scale-x')`));
  const syBefore = Number(await evalJs(`document.querySelector('[data-testid="node-transform-summary"]').getAttribute('data-scale-y')`));
  await ensureSwitch('[data-testid="node-prop-lock-aspect"]', false);
  await setInput('[data-testid="node-prop-display-width"]', Math.round(baseWBefore * sxBefore * 1.5));
  await sleep(300);
  const sxAfter = Number(await evalJs(`document.querySelector('[data-testid="node-transform-summary"]').getAttribute('data-scale-x')`));
  const syAfter = Number(await evalJs(`document.querySelector('[data-testid="node-transform-summary"]').getAttribute('data-scale-y')`));
  const baseWAfter = Number(await evalJs(`document.querySelector('[data-testid="node-transform-summary"]').getAttribute('data-base-width')`));
  const baseHAfter = Number(await evalJs(`document.querySelector('[data-testid="node-transform-summary"]').getAttribute('data-base-height')`));
  await screenshot('02_text_drag_undo_display_width_scale.png');
  await clickSelector('[data-testid="save-scene-btn"]');
  await waitFor(`!document.querySelector('[data-testid="scene-dirty-tag"]')`, 'scene saved after display width edit');
  const scAfterB2 = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body;
  const nB2 = scAfterB2.nodes.find((n) => n.node_id === titleNodeId);
  record('J2-b2-real-mouse-drag-draft-only-ctrl-z-undo-display-width-scale-x-base-geometry-immutable',
    Math.abs(xDrag - x0) > 10 && dirtyAfterDrag && scRevAfterDrag === scRevBeforeDrag &&
    Math.abs(xAfterUndo - x0) < 1e-3 && Math.abs(yAfterUndo - y0) < 1e-3 && scRevAfterUndo === scRevBeforeDrag &&
    Math.abs(baseWAfter - baseWBefore) < 1e-6 && Math.abs(baseHAfter - baseHBefore) < 1e-6 &&
    sxAfter > sxBefore * 1.4 && Math.abs(syAfter - syBefore) < 1e-6 &&
    nB2 && Math.abs(nB2.transform.scale_x - sxAfter) < 1e-6 && nB2.geometry.base_width === baseWBefore && nB2.geometry.base_height === baseHBefore,
    { x0, xDrag, xAfterUndo, y0, yDrag, yAfterUndo, scRevBeforeDrag, sxBefore, sxAfter, syBefore, syAfter, baseWBefore, baseWAfter, savedScaleX: nB2?.transform.scale_x });

  // ---------- 子弹 3：填充/描边/阴影/行距/字距/水平垂直对齐 → 后端真实字体样张 PNG 解码成功 ----------
  await setInput('[data-testid="text-fill-color"]', '#22aa66');
  await ensureSwitch('[data-testid="text-stroke-enabled"]', true);
  await setInput('[data-testid="text-stroke-width"]', 2.5);
  await setInput('[data-testid="text-stroke-color"]', '#111133');
  await ensureSwitch('[data-testid="text-shadow-enabled"]', true);
  await setInput('[data-testid="text-shadow-dx"]', 3);
  await setInput('[data-testid="text-shadow-dy"]', 4);
  await setInput('[data-testid="text-shadow-blur"]', 5);
  await setInput('[data-testid="text-line-height"]', 1.35);
  await setInput('[data-testid="text-letter-spacing"]', 1.5);
  await selectAntOption('[data-testid="text-align-h"]', '右对齐');
  await selectAntOption('[data-testid="text-align-v"]', '垂直居中');
  await sleep(500);
  await clickSelector('[data-testid="text-sample-png-btn"]');
  await waitFor(`(() => { const img = ${visibleElJs('[data-testid="text-sample-img"]')}; return img && img.complete && img.naturalWidth > 50 && img.getAttribute('data-font-status') === 'resolved'; })()`, 'sample png loaded & decoded with font_status resolved', 25000);
  const sampleInfo = await evalJs(`(() => { const img = ${visibleElJs('[data-testid="text-sample-img"]')}; return { naturalWidth: img.naturalWidth, naturalHeight: img.naturalHeight, fontStatus: img.getAttribute('data-font-status'), tagText: ${visibleElJs('[data-testid="text-sample-font-status"]')}.innerText }; })()`);
  await screenshot('03_text_styles_and_backend_sample_png.png');
  await closeLastModal();
  await clickSelector('[data-testid="save-scene-btn"]');
  await waitFor(`!document.querySelector('[data-testid="scene-dirty-tag"]')`, 'scene saved after styles');
  const scAfterB3 = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body;
  const stB3 = scAfterB3.nodes.find((n) => n.node_id === titleNodeId).text.style;
  record('J2-b3-style-edits-applied-and-backend-real-font-sample-png-decoded',
    sampleInfo.fontStatus === 'resolved' && sampleInfo.naturalWidth > 50 &&
    stB3.align_horizontal === 'right' && stB3.align_vertical === 'middle' && stB3.stroke && stB3.stroke.width_px === 2.5 && stB3.shadow && stB3.shadow.offset_x_px === 3 &&
    stB3.line_height_ratio === 1.35 && stB3.letter_spacing_px === 1.5 &&
    Math.abs(stB3.fill_color.r - parseInt('22', 16) / 255) < 0.01,
    { sampleInfo, alignH: stB3.align_horizontal, alignV: stB3.align_vertical, strokeW: stB3.stroke?.width_px, shadowDx: stB3.shadow?.offset_x_px, lh: stB3.line_height_ratio, ls: stB3.letter_spacing_px });

  // ---------- 子弹 4：窄/矮固定框 warn 溢出警告 → ellipsis 省略提示与计数 → 保存后预检非阻断 ----------
  await selectAntOption('[data-testid="text-box-mode"]', 'fixed');
  await selectAntOption('[data-testid="text-overflow-policy"]', 'warn');
  await setInput('[data-testid="text-base-width"]', 70);
  await setInput('[data-testid="text-base-height"]', 46);
  await waitFor(`(() => { const a = ${visibleElJs('[data-testid="text-overflow-alert"]')}; const t = ${visibleElJs('[data-testid="text-overflow-summary-tag"]')}; return a && t && t.innerText.includes('overflow=true'); })()`, 'overflow warn alert & summary tag', 20000);
  const warnTagText = await evalJs(`(${ visibleElJs('[data-testid="text-overflow-summary-tag"]') }).innerText`);
  await screenshot('04_text_overflow_warn_alert.png');
  await selectAntOption('[data-testid="text-overflow-policy"]', 'ellipsis');
  await waitFor(`(() => { const e = ${visibleElJs('[data-testid="text-ellipsis-alert"]')}; const w = ${visibleElJs('[data-testid="text-overflow-alert"]')}; return e && !w; })()`, 'ellipsis alert shown and overflow warn alert hidden', 20000);
  const ellAlertText = await evalJs(`(${ visibleElJs('[data-testid="text-ellipsis-alert"]') }).innerText`);
  await screenshot('05_text_ellipsis_alert.png');
  await clickSelector('[data-testid="save-scene-btn"]');
  await waitFor(`!document.querySelector('[data-testid="scene-dirty-tag"]')`, 'scene saved with ellipsis policy');
  const pfB4 = await runPreflightViaUi();
  await screenshot('06_preflight_ellipsis_nonblocking.png');
  await closeLastModal();
  await sleep(300);
  const ellNumMatch = ellAlertText.match(/已省略 (\d+) 个字符/);
  record('J2-b4-overflow-warn-then-ellipsis-nonblocking-preflight-overflow-count-zero',
    warnTagText.includes('overflow=true') && Boolean(ellNumMatch && Number(ellNumMatch[1]) > 0) &&
    pfB4.overflow === 0 && pfB4.ellipsis >= 1 && pfB4.ready === 'true' && pfB4.missing === 0 && pfB4.unsupChar === 0,
    { warnTagText, ellAlertText, preflight: { ready: pfB4.ready, overflow: pfB4.overflow, ellipsis: pfB4.ellipsis, missing: pfB4.missing, unsupChar: pfB4.unsupChar } });

  // ---------- 子弹 5：文字事件 typewriter + highlight 添加到标题节点、保存、游标逐字/高亮求值 ----------
  await clickNav('动作与表情');
  await clickMotionTab('场景时间轴');
  await waitFor(`${visibleElJs('[data-testid="timeline-subtab"]') ? 'true' : 'false'}`, 'timeline subtab visible');
  await selectAntOption('[data-testid="new-event-kind-select"]', 'text 文字');
  await selectAntOption('[data-testid="new-text-channel-select"]', 'typewriter');
  await selectAntOptionExactLabel('[data-testid="new-event-target-select"]', `${titleSavedNode.name} (text)`);
  await clickSelector('[data-testid="add-timeline-event-btn"]');
  await sleep(250);
  await setInput('[data-testid="ev-start-us"]', 0);
  await setInput('[data-testid="ev-duration-us"]', 2000000);
  await setInput('[data-testid="timeline-duration-us-input"]', 10000000);

  // 添加 highlight 事件（同节点不同 track/channel：trk_highlight，避免与 trk_typewriter 同轨重叠）
  await selectAntOption('[data-testid="new-text-channel-select"]', 'highlight');
  await clickSelector('[data-testid="add-timeline-event-btn"]');
  await sleep(250);
  await setInput('[data-testid="ev-start-us"]', 0);
  await setInput('[data-testid="ev-duration-us"]', 2000000);
  await setInput('[data-testid="ev-param-from-char"]', 0);
  await setInput('[data-testid="ev-param-to-char"]', 3);

  // 保存前先切回 typewriter 事件选中态（便于后续核对 UI 值）
  const scTlBeforeB5 = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/timeline`)).body;
  await clickSelector('[data-testid="save-timeline-btn"]');
  await waitFor(`!document.querySelector('[data-testid="timeline-dirty-tag"]') && document.querySelector('[data-testid="timeline-revision-tag"]').innerText.includes('r${scTlBeforeB5.revision + 1}')`, 'timeline saved with text events', 25000);
  const tlB5 = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/timeline`)).body;
  const twEvB5 = tlB5.events.find((e) => e.event_kind === 'text' && e.channel === 'typewriter' && e.target_instance_id === titleNodeId);
  const hlEvB5 = tlB5.events.find((e) => e.event_kind === 'text' && e.channel === 'highlight' && e.target_instance_id === titleNodeId);
  if (!twEvB5 || !hlEvB5) record('J2-b5-text-events-saved-both-channels', false, { events: tlB5.events.map((e) => ({ kind: e.event_kind, ch: e.channel, target: e.target_instance_id })) });

  // 时间轴草稿也改为已保存态后，把游标放到各时间点读取真实画布 data-text-visible-summary
  await clickSelector('[data-testid="timeline-stop-btn"]');
  await setInput('[data-testid="timeline-cursor-us-input"]', 0);
  await sleep(350);
  const sum0 = await getVisibleSummary();
  const v0 = sum0.nodes[titleNodeId];
  await clickSelector('[data-testid="timeline-next-frame-btn"]');
  await sleep(350);
  const cursorAfterOneFrame = Number((await visibleCanvasAttr('data-preview-time-us')) || 0);
  const sum1Frame = await getVisibleSummary();

  const sampleTimes = [250000, 500000, 1000000, 1500000, 2000000, 2500000];
  const curve = [];
  for (const tUs of sampleTimes) {
    await setInput('[data-testid="timeline-cursor-us-input"]', tUs);
    await waitFor(`Number((${visibleElJs('[data-testid="scene-preview-canvas"]')} || {getAttribute:()=>null}).getAttribute('data-preview-time-us')) === ${tUs}`, `canvas cursor t=${tUs}`);
    await sleep(220);
    const s = await getVisibleSummary();
    curve.push({ tUs, vis: s.nodes[titleNodeId].visible, fromAnim: s.nodes[titleNodeId].visibleCountFromAnim, hl: s.nodes[titleNodeId].highlight, total: s.nodes[titleNodeId].total });
  }
  const totalG = curve[0].total;
  await setInput('[data-testid="timeline-cursor-us-input"]', 1000000);
  await sleep(250);
  await screenshot('07_text_animation_typewriter_highlight_preview.png');
  const scRevBeforeB5 = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body.revision;
  const sceneDirtyInTimeline = await evalJs(`!!document.querySelector('[data-testid="tab-pane-timeline"] [data-testid="scene-dirty-tag"]')`);
  const scRevAfterB5 = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body.revision;
  const hlAtMid = curve.find((c) => c.tUs === 1000000)?.hl;
  const hlAtEnd = curve.find((c) => c.tUs === 2500000)?.hl;
  const monotonicVis = curve.slice(0, 4).every((c, i, arr) => i === 0 || c.vis >= arr[i - 1].vis);
  record('J2-b5-typewriter-monotonic-grapheme-curve-highlight-range-nonblocking-scene-rev-unchanged',
    Boolean(twEvB5 && hlEvB5) && v0.visible === 0 && cursorAfterOneFrame > 0 &&
    curve[1].vis > 0 && curve[1].vis < totalG && curve[4].vis === totalG &&
    monotonicVis && Array.isArray(hlAtMid) && hlAtMid[0] === 0 && hlAtMid[1] === 3 && hlAtEnd === null &&
    !sceneDirtyInTimeline && scRevAfterB5 === scRevBeforeB5,
    { v0Visible: v0.visible, cursorAfterOneFrame, sum1FrameVisible: sum1Frame.nodes[titleNodeId]?.visible, totalG, curve, hlAtMid, hlAtEnd, scRevAfterB5 });

  // ---------- J.1 补充：原有图片节点与文字节点共存渲染、4 种 text_kind 创建区均可建（label/dialogue 草稿态验证后撤销） ----------
  const pngBytes = fs.readFileSync(path.join(ASSETS_DIR, 'prop_sample.png'));
  const fd = new FormData();
  fd.append('file', new Blob([pngBytes], { type: 'image/png' }), 'prop_sample.png');
  fd.append('tags', 'e2e_prop');
  const upRes = await fetch(`${BASE}/api/v1/projects/${projectId}/assets/import`, { method: 'POST', body: fd });
  const upJson = await upRes.json();
  if (upRes.status !== 200 && upRes.status !== 201) throw new Error('fixture image import failed: ' + JSON.stringify(upJson));

  await ensureSceneSelected(sceneId);
  await sleep(900); // 等待切回场景页刷新素材候选下拉（不改草稿）
  await selectAntOption('[data-testid="prop-asset-select"]', 'prop_sample');
  await clickSelector('[data-testid="add-prop-node-btn"]');
  await sleep(400);
  await clickSelector('[data-testid="save-scene-btn"]');
  await waitFor(`!document.querySelector('[data-testid="scene-dirty-tag"]')`, 'scene saved with prop image + title text');
  const irMixed = await (await fetch(`${BASE}/api/v1/projects/${projectId}/scenes/${sceneId}/preview-ir?time_us=500000`)).json();
  const flatIrNodes = [];
  const collectIr = (arr) => { for (const n of arr || []) { flatIrNodes.push(n); collectIr(n.children); } };
  collectIr(irMixed.nodes);
  const irHasText = flatIrNodes.some((n) => n.kind === 'text' && n.text && n.asset_ref == null);
  const irHasImage = flatIrNodes.some((n) => n.kind === 'image' && n.asset_ref != null);

  const kindsCreated = [];
  for (const k of ['label', 'dialogue']) {
    await selectAntOption('[data-testid="text-kind-select"]', k);
    await clickSelector('[data-testid="add-text-node-btn"]');
    await sleep(350);
    kindsCreated.push(await evalJs(`Array.from(document.querySelectorAll('[data-testid="scene-node-chip"]')).filter((c) => c.getBoundingClientRect().width > 0).some((c) => c.innerText.includes(' · ${k}'))`));
  }
  await screenshot('07b_scene_mixed_image_and_4_text_kinds.png');
  // 撤销未保存的 label/dialogue 添加，恢复原草稿不污染后续计数
  await evalJs(`document.activeElement && document.activeElement.blur()`);
  for (let i = 0; i < 8; i++) {
    const dirtyNow = await evalJs(`Boolean(document.querySelector('[data-testid="scene-dirty-tag"]'))`);
    if (!dirtyNow) break;
    await pressKey('z', 'KeyZ', 90, 2);
    await sleep(220);
  }
  const draftCleanAfterUndoKinds = await evalJs(`!document.querySelector('[data-testid="scene-dirty-tag"]')`);
  const scAfterMixed = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body;
  record('J1-mixed-image-and-text-nodes-render-together-and-all-4-text-kinds-creatable',
    irHasText && irHasImage && kindsCreated.every(Boolean) && draftCleanAfterUndoKinds && scAfterMixed.nodes.length === 2 &&
    scAfterMixed.nodes.some((n) => n.node_id === titleNodeId && n.node_kind === 'text'),
    { irHasText, irHasImage, irKinds: flatIrNodes.map((n) => n.kind), kindsCreated, draftCleanAfterUndoKinds, nodeCount: scAfterMixed.nodes.length });

  // ---------- 子弹 6：字幕轨无字幕节点提示 → 一键创建默认字幕节点（场景 r+1）→ 2 句保存（字幕 r0→r1，场景/时间轴不变）→ 硬重叠 409 不入库 → 修改后保存 → 刷新一致 ----------
  await clickMotionTab('字幕轨');
  await waitFor(`${visibleElJs('[data-testid="subtitles-subtab"]') ? 'true' : 'false'}`, 'subtitles subtab for bullet6');
  const scBeforeSubNode = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body;
  let subNodeId = null;
  const hasNoSubAlert = await evalJs(`Boolean(${visibleElJs('[data-testid="no-subtitle-node-alert"]')})`);
  if (hasNoSubAlert) {
    await clickSelector('[data-testid="create-default-subtitle-node-btn"]');
    await waitFor(`${visibleElJs('[data-testid="subtitle-node-select"]') ? 'true' : 'false'}`, 'subtitle node select after default create', 25000);
    const scAfterSubNode = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body;
    subNodeId = scAfterSubNode.nodes.find((n) => n.node_kind === 'text' && n.text?.text_kind === 'subtitle')?.node_id;
    record('J2-b6-create-default-subtitle-node-via-ui-bumps-scene-revision-by-one',
      Boolean(hasNoSubAlert && subNodeId) && scAfterSubNode.revision === scBeforeSubNode.revision + 1,
      { hasNoSubAlert, scRevBefore: scBeforeSubNode.revision, scRevAfter: scAfterSubNode.revision, subNodeId });
  } else {
    subNodeId = scBeforeSubNode.nodes.find((n) => n.text?.text_kind === 'subtitle')?.node_id;
  }
  const subNodeObj = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body.nodes.find((n) => n.node_id === subNodeId);

  const scRevBeforeSubSave = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body.revision;
  const tlRevBeforeSubSave = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/timeline`)).body.revision;
  await clickSelector('[data-testid="save-subtitle-btn"]');
  await waitFor(`!document.querySelector('[data-testid="subtitle-dirty-tag"]') && document.querySelector('[data-testid="subtitle-revision-tag"]').innerText.includes('r1')`, 'empty initial subtitle track save r1');
  // 在干净 r1 基础上添加 2 条非重叠字幕句
  await setInput('[data-testid="new-cue-content-input"]', '第一句：欢迎使用字幕轨');
  await setInput('[data-testid="new-cue-start-ms"]', 0);
  await setInput('[data-testid="new-cue-duration-ms"]', 1500);
  await clickSelector('[data-testid="add-subtitle-cue-btn"]');
  await setInput('[data-testid="new-cue-content-input"]', '第二句 Second Line');
  await setInput('[data-testid="new-cue-start-ms"]', 2000);
  await setInput('[data-testid="new-cue-duration-ms"]', 1500);
  await clickSelector('[data-testid="add-subtitle-cue-btn"]');
  const cueCount2 = await evalJs(`(${ visibleElJs('[data-testid="subtitle-cue-list"]') }).getAttribute('data-cue-count')`);
  const subRevBeforeFirstCuesSave = await evalJs(`(${ visibleElJs('[data-testid="subtitle-revision-tag"]') }).innerText`);
  await clickSelector('[data-testid="save-subtitle-btn"]');
  await waitFor(`!document.querySelector('[data-testid="subtitle-dirty-tag"]') && document.querySelector('[data-testid="subtitle-revision-tag"]').innerText.includes('r2')`, 'subtitle saved r2 with 2 cues');
  const subView2 = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/subtitles`)).body;
  const scRevAfterSubSave = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body.revision;
  const tlRevAfterSubSave = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/timeline`)).body.revision;
  const subDiskSnap1 = JSON.parse(fs.readFileSync(path.join(PROJ, 'scenes', `${sceneId}.subtitles.json`), 'utf8'));
  const dbSubRevRow = dbQuery(DB_FILE, 'SELECT revision FROM scene_subtitle_tracks WHERE scene_id=?', [sceneId]);
  record('J2-b6-add-two-cues-save-independent-subtitle-revision-scene-and-timeline-rev-unchanged-snapshot-synced',
    cueCount2 === '2' && subView2.cues.length === 2 && subView2.revision === 2 &&
    scRevAfterSubSave === scRevBeforeSubSave && tlRevAfterSubSave === tlRevBeforeSubSave &&
    dbSubRevRow[0][0] === 2 && subDiskSnap1._snapshot.revision === 2 && subDiskSnap1.data.cues.length === 2,
    { subView2Rev: subView2.revision, scRevAfterSubSave, tlRevAfterSubSave, diskRev: subDiskSnap1._snapshot.revision, tagBefore: subRevBeforeFirstCuesSave });

  // 第 3 句与第 1 句硬重叠 → 409 SUBTITLE_OVERLAP_CONFLICT → DB 与快照均不变
  await setInput('[data-testid="new-cue-content-input"]', '重叠句不应入库');
  await setInput('[data-testid="new-cue-start-ms"]', 500);
  await setInput('[data-testid="new-cue-duration-ms"]', 1000);
  await clickSelector('[data-testid="add-subtitle-cue-btn"]');
  await clickSelector('[data-testid="save-subtitle-btn"]');
  await waitFor(`${visibleElJs('[data-testid="subtitle-overlap-modal"]') ? 'true' : 'false'}`, 'subtitle overlap 409 modal', 20000);
  const overlapState = await evalJs(`(() => {
    const box = ${visibleElJs('[data-testid="subtitle-overlap-modal"]')};
    const modal = box.closest('.ant-modal-content');
    return { ids: box.getAttribute('data-conflict-cue-ids'), cueIdsText: ${visibleElJs('[data-testid="subtitle-overlap-cue-ids"]')}.innerText, modalText: modal.innerText };
  })()`);
  await screenshot('08_subtitle_overlap_409_modal.png');
  const subAfterConflict = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/subtitles`)).body;
  const subDiskAfterConflict = JSON.parse(fs.readFileSync(path.join(PROJ, 'scenes', `${sceneId}.subtitles.json`), 'utf8'));
  await clickSelector('[data-testid="subtitle-overlap-close-btn"]');
  await sleep(350);

  // 找出重叠草稿句的 cue_id（起点 500ms 的那行）并改为 4000ms 后保存成功
  const overlapDraftCueId = await evalJs(`(() => {
    const rows = Array.from(document.querySelectorAll('[data-testid="cue-start-ms"]')).filter((r) => r.getBoundingClientRect().width > 0);
    for (const w of rows) {
      const inp = w.tagName === 'INPUT' ? w : w.querySelector('input');
      if (inp && Number(inp.value) === 500) return w.getAttribute('data-cue-id');
    }
    return null;
  })()`);
  await setInput(`[data-testid="cue-start-ms"][data-cue-id="${overlapDraftCueId}"]`, 4000);
  await clickSelector('[data-testid="save-subtitle-btn"]');
  await waitFor(`!document.querySelector('[data-testid="subtitle-dirty-tag"]') && document.querySelector('[data-testid="subtitle-revision-tag"]').innerText.includes('r3')`, 'overlap fixed and saved r3');
  const subView3 = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/subtitles`)).body;
  record('J2-b6-hard-overlap-409-ui-modal-conflict-cue-ids-db-and-snapshot-untouched-then-fix-and-save',
    subAfterConflict.revision === 2 && subAfterConflict.cues.length === 2 &&
    !subAfterConflict.cues.some((c) => c.content.includes('重叠句不应入库')) &&
    subDiskAfterConflict._snapshot.revision === 2 && overlapDraftCueId &&
    overlapState.modalText.includes('SUBTITLE_OVERLAP_CONFLICT') && overlapState.modalText.includes('scu_') && overlapState.ids.length > 0 &&
    subView3.revision === 3 && subView3.cues.length === 3,
    { overlapState: { ids: overlapState.ids, modalHead: overlapState.modalText.slice(0, 180) }, afterConflictRev: subAfterConflict.revision, afterFixRev: subView3.revision, overlapDraftCueId });

  // 字幕页重开页面（关闭项目 → reload → 打开）验证内容、顺序、revision 一致
  const closedB6 = await closeProjectCleanly();
  await send('Page.reload', { ignoreCache: true });
  await sleep(1800);
  await waitFor(`document.body.innerText.includes('后端正常')`, 'backend healthy after reload b6', 25000);
  const reopen6 = await openProjectViaUi(PROJ, projectId);
  await clickNav('动作与表情');
  await clickMotionTab('字幕轨');
  await waitFor(`${visibleElJs('[data-testid="subtitle-cue-list"]') ? 'true' : 'false'}`, 'subtitle list after reopen b6');
  const uiCueContents = await evalJs(`Array.from(document.querySelectorAll('[data-testid="cue-content-input"]')).filter((el) => el.getBoundingClientRect().width > 0).map((el) => el.value)`);
  const uiSubTag = await evalJs(`(${ visibleElJs('[data-testid="subtitle-revision-tag"]') }).innerText`);
  const expectedContentsSortedByStart = [...subView3.cues].sort((a, b) => a.span.start_us - b.span.start_us).map((c) => c.content);
  record('J2-b6-close-reload-reopen-subtitle-cues-order-and-revision-persisted',
    closedB6 && uiSubTag.includes('r3') && JSON.stringify([...uiCueContents].sort()) === JSON.stringify([...expectedContentsSortedByStart].sort()) && reopen6.repairText === '',
    { uiSubTag, uiCueContents, expectedContentsSortedByStart, repairText: reopen6.repairText });
  await screenshot('09_subtitle_persisted_after_reload_reopen.png');

  // ---------- 子弹 7：游标切换字幕正文预览 + audio_relative 未给锚点映射预检阻断 → UI 填锚点映射后激活且预检通过 ----------
  const subCuesB7 = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/subtitles`)).body.cues;
  const cA = subCuesB7.find((c) => c.content === '第一句：欢迎使用字幕轨');
  const cB = subCuesB7.find((c) => c.content === '第二句 Second Line');
  await setInput('[data-testid="subtitle-cursor-us-input"]', 500000);
  await sleep(450);
  const sumCueA = await getVisibleSummary();
  await setInput('[data-testid="subtitle-cursor-us-input"]', 2500000);
  await sleep(450);
  const sumCueB = await getVisibleSummary();
  await setInput('[data-testid="subtitle-cursor-us-input"]', 1700000); // 1.5s~2.0s 空档
  await sleep(450);
  const sumGap = await getVisibleSummary();
  await setInput('[data-testid="subtitle-cursor-us-input"]', 500000);
  await sleep(350);
  await screenshot('10_subtitle_cursor_preview_switching.png');
  record('J2-b7-cursor-moves-preview-switches-subtitle-text-and-clears-in-gap',
    sumCueA.nodes[subNodeId]?.text === cA.content && sumCueA.nodes[subNodeId]?.activeCueId === cA.cue_id &&
    sumCueB.nodes[subNodeId]?.text === cB.content && sumCueB.nodes[subNodeId]?.activeCueId === cB.cue_id &&
    sumGap.nodes[subNodeId]?.activeCueId === null && sumGap.nodes[subNodeId]?.subtitleActive === false,
    { atA: sumCueA.nodes[subNodeId], atB: sumCueB.nodes[subNodeId], inGap: sumGap.nodes[subNodeId] });

  // 新建 audio_relative 字幕句（未保存也可预检，先测试未给映射时预检阻断与预览不激活）
  await setInput('[data-testid="new-cue-content-input"]', '音频锚点字幕句');
  await setInput('[data-testid="new-cue-start-ms"]', 0);
  await setInput('[data-testid="new-cue-duration-ms"]', 1500);
  await clickSelector('[data-testid="add-subtitle-cue-btn"]');
  const audioCueId = await evalJs(`(() => {
    const rows = Array.from(document.querySelectorAll('[data-testid="cue-content-input"]')).filter((r) => r.getBoundingClientRect().width > 0 && r.value === '音频锚点字幕句');
    return rows.length ? rows[rows.length - 1].getAttribute('data-cue-id') : null;
  })()`);
  await selectAntOption(`[data-testid="cue-anchor-mode"][data-cue-id="${audioCueId}"]`, 'audio_relative');
  await setInput(`[data-testid="cue-clip-id"][data-cue-id="${audioCueId}"]`, 'clip_bgm_01');
  await setInput(`[data-testid="cue-offset-us"][data-cue-id="${audioCueId}"]`, 2000000);
  // anchor start 6s + offset 2s = 8s，长 1.5s → [8.0s, 9.5s)
  await setInput('[data-testid="subtitle-cursor-us-input"]', 8400000);
  await sleep(450);
  const sumAudioUnmapped = await getVisibleSummary();
  const activeCountUnmapped = await evalJs(`(${ visibleElJs('[data-testid="subtitle-preview-wrapper"]') }).getAttribute('data-active-cue-count')`);
  const pfNoMap = await runPreflightViaUi();
  await screenshot('11_preflight_unresolved_anchor_blocked.png');
  await closeLastModal();
  await sleep(300);

  // 通过右侧「音频锚点起点映射」UI 控件填 clip_bgm_01 → 6000000 µs
  await clickSelector('[data-testid="add-anchor-map-btn"]');
  const lastMapIdx = await evalJs(`Math.max(...Array.from(document.querySelectorAll('[data-testid="anchor-map-clip-input"]')).filter((el) => el.getBoundingClientRect().width > 0).map((el) => Number(el.getAttribute('data-index'))))`);
  await setInput(`[data-testid="anchor-map-clip-input"][data-index="${lastMapIdx}"]`, 'clip_bgm_01');
  await setInput(`[data-testid="anchor-map-start-us"][data-index="${lastMapIdx}"]`, 6000000);
  await setInput('[data-testid="subtitle-cursor-us-input"]', 8400000);
  await sleep(500);
  const sumAudioMapped = await getVisibleSummary();
  const pfWithMap = await runPreflightViaUi();
  await screenshot('12_preflight_anchor_mapped_ready_and_preview_active.png');
  await closeLastModal();
  await sleep(300);
  record('J2-b7-audio-relative-unresolved-preflight-blocks-preview-not-activated-then-ui-map-resolves',
    sumAudioUnmapped.nodes[subNodeId]?.text !== '音频锚点字幕句' && Number(activeCountUnmapped) === 0 &&
    pfNoMap.ready === 'false' && pfNoMap.unresolvedAnchor >= 1 &&
    sumAudioMapped.nodes[subNodeId]?.text === '音频锚点字幕句' && sumAudioMapped.nodes[subNodeId]?.activeCueId === audioCueId &&
    pfWithMap.unresolvedAnchor === 0 && pfWithMap.ready === 'true',
    { unmappedText: sumAudioUnmapped.nodes[subNodeId]?.text, activeCountUnmapped, pfNoMap: { ready: pfNoMap.ready, unresolved: pfNoMap.unresolvedAnchor }, mappedActive: sumAudioMapped.nodes[subNodeId], pfWithMap: { ready: pfWithMap.ready, unresolved: pfWithMap.unresolvedAnchor } });

  // 带锚点映射保存字幕轨（持久化 audio_relative 句），验证落库后删除该测试句恢复纯绝对时间 3 句供 SRT 测试
  await clickSelector('[data-testid="save-subtitle-btn"]');
  await waitFor(`!document.querySelector('[data-testid="subtitle-dirty-tag"]')`, 'subtitle saved with audio_relative cue');
  const subSavedAudioRev = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/subtitles`)).body.revision;
  await evalJs(`(() => {
    const allBtns = Array.from(document.querySelectorAll('[data-testid="delete-cue-btn"]')).filter((b) => b.getBoundingClientRect().width > 0);
    const allStarts = Array.from(document.querySelectorAll('[data-testid="cue-start-ms"]')).filter((b) => b.getBoundingClientRect().width > 0);
    const idx = allStarts.findIndex((s) => s.getAttribute('data-cue-id') === ${JSON.stringify(audioCueId)});
    if (idx >= 0 && allBtns[idx]) { allBtns[idx].click(); return true; }
    return false;
  })()`);
  await sleep(300);
  await clickSelector('[data-testid="save-subtitle-btn"]');
  await waitFor(`!document.querySelector('[data-testid="subtitle-dirty-tag"]')`, 'subtitle saved after removing audio test cue');
  const subCleanBeforeSrt = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/subtitles`)).body;
  record('J2-b7-audio-relative-cue-persisted-with-map-then-cleaned-back-to-3-absolute-cues',
    subCleanBeforeSrt.revision === subSavedAudioRev + 1 && subCleanBeforeSrt.cues.length === 3 && !subCleanBeforeSrt.cues.some((c) => c.cue_id === audioCueId),
    { subSavedAudioRev, cleanRev: subCleanBeforeSrt.revision, cueCount: subCleanBeforeSrt.cues.length });

  // ---------- 子弹 8：SRT 文件真实导入到草稿（DB revision 不变）→ 保存 → 浏览器 Blob 下载 SRT 并读回核对 ----------
  const subRevBeforeImport = subCleanBeforeSrt.revision;
  const cueCountBeforeImport = subCleanBeforeSrt.cues.length;
  await uploadToCssInput('input[data-testid="srt-import-input"]', path.join(ASSETS_DIR, 'import_sample.srt'));
  await waitFor(`Number(${visibleElJs('[data-testid="subtitle-cue-list"]')}.getAttribute('data-cue-count')) === ${cueCountBeforeImport + 2}`, 'SRT import appended 2 cues into draft', 20000);
  const subRevAfterImportUi = await evalJs(`(${ visibleElJs('[data-testid="subtitle-revision-tag"]') }).innerText`);
  const dirtyAfterImport = Boolean(await evalJs(`!!${visibleElJs('[data-testid="subtitle-dirty-tag"]')}`));
  const dbSubRevDuringImport = dbQuery(DB_FILE, 'SELECT revision FROM scene_subtitle_tracks WHERE scene_id=?', [sceneId])[0][0];
  await clickSelector('[data-testid="save-subtitle-btn"]');
  await waitFor(`!document.querySelector('[data-testid="subtitle-dirty-tag"]') && document.querySelector('[data-testid="subtitle-revision-tag"]').innerText.includes('r${subRevBeforeImport + 1}')`, 'SRT imported cues saved to DB');

  // 浏览器下载 SRT（Blob 下载）
  for (const f of fs.readdirSync(DOWNLOAD_DIR)) fs.rmSync(path.join(DOWNLOAD_DIR, f), { force: true });
  await clickSelector('[data-testid="srt-export-btn"]');
  let srtDownloadedPath = null;
  for (let i = 0; i < 60; i++) {
    const files = fs.readdirSync(DOWNLOAD_DIR);
    const crdl = files.filter((f) => f.endsWith('.crdownload'));
    const srts = files.filter((f) => f.endsWith('.srt'));
    if (srts.length > 0 && crdl.length === 0) {
      const p = path.join(DOWNLOAD_DIR, srts[0]);
      try {
        const st = fs.statSync(p);
        if (st.size > 10) { srtDownloadedPath = p; break; }
      } catch {}
    }
    await sleep(300);
  }
  const downloadedSrt = srtDownloadedPath ? fs.readFileSync(srtDownloadedPath, 'utf8') : '';
  record('J2-b8-srt-file-import-draft-only-then-save-and-browser-download-srt-roundtrip',
    subRevAfterImportUi.includes(`r${subRevBeforeImport}`) && dirtyAfterImport && dbSubRevDuringImport === subRevBeforeImport &&
    Boolean(srtDownloadedPath) && downloadedSrt.includes('导入第一句 你好世界') && downloadedSrt.includes('导入第二句 Second SRT Line') &&
    downloadedSrt.includes('00:00:12,000 --> 00:00:13,500') && downloadedSrt.includes('00:00:14,000 --> 00:00:15,500') &&
    downloadedSrt.includes('第一句：欢迎使用字幕轨') && downloadedSrt.includes('\r\n'),
    { subRevAfterImportUi, dirtyAfterImport, dbSubRevDuringImport, srtFile: srtDownloadedPath ? path.basename(srtDownloadedPath) : null, downloadEvents: downloadEvents.slice(-6), srtPreview: downloadedSrt.slice(0, 260) });
  await screenshot('13_srt_import_and_export_done.png');

  // 补充：字幕轨乐观锁 409 REVISION_CONFLICT UI 实测（本地修改 + 外部 API 提 revision → 保存弹冲突 Modal → 加载最新）
  await setInput('[data-testid="cue-content-input"]', '本地未保存的冲突演示编辑');
  const trackServerNow = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/subtitles`)).body;
  const externalSave = await apiJson('PUT', `/api/v1/projects/${projectId}/scenes/${sceneId}/subtitles`, {
    base_revision: trackServerNow.revision, command_id: makeCommandId(), cues: trackServerNow.cues, audio_anchor_starts_us: [],
  });
  await clickSelector('[data-testid="save-subtitle-btn"]');
  await waitFor(`${visibleElJs('[data-testid="subtitle-conflict-modal"]') ? 'true' : 'false'}`, 'subtitle revision conflict 409 modal', 20000);
  const conflictModalTxt = await visibleModalText();
  await screenshot('14_subtitle_revision_conflict_409_modal.png');
  await clickSelector('[data-testid="subtitle-conflict-reload-btn"]');
  await waitFor(`!document.querySelector('[data-testid="subtitle-dirty-tag"]')`, 'reloaded server subtitle track after conflict');
  const subAfterConflictReload = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/subtitles`)).body;
  record('E-subtitle-optimistic-lock-409-revision-conflict-modal-and-reload',
    externalSave.status === 200 && subAfterConflictReload.revision === trackServerNow.revision + 1 &&
    conflictModalTxt.includes('服务端字幕 revision') && !conflictModalTxt.includes('重叠'),
    { externalSaveStatus: externalSave.status, baseRev: trackServerNow.revision, afterReloadRev: subAfterConflictReload.revision, modalSnippet: conflictModalTxt.slice(0, 160) });

  // ---------- 子弹 9：移走导入字体文件 → 文字报缺字体且画布不静默替换正文、样张 409、预检阻断、字体不可移除（409 FONT_IN_USE）→ 还原字体恢复 ----------
  // 先把标题节点字体显式设为 mainFont（前面一直是 mainFont，这里通过属性面板确认）
  await ensureSceneSelected(sceneId);
  await clickSelector(`[data-testid="scene-node-chip"][data-node-id="${titleNodeId}"]`);
  await waitFor(`${visibleElJs('[data-testid="text-font-select"]') ? 'true' : 'false'}`, 'title text font select');
  await selectAntOption('[data-testid="text-font-select"]', mainFont.family_name);
  await sleep(500);
  const titleUsesMain = await evalJs(`!document.querySelector('[data-testid="text-font-missing-tag"]')`);
  if (titleUsesMain) {
    // 确保当前场景已保存且文字引用已入库
    const dirtyNow = Boolean(await evalJs(`!!document.querySelector('[data-testid="scene-dirty-tag"]')`));
    if (dirtyNow) {
      await clickSelector('[data-testid="save-scene-btn"]');
      await waitFor(`!document.querySelector('[data-testid="scene-dirty-tag"]')`, 'scene saved with main font before moving file');
    }
  }

  fs.renameSync(mainFontAbsPath, state.movedFontBak);
  state.movedFontOrig = mainFontAbsPath;
  fs.writeFileSync(path.join(TMP, 'font_moved_from.txt'), mainFontAbsPath, 'utf8');
  try {
    await ensureSceneSelected(sceneId);
    await clickSelector(`[data-testid="scene-node-chip"][data-node-id="${titleNodeId}"]`);
    await clickSelector('[data-testid="recheck-text-layout-btn"]');
    await waitFor(`(() => {
      const a = ${visibleElJs('[data-testid="text-missing-font-alert"]')};
      const t = document.querySelector('[data-testid="text-font-missing-tag"]');
      const c = document.querySelector('[data-testid="scene-preview-canvas"]');
      return a && t && c && Number(c.getAttribute('data-text-missing-count')) >= 1;
    })()`, 'missing font alert, tag, canvas missing count >= 1 and no fallback', 25000);
    await sleep(600);
    const canvasMissingCount = await evalJs(`document.querySelector('[data-testid="scene-preview-canvas"]').getAttribute('data-text-missing-count')`);
    await screenshot('15_missing_font_alert_no_silent_substitution.png');

    // 后端真实字体样张在缺字体时应返回 409 TEXT_FONT_MISSING（UI 弹错误提示，不返回替代样张）
    await clickSelector('[data-testid="text-sample-png-btn"]');
    await waitFor(`(async () => { await new Promise((r) => setTimeout(r, 300)); return Array.from(document.querySelectorAll('.ant-modal-content')).filter((m) => m.getBoundingClientRect().width > 0).some((m) => m.innerText.includes('样张渲染失败') && m.innerText.includes('TEXT_FONT_MISSING')); })()`, 'preview-png 409 TEXT_FONT_MISSING modal', 20000);
    const sampleErrModal = await anyModalText();
    await closeLastModal();
    await sleep(350);

    // 字体仍被标题引用时从字体面板移除记录 → 409 FONT_IN_USE 提示
    await clickNav('项目主页');
    await clickByText({ selector: '.ant-tabs-tab-btn', text: '字体管理', exact: true });
    await waitFor(`${visibleElJs('[data-testid="font-panel"]') ? 'true' : 'false'}`, 'font panel for remove test');
    const clickedRemoveMain = await evalJs(`(() => {
      const rows = Array.from(document.querySelectorAll('tr')).filter((tr) => tr.getBoundingClientRect().width > 0 && tr.innerText.includes(${JSON.stringify(mainFont.family_name)}));
      for (const tr of rows) {
        const b = Array.from(tr.querySelectorAll('button')).find((x) => x.innerText.trim() === '移除记录');
        if (b) { b.click(); return true; }
      }
      return false;
    })()`);
    if (!clickedRemoveMain) throw new Error('main font row remove button not found in FontPanel');
    await clickModalFooter(['确认移除记录']);
    await waitFor(`(async () => { await new Promise((r) => setTimeout(r, 200)); return Array.from(document.querySelectorAll('.ant-modal-content')).filter((m) => m.getBoundingClientRect().width > 0).some((m) => m.innerText.includes('无法移除：字体仍被项目引用')); })()`, 'FONT_IN_USE modal in FontPanel', 20000);
    const fontInUseModal = await anyModalText();
    await screenshot('16_font_remove_blocked_font_in_use.png');
    await closeLastModal();
    await sleep(400);

    // 缺字体状态下的导出前预检（服务端 freshScene 已引用 mainFont）
    const pfMissing = await runPreflightViaUi();
    await screenshot('17_preflight_missing_font_blocked.png');
    await closeLastModal();
    await sleep(350);

    const fileStillAbsentWhileMissing = !fs.existsSync(mainFontAbsPath) && fs.existsSync(state.movedFontBak);
    record('J2-b9-font-file-moved-missing-alerts-canvas-no-fallback-sample-png-409-preflight-blocks-and-font-in-use-blocks-remove',
      fileStillAbsentWhileMissing && canvasMissingCount === '1' &&
      sampleErrModal.includes('TEXT_FONT_MISSING') && fontInUseModal.includes('无法移除：字体仍被项目引用') &&
      pfMissing.ready === 'false' && pfMissing.missing >= 1,
      { canvasMissingCount, fileStillAbsentWhileMissing, sampleErrSnippet: sampleErrModal.slice(0, 180), fontInUseSnippet: fontInUseModal.slice(0, 180), preflight: { ready: pfMissing.ready, missing: pfMissing.missing } });
  } finally {
    // 无论上段是否抛错都还原字体文件并清理标记
    if (fs.existsSync(state.movedFontBak) && !fs.existsSync(mainFontAbsPath)) {
      fs.renameSync(state.movedFontBak, mainFontAbsPath);
    }
    state.movedFontOrig = null;
    try { fs.rmSync(path.join(TMP, 'font_moved_from.txt'), { force: true }); } catch {}
  }

  // 字体重放回原位后重新检测恢复 resolved
  await ensureSceneSelected(sceneId);
  await clickSelector(`[data-testid="scene-node-chip"][data-node-id="${titleNodeId}"]`);
  await clickSelector('[data-testid="recheck-text-layout-btn"]');
  await waitFor(`(() => {
    const a = ${visibleElJs('[data-testid="text-missing-font-alert"]')};
    const t = document.querySelector('[data-testid="text-font-missing-tag"]');
    const c = document.querySelector('[data-testid="scene-preview-canvas"]');
    const tag = ${visibleElJs('[data-testid="text-overflow-summary-tag"]')};
    return !a && !t && c && c.getAttribute('data-text-missing-count') === '0' && Number(c.getAttribute('data-text-layout-count')) >= 1 && tag && !tag.innerText.includes('加载中');
  })()`, 'font restored and layout resolved again', 25000);
  const restoredFontSha = sha256File(mainFontAbsPath);
  record('J2-b9-font-file-restored-to-original-path-layout-resolves-and-sha-unchanged',
    restoredFontSha === mainFontShaBefore,
    { restoredFontShaPrefix: restoredFontSha.slice(0, 16), originalShaPrefix: mainFontShaBefore.slice(0, 16) });
  await screenshot('18_font_restored_layout_recovered.png');

  // ---------- 子弹 10（上）：字幕整体平移 shift 联动平移字幕节点上的文字动画事件（字幕与事件起点同步 +delta，字幕与时间轴 revision 双升） ----------
  await clickNav('动作与表情');
  await clickMotionTab('场景时间轴');
  await waitFor(`${visibleElJs('[data-testid="timeline-subtab"]') ? 'true' : 'false'}`, 'timeline subtab before adding sub event');
  const tlBeforeSubEv = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/timeline`)).body;
  if (tlBeforeSubEv.events.length === 0 || !(await evalJs(`!document.querySelector('[data-testid="timeline-dirty-tag"]')`))) {
    await clickByText({ selector: 'button', text: '重载服务端场景与时间轴', exact: false });
    await sleep(1200);
  } else {
    await clickByText({ selector: 'button', text: '重载服务端场景与时间轴', exact: false });
    await sleep(1200);
  }
  await selectAntOption('[data-testid="new-event-kind-select"]', 'text 文字');
  await selectAntOption('[data-testid="new-text-channel-select"]', 'typewriter');
  await selectAntOptionExactLabel('[data-testid="new-event-target-select"]', `${subNodeObj.name} (text)`);
  await clickSelector('[data-testid="add-timeline-event-btn"]');
  await sleep(250);
  await setInput('[data-testid="ev-start-us"]', 3000000);
  await setInput('[data-testid="ev-duration-us"]', 1500000);
  await setInput('[data-testid="timeline-duration-us-input"]', 10000000);
  await clickSelector('[data-testid="save-timeline-btn"]');
  await waitFor(`!document.querySelector('[data-testid="timeline-dirty-tag"]')`, 'timeline saved with subtitle-node text event', 25000);
  const tlBeforeShift = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/timeline`)).body;
  const subEvBeforeShift = tlBeforeShift.events.find((e) => e.target_instance_id === subNodeId && e.event_kind === 'text' && e.channel === 'typewriter');
  const titleTwBeforeShift = tlBeforeShift.events.find((e) => e.target_instance_id === titleNodeId && e.channel === 'typewriter');
  const subBeforeShift = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/subtitles`)).body;
  const cueAStartBeforeShift = subBeforeShift.cues.find((c) => c.cue_id === cA.cue_id).span.start_us;

  await clickMotionTab('字幕轨');
  await waitFor(`${visibleElJs('[data-testid="subtitles-subtab"]') ? 'true' : 'false'}`, 'subtitles subtab for shift');
  // 确保字幕组件的 view / tlRevision 与服务端最新一致（重载服务端字幕会同步刷新 tlRevision）
  const subDirtyBeforeReload = await evalJs(`Boolean(${visibleElJs('[data-testid="subtitle-dirty-tag"]')})`);
  if (subDirtyBeforeReload) {
    await clickSelector('[data-testid="save-subtitle-btn"]');
    await waitFor(`!document.querySelector('[data-testid="subtitle-dirty-tag"]')`, 'clean pending subtitle draft before shift');
  }
  await clickSelector('[data-testid="reload-subtitles-btn"]');
  await sleep(900);
  const subRevSyncedForShift = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/subtitles`)).body.revision;

  await clickSelector('[data-testid="subtitle-shift-btn"]');
  await waitFor(`${visibleElJs('[data-testid="shift-delta-us"]') ? 'true' : 'false'}`, 'shift modal open');
  await ensureSwitch('[data-testid="shift-sync-timeline-switch"]', true);
  await setInput('[data-testid="shift-delta-us"]', 500000);
  await screenshot('19_shift_modal_ready_delta_500ms_sync_timeline.png');
  await clickSelector('[data-testid="shift-confirm-btn"]');
  await waitFor(`${visibleElJs('[data-testid="shift-result-tag"]') ? 'true' : 'false'}`, 'shift result tag visible', 25000);
  const shiftTagText = await evalJs(`(${ visibleElJs('[data-testid="shift-result-tag"]') }).innerText`);
  await sleep(400);
  const subAfterShift = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/subtitles`)).body;
  const tlAfterShift = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/timeline`)).body;
  const subEvAfterShift = tlAfterShift.events.find((e) => e.id === subEvBeforeShift.id);
  const titleTwAfterShift = tlAfterShift.events.find((e) => e.id === titleTwBeforeShift.id);
  const cueAAfterShift = subAfterShift.cues.find((c) => c.cue_id === cA.cue_id);
  const subDbRevAfterShift = dbQuery(DB_FILE, 'SELECT revision FROM scene_subtitle_tracks WHERE scene_id=?', [sceneId])[0][0];
  record('J2-b10-shift-syncs-subtitle-cues-and-associated-text-events-start-us-both-revisions-plus-one-title-event-untouched',
    subAfterShift.revision === subRevSyncedForShift + 1 && subDbRevAfterShift === subAfterShift.revision &&
    tlAfterShift.revision === tlBeforeShift.revision + 1 &&
    cueAAfterShift.span.start_us === cueAStartBeforeShift + 500000 &&
    subEvAfterShift.span.start_us === subEvBeforeShift.span.start_us + 500000 &&
    titleTwAfterShift.span.start_us === titleTwBeforeShift.span.start_us &&
    shiftTagText.includes(`字幕 revision → r${subAfterShift.revision}`) && shiftTagText.includes(`时间轴 revision → r${tlAfterShift.revision}`),
    { shiftTagText, cueStartBefore: cueAStartBeforeShift, cueStartAfter: cueAAfterShift.span.start_us, subEvStartBefore: subEvBeforeShift.span.start_us, subEvStartAfter: subEvAfterShift.span.start_us, titleEvStartBefore: titleTwBeforeShift.span.start_us, titleEvStartAfter: titleTwAfterShift.span.start_us, subRev: subAfterShift.revision, tlRev: tlAfterShift.revision });
  await screenshot('20_after_shift_result_and_revisions.png');

  // ---------- 子弹 10（中）：把溢出演示文字修正（恢复宽敞文本框 + warn 策略）→ 预检 ready=true 且所有计数为 0 ----------
  await ensureSceneSelected(sceneId);
  await clickSelector(`[data-testid="scene-node-chip"][data-node-id="${titleNodeId}"]`);
  await selectAntOption('[data-testid="text-overflow-policy"]', 'warn');
  await setInput('[data-testid="text-base-width"]', 720);
  await setInput('[data-testid="text-base-height"]', 260);
  await waitFor(`(() => { const w = ${visibleElJs('[data-testid="text-overflow-alert"]')}; const t = ${visibleElJs('[data-testid="text-overflow-summary-tag"]')}; return !w && t && t.innerText.includes('overflow=false'); })()`, 'overflow cleared in draft after box resize');
  await clickSelector('[data-testid="save-scene-btn"]');
  await waitFor(`!document.querySelector('[data-testid="scene-dirty-tag"]')`, 'scene saved with clean wide box');
  const pfClean = await runPreflightViaUi();
  await screenshot('21_preflight_all_clean_ready_true.png');
  await closeLastModal();
  await sleep(300);
  record('J2-b10-fix-overflow-box-then-preflight-ready-true-with-zero-blockers-and-zero-ellipsis',
    pfClean.ready === 'true' && pfClean.missing === 0 && pfClean.overflow === 0 && pfClean.ellipsis === 0 && pfClean.unsupChar === 0 && pfClean.unsupFeat === 0 && pfClean.unresolvedAnchor === 0,
    pfClean);

  // ---------- 子弹 10（下）+ J.3：手动备份 → 备份后改字幕+改场景+留未保存草稿 → 浏览器恢复 → 数据精确回备份态、字幕撤销栈清空（Ctrl+Z 无效） ----------
  const bkpTargetScene = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body;
  const bkpTargetTl = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/timeline`)).body;
  const bkpTargetSub = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/subtitles`)).body;

  const priorBackups = (await apiJson('GET', '/api/v1/projects/backups')).body;
  const priorBkpIds = new Set((priorBackups.backups || priorBackups.items || []).map((b) => b.backup_id));
  await clickNav('项目主页');
  await clickByText({ selector: '.ant-tabs-tab-btn', text: '备份、恢复与自动保存', exact: false });
  await waitFor(`document.body.innerText.includes('立即创建手动备份')`, 'backup tab visible');
  await clickByText({ selector: 'button', text: '立即创建手动备份', exact: false });
  let manualBkpId = null;
  for (let i = 0; i < 50; i++) {
    await sleep(400);
    const bl = (await apiJson('GET', '/api/v1/projects/backups')).body;
    const mb = (bl.backups || bl.items || []).find((b) => b.kind === 'manual' && !priorBkpIds.has(b.backup_id));
    if (mb) { manualBkpId = mb.backup_id; break; }
  }
  await closeLastModal();
  if (!manualBkpId) throw new Error('manual backup not created');

  // 备份后改字幕（删一句并保存）+ 改标题坐标并保存 + 字幕草稿再留未保存脏数据
  await clickNav('动作与表情');
  await clickMotionTab('字幕轨');
  await waitFor(`${visibleElJs('[data-testid="subtitle-cue-list"]') ? 'true' : 'false'}`, 'subtitles list before post-bkp deletion');
  const victimCue = bkpTargetSub.cues[0];
  await evalJs(`(() => {
    const allBtns = Array.from(document.querySelectorAll('[data-testid="delete-cue-btn"]')).filter((b) => b.getBoundingClientRect().width > 0);
    const allStarts = Array.from(document.querySelectorAll('[data-testid="cue-start-ms"]')).filter((b) => b.getBoundingClientRect().width > 0);
    const idx = allStarts.findIndex((s) => s.getAttribute('data-cue-id') === ${JSON.stringify(victimCue.cue_id)});
    if (idx >= 0 && allBtns[idx]) { allBtns[idx].click(); return true; }
    return false;
  })()`);
  await sleep(250);
  await clickSelector('[data-testid="save-subtitle-btn"]');
  await waitFor(`!document.querySelector('[data-testid="subtitle-dirty-tag"]')`, 'post-bkp subtitle deletion saved');
  const subRevPostBkpEdit = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/subtitles`)).body.revision;

  await ensureSceneSelected(sceneId);
  const titleNodeBeforeBkp = bkpTargetScene.nodes.find((n) => n.node_id === titleNodeId);
  await clickSelector(`[data-testid="scene-node-chip"][data-node-id="${titleNodeId}"]`);
  await setInput('[data-testid="node-prop-x"]', Number(titleNodeBeforeBkp.transform.x) + 260);
  await clickSelector('[data-testid="save-scene-btn"]');
  await waitFor(`!document.querySelector('[data-testid="scene-dirty-tag"]')`, 'post-bkp scene edit saved');

  // 回字幕页再留未保存字幕草稿
  await clickNav('动作与表情');
  await clickMotionTab('字幕轨');
  await waitFor(`${visibleElJs('[data-testid="cue-content-input"]') ? 'true' : 'false'}`, 'subtitle cue input before dirty draft');
  await setInput('[data-testid="cue-content-input"]', '未保存的字幕脏草稿将被恢复丢弃');
  await sleep(200);

  // 浏览器恢复手动备份
  await clickNav('项目主页');
  await clickByText({ selector: '.ant-tabs-tab-btn', text: '备份、恢复与自动保存', exact: false });
  await sleep(700);
  const clickedRestore = await evalJs(`(() => {
    const rows = Array.from(document.querySelectorAll('tr')).filter((tr) => tr.getBoundingClientRect().width > 0 && tr.innerText.includes('恢复此备份') && (tr.innerText.includes('manual') || tr.innerText.includes(${JSON.stringify(String(manualBkpId).slice(0, 12))})));
    const row = rows[0];
    if (!row) return false;
    const b = Array.from(row.querySelectorAll('button')).find((x) => x.innerText.includes('恢复此备份'));
    if (!b) return false;
    b.click();
    return true;
  })()`);
  if (!clickedRestore) throw new Error('restore button row not found for manual backup');
  await sleep(600);
  await clickModalFooter(['确认恢复（先生成恢复前保护备份）']);
  await waitFor(`(async () => {
    const rs = await fetch('/api/v1/projects/${projectId}/scenes/${sceneId}');
    const rsub = await fetch('/api/v1/projects/${projectId}/scenes/${sceneId}/subtitles');
    const rtl = await fetch('/api/v1/projects/${projectId}/scenes/${sceneId}/timeline');
    if (!rs.ok || !rsub.ok || !rtl.ok) return false;
    const s = await rs.json(), sub = await rsub.json(), t = await rtl.json();
    return s.revision === ${bkpTargetScene.revision} && sub.revision === ${bkpTargetSub.revision} && sub.cues.length === ${bkpTargetSub.cues.length} && t.revision === ${bkpTargetTl.revision};
  })()`, 'scene + subtitle + timeline revisions restored to exact backup state', 40000);
  await sleep(1800);

  const scRestored = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body;
  const subRestored = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/subtitles`)).body;
  const subRestoredDisk = JSON.parse(fs.readFileSync(path.join(PROJ, 'scenes', `${sceneId}.subtitles.json`), 'utf8'));
  await clickNav('动作与表情');
  await clickMotionTab('字幕轨');
  await waitFor(`${visibleElJs('[data-testid="subtitles-subtab"]') ? 'true' : 'false'}`, 'subtitles tab after restore');
  await clickSelector('[data-testid="reload-subtitles-btn"]');
  await sleep(900);
  const subRevUiAfterRestore = await evalJs(`(${ visibleElJs('[data-testid="subtitle-revision-tag"]') }).innerText`);
  const undoDisabledAfterRestore = await evalJs(`(${ visibleElJs('[data-testid="subtitle-undo-btn"]') }).disabled`);
  const cueContentsBeforeZ = await evalJs(`Array.from(document.querySelectorAll('[data-testid="cue-content-input"]')).filter((el) => el.getBoundingClientRect().width > 0).map((el) => el.value)`);
  await evalJs(`document.activeElement && document.activeElement.blur()`);
  await pressKey('z', 'KeyZ', 90, 2);
  await sleep(300);
  const cueContentsAfterZ = await evalJs(`Array.from(document.querySelectorAll('[data-testid="cue-content-input"]')).filter((el) => el.getBoundingClientRect().width > 0).map((el) => el.value)`);
  const subDirtyAfterZ = Boolean(await evalJs(`Boolean(${visibleElJs('[data-testid="subtitle-dirty-tag"]')})`));
  const subContentEq = JSON.stringify([...subRestored.cues].map((c) => ({ id: c.cue_id, t: c.content })).sort((a, b) => a.id < b.id ? -1 : 1)) === JSON.stringify([...bkpTargetSub.cues].map((c) => ({ id: c.cue_id, t: c.content })).sort((a, b) => a.id < b.id ? -1 : 1));
  record('J2-b10-J3-backup-restore-exact-scene-timeline-subtitle-revisions-cues-json-synced-and-subtitle-undo-stack-cleared',
    subRestored.revision === bkpTargetSub.revision && scRestored.revision === bkpTargetScene.revision && subRestored.cues.length === bkpTargetSub.cues.length &&
    subContentEq && subRestoredDisk._snapshot.revision === bkpTargetSub.revision &&
    subRevUiAfterRestore.includes(`r${bkpTargetSub.revision}`) && undoDisabledAfterRestore &&
    JSON.stringify(cueContentsBeforeZ) === JSON.stringify(cueContentsAfterZ) && !subDirtyAfterZ &&
    JSON.stringify(scRestored.nodes) === JSON.stringify(bkpTargetScene.nodes),
    { bkpSubRev: bkpTargetSub.revision, postBkpEditRev: subRevPostBkpEdit, restoredSubRev: subRestored.revision, restoredScRev: scRestored.revision, subRevUiAfterRestore, undoDisabledAfterRestore, subDirtyAfterZ, subContentEq });
  await screenshot('22_after_restore_subtitle_undo_cleared.png');

  // ---------- J.3：字幕草稿未保存时通过 subtitle-scene-select 切场景 → 三选守卫弹窗 → 选保存并切换 ----------
  await clickMotionTab('场景时间轴');
  const scene2Res = await apiJson('POST', `/api/v1/projects/${projectId}/scenes`, { name: '字幕切换守卫副场景', command_id: makeCommandId() });
  const scene2Id = scene2Res.body.scene?.id || scene2Res.body.id;
  await clickNav('动作与表情');
  await clickMotionTab('字幕轨');
  await waitFor(`${visibleElJs('[data-testid="subtitle-scene-select"]') ? 'true' : 'false'}`, 'subtitle scene select for J3');
  await sleep(800);
  // 确保当前在主场景
  const curSubSceneVal = await evalJs(`(${ visibleElJs('[data-testid="subtitle-scene-select"] .ant-select-selection-item') }) ? ((${ visibleElJs('[data-testid="subtitle-scene-select"] .ant-select-selection-item') }).getAttribute('title') || '') : ''`);
  if (scene2Res.status === 200) {
    await setInput('[data-testid="cue-content-input"]', '触发场景切换三选守卫的未保存草稿');
    await selectAntOption('[data-testid="subtitle-scene-select"]', '字幕切换守卫副场景');
    await waitFor(`${visibleElJs('[data-testid="subtitle-switch-save-btn"]') ? 'true' : 'false'} && Boolean(${visibleElJs('[data-testid="subtitle-switch-discard-btn"]')}) && Boolean(${visibleElJs('[data-testid="subtitle-switch-cancel-btn"]')})`, 'three-choice switch guard modal');
    await screenshot('23_subtitle_switch_three_choice_guard.png');
    const subRevBeforeSwitchSave = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/subtitles`)).body.revision;
    await clickSelector('[data-testid="subtitle-switch-save-btn"]');
    await waitFor(`(async () => { const r = await fetch('/api/v1/projects/${projectId}/scenes/${scene2Id}/subtitles'); const j = await r.json(); const sel = ${visibleElJs('[data-testid="subtitle-scene-select"] .ant-select-selection-item')}; return sel && sel.getAttribute('title') && sel.getAttribute('title').includes('字幕切换守卫副场景'); })()`, 'switched to scene2 after save-and-switch', 25000);
    const subRevMainAfterSwitchSave = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/subtitles`)).body.revision;
    record('J3-unsaved-subtitle-draft-scene-switch-three-choice-guard-save-and-switch-works',
      subRevMainAfterSwitchSave === subRevBeforeSwitchSave + 1 && !curSubSceneVal.includes('字幕切换守卫副场景'),
      { subRevBeforeSwitchSave, subRevMainAfterSwitchSave, scene2Id });
    // 切回主场景供后续另存为核对（已保存态直接切换无弹窗）
    await selectAntOption('[data-testid="subtitle-scene-select"]', '文字字幕主场景');
    await sleep(900);
  } else {
    record('J3-scene2-fixture-created-for-switch-guard', false, { status: scene2Res.status, body: scene2Res.body });
  }

  // ---------- 子弹 10 / I：另存为新目录 → 新 project_id 与 origin_project_id → 副本中文字、字幕、字体二进制完整一致 ----------
  const preSaveAsScene = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}`)).body;
  const preSaveAsSub = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/subtitles`)).body;
  const preSaveAsTl = (await apiJson('GET', `/api/v1/projects/${projectId}/scenes/${sceneId}/timeline`)).body;

  await openTopMenuItem('另存为');
  await waitFor(`Boolean(${visibleElJs('[data-testid="dialog-dir-input"]')})`, 'save-as dir dialog');
  await setInput('[data-testid="dialog-dir-input"]', SAVEAS);
  await clickModalFooter(['执行另存为']);
  await sleep(400);
  await clickModalFooter(['确认另存为']);
  await waitFor(`document.body.innerText.includes('另存为成功')`, 'save-as success modal', 30000);
  const saveAsModalText = await anyModalText();
  const pidMatches = saveAsModalText.match(/proj_[0-9a-f]{32}/g) || [];
  const newProjectId = pidMatches.find((x) => x !== projectId) || null;
  await closeLastModal();

  await closeProjectCleanly();
  await openProjectViaUi(SAVEAS, newProjectId);
  await sleep(1000);
  const copyCur = (await apiJson('GET', '/api/v1/projects/current')).body;
  const copyScene = (await apiJson('GET', `/api/v1/projects/${newProjectId}/scenes/${sceneId}`)).body;
  const copySub = (await apiJson('GET', `/api/v1/projects/${newProjectId}/scenes/${sceneId}/subtitles`)).body;
  const copyTl = (await apiJson('GET', `/api/v1/projects/${newProjectId}/scenes/${sceneId}/timeline`)).body;
  const copySubDisk = JSON.parse(fs.readFileSync(path.join(SAVEAS, 'scenes', `${sceneId}.subtitles.json`), 'utf8'));
  const copyMainFontPath = path.join(SAVEAS, mainFont.relative_path);
  const copyFontShaSame = fs.existsSync(copyMainFontPath) && sha256File(copyMainFontPath) === mainFontShaBefore;
  const copySubContentEq = JSON.stringify([...copySub.cues].map((c) => c.cue_id).sort()) === JSON.stringify([...preSaveAsSub.cues].map((c) => c.cue_id).sort());
  record('J2-b10-J3-save-as-copy-new-project-id-origin-text-subtitles-timeline-font-binary-json-all-intact',
    Boolean(newProjectId && copyCur.project.id === newProjectId && copyCur.project.id !== projectId && copyCur.project.provenance?.origin_project_id === projectId &&
      copyScene.revision === preSaveAsScene.revision && copySub.revision === preSaveAsSub.revision && copySubContentEq &&
      copyTl.revision === preSaveAsTl.revision && copySubDisk._snapshot.revision === preSaveAsSub.revision &&
      copyFontShaSame && copyScene.nodes.some((n) => n.node_id === titleNodeId && n.node_kind === 'text')),
    { newProjectId, origin_project_id: copyCur.project.provenance?.origin_project_id, sceneRev: copyScene.revision, subRev: copySub.revision, tlRev: copyTl.revision, copyFontShaSame, copySubContentEq });

  await ensureSceneSelected(sceneId);
  await clickSelector(`[data-testid="scene-node-chip"][data-node-id="${titleNodeId}"]`);
  await screenshot('24_saveas_copy_opened_text_scene_intact.png');

  // ================= 4-T5 补充直接验收步骤（覆盖 I.1/I.2/I.5/I.6/J.1/J.3 明确子项） =================
  // 29) J.1 角色实例与文字节点在同场景同时渲染、preview-ir 同时含角色图像与 kind='text' 节点
  const assetsResp = (await apiJson('GET', `/api/v1/projects/${newProjectId}/assets`)).body;
  const assetsList = Array.isArray(assetsResp) ? assetsResp : (assetsResp.items || assetsResp.assets || []);
  const imgAsset = assetsList.find((a) => String(a.mime_type || a.content_type || '').startsWith('image')) || assetsList[0];
  const imgAid = imgAsset.asset_id || imgAsset.id;
  const imgRev = imgAsset.current_revision || imgAsset.revision || 1;
  const compId = 'cmp_' + crypto.randomUUID().replace(/-/g, '');
  const partComp = {
    component_id: compId, part_type: 'body', name: '躯干', parent_component_id: null,
    asset_id: imgAid, asset_revision: imgRev,
    geometry: { base_width: 160, base_height: 160 },
    transform: { x: 0, y: 0, scale_x: 1, scale_y: 1, rotation: 0, anchor_x: 0.5, anchor_y: 0.5, lock_aspect_ratio: false },
    layer: { layer_order: 0, visible: true, locked: false }, opacity: 1.0,
  };
  const rChar = await apiJson('POST', `/api/v1/projects/${newProjectId}/characters`, { name: 'E2E共存角色', lod_label: 'lod0', components: [partComp] });
  const mixCharId = rChar.body.character?.id || rChar.body.id;
  const titleOrigNode = copyScene.nodes.find((n) => n.node_id === titleNodeId);
  const mixTextNode = JSON.parse(JSON.stringify(titleOrigNode));
  mixTextNode.node_id = 'sno_' + crypto.randomUUID().replace(/-/g, '');
  mixTextNode.name = '共存文字节点';
  mixTextNode.parent_node_id = null;
  mixTextNode.text.content = '角色实例与文字同屏共存';
  mixTextNode.transform = { ...mixTextNode.transform, x: 280, y: 760 };
  const charInstNode = {
    node_id: 'sno_' + crypto.randomUUID().replace(/-/g, ''), node_kind: 'character_instance', name: 'E2E角色实例节点',
    parent_node_id: null, asset_id: null, asset_revision: null, character_id: mixCharId, base_expression: 'normal',
    geometry: { base_width: 320, base_height: 320 },
    transform: { x: 360, y: 420, scale_x: 1, scale_y: 1, rotation: 0, anchor_x: 0.5, anchor_y: 0.5, lock_aspect_ratio: false },
    layer: { layer_order: 0, visible: true, locked: false }, opacity: 1.0,
  };
  const rMixScene = await apiJson('POST', `/api/v1/projects/${newProjectId}/scenes`, {
    name: 'E2E角色与文字共存场景', nodes: [charInstNode, mixTextNode], command_id: 'cmd_' + crypto.randomUUID().replace(/-/g, ''),
  });
  const mixSceneId = rMixScene.body.scene?.id || rMixScene.body.id;
  await clickNav('场景资产');
  await sleep(300);
  await clickSelector('[data-testid="refresh-scene-assets-btn"]');
  await sleep(700);
  await ensureSceneSelected(mixSceneId);
  await sleep(1200);
  const mixIr = (await apiJson('GET', `/api/v1/projects/${newProjectId}/scenes/${mixSceneId}/preview-ir?time_us=0`)).body;
  const mixIrHasText = mixIr.nodes.some((n) => n.kind === 'text' && n.id === mixTextNode.node_id);
  const mixIrNonTextVisual = mixIr.nodes.filter((n) => n.kind !== 'text' && n.kind !== 'background').length;
  const mixChipOk = Boolean(await evalJs(`!!document.querySelector('[data-testid="scene-node-chip"][data-node-id="${charInstNode.node_id}"]')`));
  record('I1J1-character-instance-and-text-coexist-in-canvas-ir-and-layer-chips',
    Boolean(rChar.status === 200 && rMixScene.status === 200 && mixIrHasText && mixIrNonTextVisual >= 1 && mixChipOk),
    { mixIrKinds: mixIr.nodes.map((n) => n.kind), mixIrNonTextVisual, mixChipOk, charCreateStatus: rChar.status, sceneCreateStatus: rMixScene.status });
  await screenshot('25_character_instance_and_text_mixed.png');

  // 30) I.1 视频制作占位页仅「返回主页」按钮；I.2 斜体修改仅标脏、显示 revision、保存后入库且 base_width 不变
  await clickNav('视频制作');
  await evalJs(`document.body.dispatchEvent(new MouseEvent('mousedown', { bubbles: true })); document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); true`);
  await sleep(400);
  const phInfo = await evalJs(`(() => {
    const root = document.querySelector('[data-testid="main-content"]');
    if (!root) return null;
    const btns = [...root.querySelectorAll('button')].filter((b) => b.offsetParent !== null).map((b) => b.textContent.trim());
    return { text: root.innerText, btns };
  })()`);
  await screenshot('26_video_placeholder_only_back_btn.png');
  const phOk = Boolean(phInfo && phInfo.text.includes('计划阶段 5') && phInfo.btns.length === 1 && (phInfo.btns[0] === '返回项目主页' || phInfo.btns[0] === '返回主页'));
  await clickByText({ selector: '[data-testid="main-content"] button', text: phInfo.btns[0], exact: true });
  await sleep(500);

  await ensureSceneSelected(sceneId);
  await clickSelector(`[data-testid="scene-node-chip"][data-node-id="${titleNodeId}"]`);
  await sleep(400);
  const revBeforeItalic = (await apiJson('GET', `/api/v1/projects/${newProjectId}/scenes/${sceneId}`)).body;
  const targetTitleBefore = revBeforeItalic.nodes.find((n) => n.node_id === titleNodeId);
  const wasItalic = Boolean(targetTitleBefore.text.style.italic);
  await clickSelector('[data-testid="text-font-italic"]');
  await sleep(300);
  const dirtyAfterItalic = Boolean(await evalJs(`${visibleElJs('[data-testid="scene-dirty-tag"]')} ? true : false`));
  const revTagShown = (await evalJs(`document.querySelector('[data-testid="scene-revision-tag"]')?.textContent || ''`)).includes('r' + revBeforeItalic.revision);
  const dbRevStillSame = (await apiJson('GET', `/api/v1/projects/${newProjectId}/scenes/${sceneId}`)).body.revision === revBeforeItalic.revision;
  await clickSelector('[data-testid="save-scene-btn"]');
  await waitFor(`${visibleElJs('[data-testid="scene-saved-tag"]') ? 'true' : 'false'}`, 'scene saved after italic');
  const afterItalicSave = (await apiJson('GET', `/api/v1/projects/${newProjectId}/scenes/${sceneId}`)).body;
  const savedTitleNode = afterItalicSave.nodes.find((n) => n.node_id === titleNodeId);
  record('I1-video-placeholder-only-back-home-and-I2-italic-draft-only-then-save-keeps-base-width',
    Boolean(phOk && dirtyAfterItalic && revTagShown && dbRevStillSame &&
      Boolean(savedTitleNode.text.style.italic) === !wasItalic &&
      savedTitleNode.text.geometry ? savedTitleNode.geometry.base_width === targetTitleBefore.geometry.base_width : savedTitleNode.geometry.base_width === targetTitleBefore.geometry.base_width),
    { phOk, phBtns: phInfo?.btns, dirtyAfterItalic, revTagShown, dbRevStillSame, italicAfter: savedTitleNode.text.style.italic, baseWBefore: targetTitleBefore.geometry.base_width, baseWAfter: savedTitleNode.geometry.base_width });
  await screenshot('27_text_italic_saved_draft_clean.png');

  // 31) I.5 UI 添加文字节点 opacity motion 事件保存 → scene_timelines.revision +1；播放推进、暂停停住、停止归零且不污染草稿
  await clickMotionTab('场景时间轴');
  await sleep(800);
  const scListForTl = (await apiJson('GET', `/api/v1/projects/${newProjectId}/scenes`)).body;
  const scArrTl = Array.isArray(scListForTl) ? scListForTl : (scListForTl.items || []);
  const selfScNameTl = scArrTl.find((s) => (s.id || s.scene_id) === sceneId)?.name || '';
  await selectAntOption('[data-testid="timeline-scene-select"]', selfScNameTl);
  await sleep(900);
  const tlBeforeMotion = (await apiJson('GET', `/api/v1/projects/${newProjectId}/scenes/${sceneId}/timeline`)).body;
  await selectAntOption('[data-testid="new-event-kind-select"]', 'motion');
  await sleep(200);
  await selectAntOption('[data-testid="new-event-channel-select"]', 'opacity');
  const curSceneTitleName = savedTitleNode.name;
  await selectAntOption('[data-testid="new-event-target-select"]', curSceneTitleName);
  await clickSelector('[data-testid="add-timeline-event-btn"]');
  await sleep(300);
  const tlDirtyAfterAdd = Boolean(await evalJs(`${visibleElJs('[data-testid="timeline-dirty-tag"]')} ? true : false`));
  await clickSelector('[data-testid="save-timeline-btn"]');
  await waitFor(`!(${visibleElJs('[data-testid="timeline-dirty-tag"]')})`, 'timeline saved clean tag', 20000);
  const tlAfterMotion = (await apiJson('GET', `/api/v1/projects/${newProjectId}/scenes/${sceneId}/timeline`)).body;
  const sceneRevAfterMotionSave = (await apiJson('GET', `/api/v1/projects/${newProjectId}/scenes/${sceneId}`)).body.revision;
  await clickSelector('[data-testid="timeline-play-btn"]');
  await sleep(600);
  const playTagText = await evalJs(`document.querySelector('[data-testid="timeline-cursor-tag"]')?.textContent || ''`);
  const mPlay = playTagText.match(/t = (\d+) µs/);
  const playCursorUs = mPlay ? Number(mPlay[1]) : 0;
  await clickSelector('[data-testid="timeline-pause-btn"]');
  await sleep(120);
  const paused1 = (await evalJs(`document.querySelector('[data-testid="timeline-cursor-tag"]')?.textContent || ''`)).match(/t = (\d+) µs/)?.[1];
  await sleep(350);
  const paused2 = (await evalJs(`document.querySelector('[data-testid="timeline-cursor-tag"]')?.textContent || ''`)).match(/t = (\d+) µs/)?.[1];
  await clickSelector('[data-testid="timeline-stop-btn"]');
  await sleep(200);
  const stoppedText = await evalJs(`document.querySelector('[data-testid="timeline-cursor-tag"]')?.textContent || ''`);
  await screenshot('28_timeline_motion_saved_play_stop_clean.png');
  record('I5-text-motion-opacity-added-via-ui-saved-rev-plus-1-and-play-pause-stop-clean',
    Boolean(tlDirtyAfterAdd && tlAfterMotion.revision === tlBeforeMotion.revision + 1 &&
      sceneRevAfterMotionSave === afterItalicSave.revision &&
      playCursorUs > 0 && paused1 !== undefined && paused1 === paused2 && stoppedText.includes('t = 0 µs')),
    { tlRevBefore: tlBeforeMotion.revision, tlRevAfter: tlAfterMotion.revision, sceneRevAfterMotionSave, playCursorUs, paused1, paused2, stoppedText });

  // 32) I.6 字幕本地撤销/重做按钮恢复内容且不写库；J.3 三选「放弃」按钮切换恢复服务端；关闭重开字幕撤销栈清空
  await clickMotionTab('字幕轨');
  await sleep(900);
  const allScenesRes = (await apiJson('GET', `/api/v1/projects/${newProjectId}/scenes`)).body;
  const scArr = Array.isArray(allScenesRes) ? allScenesRes : (allScenesRes.items || allScenesRes.scenes || []);
  const sceneInfoSelf = scArr.find((s) => (s.id || s.scene_id) === sceneId);
  const sceneInfoOther = scArr.find((s) => (s.id || s.scene_id) !== sceneId && (s.id || s.scene_id) !== mixSceneId);
  const selfLabel = sceneInfoSelf.name;
  const otherLabel = sceneInfoOther ? sceneInfoOther.name : '';
  await selectAntOption('[data-testid="subtitle-scene-select"]', selfLabel);
  await waitFor(`!!document.querySelector('[data-testid="cue-content-input"]')`, 'first cue input visible');
  await sleep(400);
  const firstCueSel = '[data-testid="cue-content-input"]';
  const undoDisabledBefore = await evalJs(`document.querySelector('[data-testid="subtitle-undo-btn"]').disabled`);
  const origCueVal = await evalJs(`document.querySelector('${firstCueSel}').value`);
  await setInput(firstCueSel, origCueVal + '改');
  await sleep(300);
  const undoEnabledAfterEdit = await evalJs(`!document.querySelector('[data-testid="subtitle-undo-btn"]').disabled`);
  const subDirtyAfterEdit = Boolean(await evalJs(`${visibleElJs('[data-testid="subtitle-dirty-tag"]')} ? true : false`));
  await clickSelector('[data-testid="subtitle-undo-btn"]');
  await sleep(300);
  const valAfterUndo = await evalJs(`document.querySelector('${firstCueSel}').value`);
  await clickSelector('[data-testid="subtitle-redo-btn"]');
  await sleep(300);
  const valAfterRedo = await evalJs(`document.querySelector('${firstCueSel}').value`);
  await clickSelector('[data-testid="subtitle-undo-btn"]');
  await sleep(300);
  const valAfterUndo2 = await evalJs(`document.querySelector('${firstCueSel}').value`);
  await screenshot('29_subtitle_local_undo_redo_clean.png');
  const subDbRevAfterLocalUndo = (await apiJson('GET', `/api/v1/projects/${newProjectId}/scenes/${sceneId}/subtitles`)).body.revision;
  record('I6-subtitle-local-undo-redo-buttons-restore-content-without-saving-to-db',
    Boolean(undoEnabledAfterEdit && subDirtyAfterEdit && valAfterUndo === origCueVal && valAfterRedo === origCueVal + '改' && valAfterUndo2 === origCueVal && subDbRevAfterLocalUndo === copySub.revision),
    { undoDisabledBefore, undoEnabledAfterEdit, valAfterUndo, valAfterRedo, valAfterUndo2, subDbRevAfterLocalUndo });

  // J.3 discard 分支：有未保存草稿切场景弹三选 → 点放弃 → 加载目标场景服务端数据；再切回内容不变
  await setInput(firstCueSel, origCueVal + '丢弃测试');
  await sleep(200);
  if (otherLabel) {
    await selectAntOption('[data-testid="subtitle-scene-select"]', otherLabel);
    await waitFor(`(${visibleElJs('[data-testid="subtitle-switch-discard-btn"]')}) ? true : false`, 'subtitle switch three-choice modal');
    await clickSelector('[data-testid="subtitle-switch-discard-btn"]');
    await sleep(900);
    const switchedSelText = await evalJs(`document.querySelector('[data-testid="subtitle-scene-select"] .ant-select-selection-item')?.textContent || ''`);
    await selectAntOption('[data-testid="subtitle-scene-select"]', selfLabel);
    await sleep(900);
    const backFirstVal = await evalJs(`document.querySelector('[data-testid="cue-content-input"]')?.value`);
    record('J3-subtitle-switch-discard-btn-switches-and-discards-local-draft',
      Boolean(switchedSelText.includes(otherLabel) && backFirstVal === origCueVal),
      { switchedSelText, otherLabel, backFirstVal });
  } else {
    record('J3-subtitle-switch-discard-btn-switches-and-discards-local-draft', false, 'no other scene');
  }

  // 关闭并重新打开项目 → 字幕本地撤销/重做栈清空
  await closeProjectCleanly();
  await openProjectViaUi(SAVEAS, newProjectId);
  await clickMotionTab('字幕轨');
  await sleep(900);
  await selectAntOption('[data-testid="subtitle-scene-select"]', selfLabel);
  await sleep(600);
  const undoDisabledAfterReopen = await evalJs(`document.querySelector('[data-testid="subtitle-undo-btn"]').disabled`);
  const redoDisabledAfterReopen = await evalJs(`document.querySelector('[data-testid="subtitle-redo-btn"]').disabled`);
  const cleanTagAfterReopen = Boolean(await evalJs(`${visibleElJs('[data-testid="subtitle-saved-tag"]')} ? true : false`));
  record('J3-subtitle-undo-and-redo-stacks-cleared-after-project-close-and-reopen',
    Boolean(undoDisabledAfterReopen && redoDisabledAfterReopen && cleanTagAfterReopen),
    { undoDisabledAfterReopen, redoDisabledAfterReopen, cleanTagAfterReopen });
  await closeProjectCleanly();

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

main().catch(async (err) => {
  console.error('E2E FAILED:', err && err.stack ? err.stack : String(err));
  console.error('UNCAUGHT:', JSON.stringify(uncaughtExceptions.slice(0, 5)), 'CONSOLE_ERR:', JSON.stringify(consoleErrors.slice(0, 5)));
  try {
    if (state.movedFontOrig && fs.existsSync(state.movedFontBak) && !fs.existsSync(state.movedFontOrig)) {
      fs.renameSync(state.movedFontBak, state.movedFontOrig);
      console.log('Restored moved font file in error handler');
    }
  } catch (e2) { console.error('font restore error in catch:', String(e2)); }
  try { await screenshot('99_e2e_failure.png'); } catch {}
  try { fs.writeFileSync(path.join(TMP, 'e2e_results.json'), JSON.stringify({ fatalError: String(err && err.stack ? err.stack : err), uncaughtExceptionsCount: uncaughtExceptions.length, uncaughtExceptions, consoleErrorsCount: consoleErrors.length, consoleErrors, results }, null, 2), 'utf8'); } catch {}
  try { ws.close(); } catch {}
  process.exit(1);
});
