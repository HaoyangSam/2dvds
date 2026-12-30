import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { spawnSync } from 'node:child_process';

const APP_PORT = Number(process.env.APP_PORT || 8000);
const CDP_PORT = Number(process.env.CDP_PORT || 9333);
const BASE = `http://127.0.0.1:${APP_PORT}`;
const TMP = process.env.E2E_TMP;
const PROJ = process.env.E2E_PROJ_DIR;
const SHOT_DIR = process.env.E2E_SHOT_DIR;
const FFMPEG_PATH = process.env.E2E_FFMPEG;
const PYTHON = process.env.E2E_PYTHON;
const REPO_ROOT = process.env.E2E_REPO_ROOT;
const EXPORT_DIR = process.env.E2E_EXPORT_DIR;
const FIXTURE_SPEC = JSON.parse(fs.readFileSync(process.env.E2E_FIXTURE_SPEC, 'utf-8'));
const PROJECT_NAME = '阶段7视频验收项目';

fs.mkdirSync(SHOT_DIR, { recursive: true });

const results = [];
const interactionAudit = [];
const uncaughtExceptions = [];
const consoleErrors = [];
const navLabels = [];
const interactionAuditCounts = { real_ui_mouse_keyboard_input: 0, api_fixture_preset_disclosed: 0 };
const boundaryFacts = {};
let ws = null;
let seq = 1;
const pending = new Map();
let finished = false;

function send(method, params = {}) {
  const id = seq++;
  return new Promise((resolve, reject) => {
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params }));
  });
}
async function evalJs(expr) {
  const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error(`JS eval error: ${JSON.stringify(r.exceptionDetails)}`);
  return r.result?.value;
}
async function screenshot(filename) {
  const full = path.join(SHOT_DIR, filename);
  const r = await send('Page.captureScreenshot', { format: 'png' });
  fs.writeFileSync(full, Buffer.from(r.data, 'base64'));
  return full;
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function waitFor(exprJs, label, timeoutMs = 30000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    try { if (await evalJs(exprJs)) return true; } catch {}
    await sleep(350);
  }
  throw new Error(`Timeout waiting for: ${label}`);
}
function visibleElJs(sel) {
  return `(() => {
    for (const el of document.querySelectorAll(${JSON.stringify(sel)})) {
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
// Verbatim timing pattern from proven stage 5/6 E2E: mouseMoved -> 60ms -> pressed -> 40ms -> released.
async function realMouseDownUpAt(x, y) {
  await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });
  await sleep(60);
  await send('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', buttons: 1, clickCount: 1 });
  await sleep(40);
  await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', buttons: 0, clickCount: 1 });
  interactionAudit.push({ type: 'real_ui_mouse_keyboard_input', detail: `mouse_click(${Math.round(x)},${Math.round(y)})` });
  interactionAuditCounts.real_ui_mouse_keyboard_input++;
}
async function clickSelector(sel) {
  const pt = await evalJs(`(async () => {
    for (let i = 0; i < 50; i++) {
      const el = ${visibleElJs(sel)};
      if (el && !el.disabled) {
        el.scrollIntoView({ block: 'center', inline: 'center' });
        await new Promise((r) => setTimeout(r, 80));
        const r = el.getBoundingClientRect();
        return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
      }
      await new Promise((res) => setTimeout(res, 100));
    }
    return null;
  })()`);
  if (!pt) throw new Error('clickSelector failed (not visible): ' + sel);
  await realMouseDownUpAt(pt.x, pt.y);
  await sleep(220);
}
async function clickByText({ selector = 'button', text, exact = true, inModal = false } = {}) {
  const r = await evalJs(`(async () => {
    const norm = (s) => String(s || '').replace(/\\s+/g, '');
    const want = norm(${JSON.stringify(text)});
    const exact = ${exact};
    for (let attempt = 0; attempt < 50; attempt++) {
      const root = ${inModal ? `Array.from(document.querySelectorAll('.ant-modal-content')).filter((m) => m.getBoundingClientRect().width > 0 && getComputedStyle(m.closest('.ant-modal-wrap')).display !== 'none').slice(-1)[0] || document.createElement('div')` : 'document.body'};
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
      const found = els.filter((el) => { const t = norm(el.innerText || el.textContent); return exact ? t === want : t.includes(want); });
      if (found.length > 0) {
        found[0].scrollIntoView({ block: 'center' });
        const r = found[0].getBoundingClientRect();
        return { ok: true, x: r.left + r.width / 2, y: r.top + r.height / 2, label: found[0].innerText.trim() };
      }
      await new Promise((res) => setTimeout(res, 100));
    }
    return null;
  })()`);
  if (!r || !r.ok) throw new Error(`clickByText not found: ${text} selector=${selector}`);
  await realMouseDownUpAt(r.x, r.y);
  await sleep(240);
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
          if (b) {
            b.scrollIntoView({ block: 'center' });
            const r = b.getBoundingClientRect();
            return { ok: true, x: r.left + r.width / 2, y: r.top + r.height / 2, label: b.innerText };
          }
        }
      }
      await new Promise((res) => setTimeout(res, 100));
    }
    return { err: 'button not found in visible modal' };
  })()`);
  if (!pos || pos.err) throw new Error('clickModalFooter failed wanted ' + JSON.stringify(textList));
  await realMouseDownUpAt(pos.x, pos.y);
  await sleep(450);
  return pos.label;
}
async function tryClickModalFooter(textList) {
  try { await clickModalFooter(textList); return true; } catch { return false; }
}
async function closeLastModal() {
  const pt = await evalJs(`(() => {
    const modals = Array.from(document.querySelectorAll('.ant-modal-content')).filter((m) => m.getBoundingClientRect().width > 0 && getComputedStyle(m.closest('.ant-modal-wrap')).display !== 'none');
    const m = modals[modals.length - 1];
    if (!m) return null;
    const b = m.querySelector('.ant-modal-close') || m.querySelector('.ant-modal-footer button');
    if (!b) return null;
    const r = b.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  })()`);
  if (pt) { await realMouseDownUpAt(pt.x, pt.y); await sleep(500); }
  return Boolean(pt);
}
async function visibleModalText() {
  return evalJs(`(() => {
    const modals = Array.from(document.querySelectorAll('.ant-modal-content')).filter((m) => m.getBoundingClientRect().width > 0 && getComputedStyle(m.closest('.ant-modal-wrap')).display !== 'none');
    const m = modals[modals.length - 1];
    return m ? m.innerText : '';
  })()`);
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
  await sleep(120);
  await evalJs(`(() => { const el = ${resolveInputJs(sel)}; if (el) { el.dispatchEvent(new Event('change', { bubbles: true })); el.blur(); } return true; })()`);
  await sleep(120);
  return getVal(sel);
}
async function fillInput(sel, value) {
  // 1) Genuine CDP mouse click focus + Ctrl+A + Input.insertText + Tab.
  const pt = await evalJs(`(() => {
    const el = ${resolveInputJs(sel)};
    if (!el) return null;
    el.scrollIntoView({ block: 'center', inline: 'center' });
    const r = el.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  })()`);
  if (pt) {
    await realMouseDownUpAt(pt.x, pt.y);
    await sleep(60);
    await send('Input.dispatchKeyEvent', { type: 'keyDown', modifiers: 2, key: 'a', code: 'KeyA', windowsVirtualKeyCode: 65 });
    await send('Input.dispatchKeyEvent', { type: 'keyUp', modifiers: 2, key: 'a', code: 'KeyA', windowsVirtualKeyCode: 65 });
    await send('Input.insertText', { text: String(value) });
    await send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Tab', code: 'Tab', windowsVirtualKeyCode: 9 });
    await send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Tab', code: 'Tab', windowsVirtualKeyCode: 9 });
  }
  interactionAudit.push({ type: 'real_ui_mouse_keyboard_input', detail: `keyboard_input(${sel}=${value})` });
  interactionAuditCounts.real_ui_mouse_keyboard_input++;
  await sleep(180);
  // 2) Verify controlled React value committed; fallback to proven native setter + blur commit.
  const got = await getVal(sel);
  const numTarget = Number(value);
  const okNum = Number.isFinite(numTarget) && got !== '' && got != null && Math.abs(Number(got) - numTarget) < 1e-6;
  if (got !== String(value) && !okNum) await setInput(sel, value);
  return getVal(sel);
}
async function getVal(sel) {
  return evalJs(`(() => { const el = ${resolveInputJs(sel)}; return el ? el.value : undefined; })()`);
}
async function selectAntOption(cssSel, optionTextIncludes) {
  const r = await evalJs(`(async () => {
    const wrap = ${visibleElJs(cssSel)};
    if (!wrap) return { err: 'select wrap not visible for ' + ${JSON.stringify(cssSel)} };
    const s = wrap.querySelector('.ant-select-selector') || (wrap.classList.contains('ant-select-selector') ? wrap : null);
    if (!s) return { err: 'select selector missing for ' + ${JSON.stringify(cssSel)} };
    const norm = (x) => String(x || '').replace(/\\s+/g, '');
    s.scrollIntoView({ block: 'center' });
    document.body.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true, view: window }));
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', keyCode: 27, bubbles: true }));
    await new Promise((res) => setTimeout(res, 220));
    s.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true, view: window }));
    await new Promise((res) => setTimeout(res, 450));
    const opts = Array.from(document.querySelectorAll('.ant-select-dropdown:not(.ant-select-dropdown-hidden) .ant-select-item-option')).filter((o) => o.getBoundingClientRect().width > 0 || getComputedStyle(o).display !== 'none');
    const target = opts.find((o) => norm(o.innerText).includes(norm(${JSON.stringify(optionTextIncludes)})) || norm(o.getAttribute('title') || '').includes(norm(${JSON.stringify(optionTextIncludes)})));
    if (!target) {
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', keyCode: 27, bubbles: true }));
      return { err: 'option missing', opts: opts.map((o) => o.innerText) };
    }
    const rc = target.getBoundingClientRect();
    return { ok: true, x: rc.left + rc.width / 2, y: rc.top + rc.height / 2, text: target.innerText };
  })()`);
  if (!r || !r.ok) throw new Error('selectAntOption failed: ' + cssSel + ' ' + JSON.stringify(r));
  await realMouseDownUpAt(r.x, r.y);
  await sleep(300);
  return r.text;
}
async function selectRetry(fn, cssSel, label, tries = 12) {
  let lastErr = null;
  for (let i = 0; i < tries; i++) {
    try { return await fn(cssSel, label); } catch (e) { lastErr = e; await sleep(450); }
  }
  throw lastErr || new Error('selectRetry failed ' + cssSel);
}
async function setSwitch(sel, wantOn) {
  const isOn = async () => await evalJs(`(() => { const el = ${visibleElJs(sel)}; if (!el) return null; return el.getAttribute('aria-checked') === 'true' || el.classList.contains('ant-switch-checked'); })()`);
  const cur = await isOn();
  if (cur === null) throw new Error('Switch missing: ' + sel);
  if (cur !== wantOn) { await clickSelector(sel); await sleep(250); }
  const after = await isOn();
  if (after !== wantOn) throw new Error(`Switch state mismatch after click: ${sel} got=${after} want=${wantOn}`);
}
async function textOf(sel) {
  return evalJs(`(() => { const el = ${visibleElJs(sel)}; return el ? (el.innerText || el.textContent || '') : ''; })()`);
}
async function isDisabledSelector(sel) {
  return evalJs(`(() => { const el = ${visibleElJs(sel)} || document.querySelector(${JSON.stringify(sel)}); return !el || Boolean(el.disabled); })()`);
}
async function clickNav(label) {
  await clickByText({ selector: '.ant-layout-sider .ant-menu-item', text: label, exact: true });
  await sleep(700);
}
async function apiJson(method, p, body) {
  const res = await fetch(`${BASE}${p}`, { method, headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined });
  const txt = await res.text();
  let json = null;
  try { json = JSON.parse(txt); } catch { json = { raw: txt }; }
  return { status: res.status, body: json };
}
async function apiMultipart(p, filePath, fields = {}, fileName = null, mime = 'application/octet-stream') {
  const fd = new FormData();
  for (const [k, v] of Object.entries(fields)) fd.append(k, String(v));
  fd.append('file', new Blob([fs.readFileSync(filePath)], { type: mime }), fileName || path.basename(filePath));
  const res = await fetch(`${BASE}${p}`, { method: 'POST', body: fd });
  const txt = await res.text();
  let j = null;
  try { j = JSON.parse(txt); } catch { j = { raw: txt }; }
  return { status: res.status, body: j };
}
function makeCmd() { return 'cmd_' + crypto.randomUUID().replace(/-/g, '').slice(0, 24); }
function makeId(prefix) { return prefix + '_' + crypto.randomUUID().replace(/-/g, '').slice(0, 32); }
async function pollApi(fn, predicate, timeoutMs = 30000, intervalMs = 350) {
  const t0 = Date.now();
  let last = null;
  while (Date.now() - t0 < timeoutMs) {
    try { last = await fn(); if (predicate(last)) return last; } catch {}
    await sleep(intervalMs);
  }
  throw new Error('pollApi timeout; last=' + JSON.stringify(last)?.slice(0, 400));
}
function record(stepId, title, status, details = {}) {
  results.push({ stepId, title, status, details, timestamp: new Date().toISOString() });
  fs.writeFileSync(path.join(SHOT_DIR, 'e2e_progress.json'), JSON.stringify({ updatedAt: new Date().toISOString(), results }, null, 2));
}
function markUi(action, detail) {
  interactionAuditCounts.real_ui_mouse_keyboard_input++;
  interactionAudit.push({ type: 'real_ui_mouse_keyboard_input', action, detail });
}
function markFixture(detail) {
  interactionAuditCounts.api_fixture_preset_disclosed++;
  interactionAudit.push({ type: 'api_fixture_preset_disclosed', detail });
}
const frontendProjectOpenJs = `(() => {
  const cards = Array.from(document.querySelectorAll('.ant-card'));
  const st = cards.find((c) => (c.innerText || '').includes('项目会话状态'));
  if (!st || st.innerText.includes('未打开项目')) return false;
  return true;
})()`;
async function openProjectViaUi(dirPath, expectProjectId) {
  await clickByText({ selector: 'button', text: '打开项目', exact: true });
  await waitFor(`Boolean(${visibleElJs('[data-testid="dialog-dir-input"]')})`, 'open dialog dir input', 20000);
  await fillInput('[data-testid="dialog-dir-input"]', dirPath);
  await clickModalFooter(['检查并打开']);
  for (let i = 0; i < 45; i++) {
    if (await evalJs(frontendProjectOpenJs)) break;
    const mt = await visibleModalText();
    if (mt) {
      if (mt.includes('快照') || mt.includes('已打开') || mt.includes('重新加载') || mt.includes('恢复')) {
        await tryClickModalFooter(['确认重新加载', '确认', '知道了', '确定', '继续打开', '仍然打开']) || await closeLastModal();
      } else {
        await closeLastModal();
      }
    }
    await sleep(700);
  }
  await waitFor(`(async () => { const r = await fetch('/api/v1/projects/current'); if (!r.ok) return false; const j = await r.json(); return Boolean(j.project && j.project.id === ${JSON.stringify(expectProjectId)}); })()`, 'backend current project matches opened id', 20000);
  await sleep(1200);
  markUi('project-open', 'UI 打开项目对话框输入路径并点击检查并打开');
}
async function closeProjectCleanly() {
  const before = await apiJson('GET', '/api/v1/projects/current');
  if (before.status === 200 && !before.body.project) return true;
  await clickSelector('[data-testid="close-project-btn"]').catch(() => clickByText({ selector: 'button', text: '关闭项目', exact: true }));
  await sleep(1500);
  for (let i = 0; i < 8; i++) {
    const cur = await apiJson('GET', '/api/v1/projects/current');
    if (cur.status !== 200 || !cur.body.project) { markUi('project-close', 'UI 点击关闭项目并正常关闭会话'); return true; }
    const mtext = await visibleModalText();
    if (mtext) {
      await tryClickModalFooter(['确认关闭', '确认放弃并关闭', '放弃本地并关闭', '直接关闭', '确定', '知道了', '仍然关闭']) || await closeLastModal();
    }
    await sleep(1000);
  }
  const cur = await apiJson('GET', '/api/v1/projects/current');
  return cur.status !== 200 || !cur.body.project;
}
async function clickSubTab(testIdSuffix) {
  await clickSelector(`[data-testid="video-sub-tab-${testIdSuffix}"]`);
  await sleep(400);
}
async function storyboardRowIds() {
  return await evalJs(`(() => {
    const tb = document.querySelector('[data-testid="storyboard-shots-table"]');
    if (!tb) return [];
    return [...tb.querySelectorAll('tbody tr')].map(tr => {
      const btn = tr.querySelector('button[data-testid^="storyboard-move-up-"]');
      return btn ? btn.getAttribute('data-testid').replace('storyboard-move-up-', '') : null;
    }).filter(Boolean);
  })()`);
}
function runPythonJson(code) {
  const r = spawnSync(PYTHON, ['-X', 'utf8', '-c', code], { encoding: 'utf-8', maxBuffer: 16 * 1024 * 1024, timeout: 60000 });
  if (r.status !== 0) throw new Error('Python check failed: ' + (r.stderr || r.stdout));
  return JSON.parse(r.stdout.trim().split(/\r?\n/).pop());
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
    } catch {}
    await sleep(300);
  }
  throw new Error('Cannot connect to Chrome CDP');
}

async function main() {
  await connectCdp();
  await send('Page.enable');
  await send('Runtime.enable');
  await send('DOM.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1680, height: 1000, deviceScaleFactor: 1, mobile: false });
  await send('Emulation.setFocusEmulationEnabled', { enabled: true }).catch(() => {});
  await send('Page.navigate', { url: `${BASE}/#home` });
  await send('Page.bringToFront').catch(() => {});
  await sleep(2500);
  await waitFor(`document.body.innerText.includes('后端正常') || document.body.innerText.includes('项目主页')`, 'backend healthy / app shell', 45000);

  // ==================== I0 ====================
  const navLabelsList = await evalJs(`(() => [...document.querySelectorAll('.ant-layout-sider .ant-menu-item')].filter(e => e.getBoundingClientRect().width > 0).map(e => (e.innerText || '').trim()).filter(Boolean))()`);
  navLabels.push(...navLabelsList);
  const videoNavIdx = navLabels.findIndex((x) => x.replace(/\s+/g, '') === '视频制作');
  if (navLabels.length !== 6 || videoNavIdx !== 4) throw new Error(`Expected 6 left nav items with 视频制作 5th, got: ${JSON.stringify(navLabels)}`);
  await clickNav('视频制作');
  await waitFor(`!!(${visibleElJs('[data-testid="storyboard-panel"]')})`, 'storyboard panel visible in I0', 20000);
  await clickSubTab('ffmpeg');
  await waitFor(`!!(${visibleElJs('[data-testid="ffmpeg-config-panel"]')})`, 'FFmpeg panel visible without project', 15000);
  const ffEmptyBodyText = await evalJs('document.body.innerText');
  if (ffEmptyBodyText.includes('未实现 · 计划阶段')) throw new Error('Video page still shows placeholder banner');
  await screenshot('01_I0_video_real_workbench_no_project_ffmpeg_panel.png');
  record('I0', '左导航精确6项且视频制作为第5项；无项目可进真实工作台并打开 FFmpeg 自检子面板', 'PASS', { navLabels, videoNavIndex1Based: videoNavIdx + 1 });

  // ==================== I.1 ====================
  await fillInput('[data-testid="ffmpeg-path-input"]', FFMPEG_PATH);
  await clickSelector('[data-testid="ffmpeg-save-config-btn"]');
  await pollApi(() => apiJson('GET', '/api/v1/system/ffmpeg-config'), (r) => r.status === 200 && r.body?.ffmpeg_path === FFMPEG_PATH, 15000);
  await clickSelector('[data-testid="ffmpeg-probe-btn"]');
  await waitFor(`(() => { const el = ${visibleElJs('[data-testid="ffmpeg-probe-report"]')}; return el && el.innerText.includes('FFmpeg 版本') && el.querySelectorAll('tbody tr[data-testid^="encoder-probe-row-"]').length === 4; })()`, 'FFmpeg 4 encoder probe rows rendered', 120000);
  await sleep(600);

  const uiEncoderRows = await evalJs(`(() => {
    const out = {};
    for (const enc of ['h264_nvenc', 'h264_qsv', 'h264_amf', 'libx264']) {
      const tr = document.querySelector('[data-testid="encoder-probe-row-' + enc + '"]');
      if (tr) { const td = tr.querySelectorAll('td'); out[enc] = { listed: td[1]?.innerText.trim(), selfCheck: td[2]?.innerText.trim(), note: td[3]?.innerText.trim() }; }
    }
    return out;
  })()`);
  const autoProbeApi = await apiJson('POST', '/api/v1/system/ffmpeg-probe', { ffmpeg_path: FFMPEG_PATH, video_encoder_mode: 'auto' });
  if (autoProbeApi.status !== 200) throw new Error('Auto probe API failed: ' + JSON.stringify(autoProbeApi));
  const probeTruth = {};
  for (const p of autoProbeApi.body.probes) probeTruth[p.encoder] = { listed: String(p.listed_in_ffmpeg), selfCheck: String(p.one_frame_self_check_passed) };
  for (const enc of ['h264_nvenc', 'h264_qsv', 'h264_amf', 'libx264']) {
    if (!uiEncoderRows[enc]) throw new Error(`UI encoder row missing: ${enc}`);
    if (uiEncoderRows[enc].listed !== probeTruth[enc]?.listed || uiEncoderRows[enc].selfCheck !== probeTruth[enc]?.selfCheck) {
      throw new Error(`Encoder probe UI mismatch for ${enc}: UI=${JSON.stringify(uiEncoderRows[enc])} API=${JSON.stringify(probeTruth[enc])}`);
    }
  }
  if (uiEncoderRows.libx264.selfCheck !== 'true') throw new Error('libx264 one_frame_self_check must be true');
  const autoDecisionText = await textOf('[data-testid="encoder-selection-decision"]');
  if (!autoDecisionText || !autoDecisionText.includes('pixel_format=yuv420p') || !autoDecisionText.includes(`selected_encoder=${autoProbeApi.body.selection.selected_encoder}`)) {
    throw new Error('Auto decision text mismatch: ' + autoDecisionText);
  }
  boundaryFacts.encoderProbesUi = uiEncoderRows;
  boundaryFacts.autoModeSelection = autoProbeApi.body.selection;
  await screenshot('02_I1_ffmpeg_four_encoders_selfcheck_table_auto.png');

  await selectRetry(selectAntOption, '[data-testid="video-encoder-mode-select"]', 'cpu');
  await pollApi(() => apiJson('GET', '/api/v1/system/hardware-settings'), (r) => r.status === 200 && r.body?.video_encoder_mode === 'cpu', 10000);
  await clickSelector('[data-testid="ffmpeg-probe-btn"]');
  await waitFor(`(() => { const el = ${visibleElJs('[data-testid="encoder-selection-decision"]')}; return el && el.innerText.includes('selected_encoder=libx264') && el.innerText.includes('used_fallback=false'); })()`, 'CPU mode decision libx264 used_fallback=false', 120000);
  const cpuDecisionText = await textOf('[data-testid="encoder-selection-decision"]');
  boundaryFacts.cpuModeDecisionText = cpuDecisionText;
  await screenshot('03_I1_ffmpeg_cpu_mode_libx264_decision.png');
  record('I.1', 'FFmpeg 路径保存、自检、4 编码器布尔值与 CPU 模式决策真实可查看且与 API 一致', 'PASS', { uiEncoderRows, autoSelected: autoProbeApi.body.selection.selected_encoder, cpuDecisionText });

  // ==================== I.2 ====================
  await clickByText({ selector: 'button', text: '新建项目', exact: true });
  await waitFor(`!!(${visibleElJs('[data-testid="dialog-dir-input"]')})`, 'create dialog input', 15000);
  await fillInput('[data-testid="dialog-dir-input"]', PROJ);
  await fillInput('[data-testid="dialog-create-name"]', PROJECT_NAME);
  await clickModalFooter(['创建并打开']);
  const curProj = await pollApi(() => apiJson('GET', '/api/v1/projects/current'), (r) => r.status === 200 && Boolean(r.body?.project?.id), 30000);
  const pid = curProj.body.project.id;
  const dbSchemaVer = curProj.body.db_schema_version ?? curProj.body.project.db_schema_version;
  if (dbSchemaVer !== 7) throw new Error(`Expected db_schema_version 7 on created project, got ${dbSchemaVer} keys=${Object.keys(curProj.body)}`);
  boundaryFacts.project_db_schema_version = dbSchemaVer;
  await sleep(800);
  await screenshot('04_I2_ui_created_project_db_v7.png');

  markFixture('Import synth TTF, 3 PNGs, 2 WAVs; create scene A (bg+red prop+subtitle cue+motion 2s+WAV 2s) and scene B (bg+blue prop+text+motion 1.5s+WAV 1.5s)');
  const fontImp = await apiMultipart(`/api/v1/projects/${pid}/fonts/import`, FIXTURE_SPEC.ttf_path, { user_license_note: 'E2E合成字体授权已审阅', confirm_license_reviewed: 'true' }, 's7_synth.ttf', 'font/ttf');
  if (fontImp.status !== 200) throw new Error('Font import failed: ' + JSON.stringify(fontImp));
  const fid = fontImp.body.font?.font_id || fontImp.body.font_id;
  if (!fid) throw new Error('font_id missing in font import response: ' + JSON.stringify(fontImp.body).slice(0, 400));

  const uploadImg = async (p, name) => {
    const r = await apiMultipart(`/api/v1/projects/${pid}/assets/import`, p, {}, name, 'image/png');
    if (r.status !== 200) throw new Error('Image import failed: ' + r.status + ' ' + JSON.stringify(r.body).slice(0, 300));
    return r.body.asset || r.body;
  };
  const assetDir = path.dirname(FIXTURE_SPEC.ttf_path);
  const assetBg = await uploadImg(path.join(assetDir, 'bg_navy.png'), 'bg_navy.png');
  const assetRed = await uploadImg(path.join(assetDir, 'prop_red.png'), 'prop_red.png');
  const assetBlue = await uploadImg(path.join(assetDir, 'prop_blue.png'), 'prop_blue.png');

  const uploadWav = async (p, name) => {
    const r = await apiMultipart(`/api/v1/projects/${pid}/assets/import-audio`, p, {}, name, 'audio/wav');
    if (r.status !== 200) throw new Error('WAV import failed: ' + r.status + ' ' + JSON.stringify(r.body).slice(0, 300));
    return r.body.asset || r.body;
  };
  const wav1 = await uploadWav(FIXTURE_SPEC.wav_paths[0], 'tone440.wav');
  const wav2 = await uploadWav(FIXTURE_SPEC.wav_paths[1], 'tone660.wav');

  const fillTokens = (obj, replacements) => {
    let s = JSON.stringify(obj);
    for (const [from, to] of replacements) s = s.split(from).join(to);
    return JSON.parse(s);
  };
  const replacementsCommon = [
    [FIXTURE_SPEC.aid_tokens.bg, assetBg.asset_id],
    [FIXTURE_SPEC.aid_tokens.red, assetRed.asset_id],
    [FIXTURE_SPEC.aid_tokens.blue, assetBlue.asset_id],
    [FIXTURE_SPEC.font_placeholder, fid],
  ];
  const nodesA = fillTokens(FIXTURE_SPEC.nodes_a, replacementsCommon);
  const nodesB = fillTokens(FIXTURE_SPEC.nodes_b, replacementsCommon);

  const rSa = await apiJson('POST', `/api/v1/projects/${pid}/scenes`, { name: '镜头场景A', nodes: nodesA, command_id: makeCmd() });
  if (rSa.status !== 200) throw new Error('Create scene A failed: ' + rSa.status + ' ' + JSON.stringify(rSa.body).slice(0, 600));
  const sidA = rSa.body.scene.id;
  const rSb = await apiJson('POST', `/api/v1/projects/${pid}/scenes`, { name: '镜头场景B', nodes: nodesB, command_id: makeCmd() });
  if (rSb.status !== 200) throw new Error('Create scene B failed: ' + rSb.status + ' ' + JSON.stringify(rSb.body).slice(0, 600));
  const sidB = rSb.body.scene.id;

  const cueA = fillTokens(FIXTURE_SPEC.cue_a, [['__SID_A__', sidA]]);
  const subPutA = await apiJson('PUT', `/api/v1/projects/${pid}/scenes/${sidA}/subtitles`, { base_revision: 0, command_id: makeCmd(), cues: [cueA] });
  if (subPutA.status !== 200) throw new Error('Subtitle PUT A failed: ' + JSON.stringify(subPutA.body).slice(0, 500));

  const tlPutA = await apiJson('PUT', `/api/v1/projects/${pid}/scenes/${sidA}/timeline`, {
    base_revision: 0, command_id: makeCmd(), duration_us: 2_000_000,
    events: fillTokens(FIXTURE_SPEC.events_a, replacementsCommon),
  });
  if (tlPutA.status !== 200) throw new Error('Timeline PUT A failed: ' + JSON.stringify(tlPutA.body).slice(0, 600));
  const clipA = {
    clip_instance_id: makeId('acl'), asset_id: wav1.asset_id, asset_revision: Number(wav1.current_revision),
    track_lane: 0, start_us: 0, duration_us: 2_000_000, source_offset_sample: 0,
    sample_rate: 48000, sample_count: 96000, volume: 0.8, muted: false, label: 'WAV 440Hz',
  };
  const atPutA = await apiJson('PUT', `/api/v1/projects/${pid}/scenes/${sidA}/audio-track`, { base_revision: 0, command_id: makeCmd(), clips: [clipA] });
  if (atPutA.status !== 200) throw new Error('Audio track PUT A failed: ' + JSON.stringify(atPutA.body).slice(0, 600));

  const tlPutB = await apiJson('PUT', `/api/v1/projects/${pid}/scenes/${sidB}/timeline`, {
    base_revision: 0, command_id: makeCmd(), duration_us: 1_500_000,
    events: fillTokens(FIXTURE_SPEC.events_b, replacementsCommon),
  });
  if (tlPutB.status !== 200) throw new Error('Timeline PUT B failed: ' + JSON.stringify(tlPutB.body).slice(0, 600));
  const clipB = {
    clip_instance_id: makeId('acl'), asset_id: wav2.asset_id, asset_revision: Number(wav2.current_revision),
    track_lane: 0, start_us: 0, duration_us: 1_500_000, source_offset_sample: 0,
    sample_rate: 48000, sample_count: 72000, volume: 0.7, muted: false, label: 'WAV 660Hz',
  };
  const atPutB = await apiJson('PUT', `/api/v1/projects/${pid}/scenes/${sidB}/audio-track`, { base_revision: 0, command_id: makeCmd(), clips: [clipB] });
  if (atPutB.status !== 200) throw new Error('Audio track PUT B failed: ' + JSON.stringify(atPutB.body).slice(0, 600));

  const tlGetA = await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sidA}/timeline`);
  const tlGetB = await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sidB}/timeline`);
  const tlRevA = Number(tlGetA.body.timeline?.revision ?? tlGetA.body.revision);
  const tlRevB = Number(tlGetB.body.timeline?.revision ?? tlGetB.body.revision);
  boundaryFacts.sceneIds = { sceneA: sidA, sceneB: sidB };
  boundaryFacts.timelinePinnedRevisions = { sceneA: tlRevA, sceneB: tlRevB };
  boundaryFacts.fontId = fid;

  if (!(await closeProjectCleanly())) throw new Error('Project did not close after fixture preset');
  await openProjectViaUi(PROJ, pid);
  await clickNav('视频制作');
  await clickSubTab('shots');
  await waitFor(`!!(${visibleElJs('[data-testid="storyboard-scene-select"]')})`, 'storyboard scene select visible after reopen', 20000);
  await sleep(1500);
  await screenshot('05_I2_reopened_project_scene_fixture_ready.png');
  record('I.2', 'UI 新建项目 db_schema_version=7；API 预置字体/素材/两场景/字幕/时间轴/音频后 UI 关闭重开加载成功', 'PASS', { pid, dbSchemaVer, sidA, sidB, tlRevA, tlRevB, fixtureDisclosed: true });

  // ==================== I.3 ====================
  await clickSubTab('shots');
  await waitFor(`!!(${visibleElJs('[data-testid="storyboard-scene-select"]')})`, 'storyboard panel ready', 15000);
  await selectRetry(selectAntOption, '[data-testid="storyboard-scene-select"]', '镜头场景A');
  await clickSelector('[data-testid="storyboard-add-shot-btn"]');
  await sleep(400);
  await selectRetry(selectAntOption, '[data-testid="storyboard-scene-select"]', '镜头场景B');
  await clickSelector('[data-testid="storyboard-add-shot-btn"]');
  await sleep(500);
  let rowIds = await storyboardRowIds();
  if (rowIds.length !== 2) throw new Error('Expected 2 draft shot rows after adding A and B, got ' + JSON.stringify(rowIds));
  const shot1Id = rowIds[0];
  const shot2Id = rowIds[1];
  await waitFor(`!!(${visibleElJs('[data-testid="storyboard-dirty-tag"]')})`, 'storyboard dirty tag after adding shots', 10000);
  await screenshot('06_I3_storyboard_two_shots_added_dirty.png');

  await fillInput(`[data-testid="shot-trim-input-${shot1Id}"]`, '0');
  await fillInput(`[data-testid="shot-duration-input-${shot1Id}"]`, '2.0');
  await fillInput(`[data-testid="shot-trim-input-${shot2Id}"]`, '0');
  await fillInput(`[data-testid="shot-duration-input-${shot2Id}"]`, '1.5');

  await clickSelector(`[data-testid="storyboard-move-down-${shot1Id}"]`);
  await sleep(300);
  const afterDown = await storyboardRowIds();
  if (afterDown[0] !== shot2Id || afterDown[1] !== shot1Id) throw new Error('move-down did not swap rows: ' + JSON.stringify(afterDown));
  await clickSelector(`[data-testid="storyboard-move-up-${shot1Id}"]`);
  await sleep(300);
  rowIds = await storyboardRowIds();
  if (rowIds[0] !== shot1Id || rowIds[1] !== shot2Id) throw new Error('move-up did not restore A,B order: ' + JSON.stringify(rowIds));

  const summaryDraft = await textOf('[data-testid="storyboard-draft-summary"]');
  if (!summaryDraft || !summaryDraft.includes('3.5') || !summaryDraft.includes('草稿镜头数 2')) throw new Error('Draft summary unexpected: ' + summaryDraft);
  await screenshot('07_I3_storyboard_2shots_3_5s_reorder_restored.png');

  await clickSelector('[data-testid="save-storyboard-btn"]');
  await waitFor(`!!(${visibleElJs('[data-testid="storyboard-clean-tag"]')})`, 'storyboard clean tag after save', 20000);
  const sbSaved = await apiJson('GET', `/api/v1/projects/${pid}/storyboard`);
  const sbData = sbSaved.body?.storyboard || sbSaved.body;
  if (Number(sbData.revision) !== 1 || sbData.shots.length !== 2 || Number(sbData.shots[0].duration_us) !== 2_000_000 || Number(sbData.shots[1].duration_us) !== 1_500_000) {
    throw new Error('Saved storyboard mismatch: ' + JSON.stringify(sbData));
  }
  if (Number(sbData.shots[0].scene_timeline_revision) !== tlRevA || Number(sbData.shots[1].scene_timeline_revision) !== tlRevB) {
    throw new Error('Pinned scene_timeline_revision mismatch in saved storyboard');
  }
  await screenshot('08_I3_storyboard_saved_clean_revision1.png');

  await clickSubTab('timeline');
  await waitFor(`!!(${visibleElJs(`[data-testid="timeline-shot-segment-${shot2Id}"]`)})`, 'master timeline shot2 segment visible', 15000);
  await clickSelector(`[data-testid="timeline-shot-segment-${shot2Id}"]`);
  await waitFor(`(() => { const t = document.querySelector('[data-testid="master-cursor-text"]')?.innerText || ''; return t.includes('2000000'); })()`, 'master cursor jumped to 2000000 us on shot2 click', 10000);
  await waitFor(`(() => { const t = document.querySelector('[data-testid="local_time_text"]')?.innerText || ''; return t.includes('镜头场景B') && t.includes('局部 local_time_us = 0'); })()`, 'local_time_text shows scene B local_time_us=0', 10000);
  await waitFor(`(() => { const w = document.querySelector('[data-testid="master-frame-preview-canvas"]'); if (!w) return false; const t = w.innerText || ''; return w.querySelectorAll('canvas').length > 0 && !t.includes('加载当前镜头预览'); })()`, 'master frame preview canvas rendered', 45000);
  await sleep(1500);
  await screenshot('09_I3_master_timeline_shot2_cursor_2s_preview_canvas.png');
  record('I.3', 'UI 添加两镜头、脏标记、时长/入点修改、上下移排序、保存 revision=1 钉住场景 revision、整片时间轴点击游标定位与局部预览', 'PASS', { shot1Id, shot2Id, totalDurationUs: 3500000, masterCursorText: await textOf('[data-testid="master-cursor-text"]'), localTimeText: await textOf('[data-testid="local_time_text"]') });

  // ==================== I.4 ====================
  await clickSubTab('export');
  await waitFor(`!!(${visibleElJs('[data-testid="export-output-dir-input"]')})`, 'export panel inputs', 15000);
  fs.mkdirSync(EXPORT_DIR, { recursive: true });
  await fillInput('[data-testid="export-output-dir-input"]', EXPORT_DIR);
  await fillInput('[data-testid="export-filename-input"]', 'e2e_stage7_main');
  await fillInput('[data-testid="export-width-input"]', '640');
  await fillInput('[data-testid="export-height-input"]', '360');
  await fillInput('[data-testid="export-crf-input"]', '23');
  await setSwitch('[data-testid="export-include-audio-switch"]', true);
  await setSwitch('[data-testid="export-burn-subtitles-switch"]', true);
  await setSwitch('[data-testid="export-overwrite-switch"]', false);
  await selectRetry(selectAntOption, '[data-testid="export-encoder-mode-select"]', 'cpu');
  await clickSelector('[data-testid="export-preflight-btn"]');
  await waitFor(`(() => { const el = document.querySelector('[data-testid="export-preflight-status"]'); return el && el.innerText.includes('can_export=true'); })()`, 'export preflight can_export=true', 90000);
  const pfReportText = await textOf('[data-testid="export-preflight-report"]');
  if (!pfReportText || !pfReportText.includes('640×360') || !pfReportText.includes('总帧数 105')) {
    throw new Error('Preflight report unexpected totals (expected 3.5s * 30fps = 105 frames, 640x360): ' + pfReportText);
  }
  await screenshot('10_I4_export_preflight_pass_640x360_105frames.png');

  await clickSelector('[data-testid="export-start-btn"]');
  await sleep(900);
  await screenshot('11_I4_export_progress_running_panel.png');
  const succeededJob = await pollApi(async () => {
    const r = await apiJson('GET', `/api/v1/projects/${pid}/exports?limit=20&offset=0`);
    if (r.status !== 200) return null;
    return r.body.items.find((j) => (j.filename || j.output_path || '').includes('e2e_stage7_main') && j.status === 'succeeded');
  }, Boolean, 180000, 1000);
  const mainExportId = succeededJob.export_id;
  await waitFor(`(() => { const el = document.querySelector('[data-testid="export-last-result"]'); return el && el.innerText.includes('selected_encoder=libx264') && el.innerText.includes('used_fallback=false'); })()`, 'export last result libx264 no fallback', 30000);
  await clickSelector(`[data-testid="export-verify-${mainExportId}"]`);
  await waitFor(`(() => { const el = document.querySelector('[data-testid="export-verify-result"]'); return el && el.innerText.includes('sha256_matches=true') && el.innerText.includes('decode_ok=true') && el.innerText.includes(${JSON.stringify(mainExportId)}); })()`, 'export verify sha256 and full decode ok for main job', 120000);
  const verifyResultText = await textOf('[data-testid="export-verify-result"]');
  await screenshot('12_I4_mp4_export_succeeded_libx264_verify_ok.png');

  const mainOutPath = succeededJob.output_path;
  const mp4ExternalCheck = runPythonJson(`
import json, sys, hashlib, subprocess
from pathlib import Path
sys.path.insert(0, r'${REPO_ROOT.replace(/\\/g, '/')}\\\\backend')
from app.services.mp4_inspect import parse_mp4
p = Path(r'${mainOutPath.replace(/\\/g, '\\\\')}')
info = parse_mp4(p)
raw = hashlib.sha256(p.read_bytes()).hexdigest()
si = subprocess.run([r'${FFMPEG_PATH.replace(/\\/g, '\\\\')}', '-hide_banner', '-i', str(p)], capture_output=True, text=True).stderr
has_h264_yuv420p_aac = ('h264' in si and 'yuv420p' in si and 'aac' in si)
print(json.dumps({'video_codec': info.video_codec, 'audio_codec': info.audio_codec, 'major_brand': info.major_brand, 'track_count': info.track_count, 'width': info.video_width, 'height': info.video_height, 'container_duration_us': info.container_duration_us, 'ffmpeg_stream_info_h264_yuv420p_aac': has_h264_yuv420p_aac, 'ffmpeg_stream_info_excerpt': [l.strip() for l in si.splitlines() if 'Stream #' in l][:4], 'sha256': raw, 'size_bytes': p.stat().st_size, 'exists': p.exists()}))
`);
  const decRun = spawnSync(FFMPEG_PATH, ['-v', 'error', '-xerror', '-i', mainOutPath, '-f', 'null', '-'], { encoding: 'utf-8', timeout: 120000 });
  if (mp4ExternalCheck.video_codec !== 'avc1' || mp4ExternalCheck.audio_codec !== 'mp4a' || mp4ExternalCheck.width !== 640 || mp4ExternalCheck.height !== 360 || !mp4ExternalCheck.ffmpeg_stream_info_h264_yuv420p_aac) {
    throw new Error('External MP4 box/stream check failed: ' + JSON.stringify(mp4ExternalCheck));
  }
  if (mp4ExternalCheck.sha256 !== succeededJob.file_sha256 || decRun.status !== 0) {
    throw new Error(`External sha256/ffmpeg decode mismatch: shaEq=${mp4ExternalCheck.sha256 === succeededJob.file_sha256} decExit=${decRun.status} err=${decRun.stderr}`);
  }
  const mainVidDur = Number(succeededJob.video_duration_us);
  const mainContDur = Number(succeededJob.container_duration_us);
  if (Math.abs(mainVidDur - 3500000) > 150000 || Math.abs(mainContDur - 3500000) > 150000) {
    throw new Error(`Main export durations out of tolerance: video=${mainVidDur} container=${mainContDur} expected=3500000`);
  }
  boundaryFacts.exportedFile = { ...mp4ExternalCheck, video_duration_us: mainVidDur, audio_duration_us: Number(succeededJob.audio_duration_us), container_duration_us: mp4ExternalCheck.container_duration_us, expected_duration_us: 3500000, path: mainOutPath, external_ffmpeg_full_decode_exit: decRun.status, note: 'Verified on disk before temporary root cleanup in runner finally; video_duration_us/audio_duration_us from succeeded job ledger, container_duration_us from MP4 mvhd box.' };
  record('I.4', 'UI 导出设置、预检 can_export=true（105帧 640×360）、真实导出成功（libx264 used_fallback=false）、UI 核验与外部 MP4 解析+FFmpeg 全片解码复核', 'PASS', { mainExportId, sizeBytes: mp4ExternalCheck.size_bytes, sha256: mp4ExternalCheck.sha256, videoDurationUs: mainVidDur, containerDurationUs: mp4ExternalCheck.container_duration_us, verifyResultText });

  // ==================== I.5 ====================
  const jobsAfterMain = await apiJson('GET', `/api/v1/projects/${pid}/exports?limit=10&offset=0`);
  const jobsCountAfterMain = Number(jobsAfterMain.body.total);

  await fillInput('[data-testid="export-output-dir-input"]', PROJ);
  await clickSelector('[data-testid="export-preflight-btn"]');
  await waitFor(`(() => { const s = document.querySelector('[data-testid="export-preflight-status"]'); const i = document.querySelector('[data-testid="export-preflight-issues"]'); return s && s.innerText.includes('can_export=false') && i && i.innerText.includes('EXPORT_DIR_FORBIDDEN'); })()`, 'forbidden dir preflight blocked with EXPORT_DIR_FORBIDDEN', 60000);
  if ((await isDisabledSelector('[data-testid="export-start-btn"]')) !== true) throw new Error('Start button not disabled after forbidden dir preflight');
  await screenshot('13_I5_preflight_forbidden_dir_blocked.png');

  await fillInput('[data-testid="export-output-dir-input"]', EXPORT_DIR);
  await setSwitch('[data-testid="export-overwrite-switch"]', false);
  await clickSelector('[data-testid="export-preflight-btn"]');
  await waitFor(`(() => { const s = document.querySelector('[data-testid="export-preflight-status"]'); const i = document.querySelector('[data-testid="export-preflight-issues"]'); return s && s.innerText.includes('can_export=false') && i && i.innerText.includes('EXPORT_OUTPUT_EXISTS'); })()`, 'overwrite=false existing file blocked with EXPORT_OUTPUT_EXISTS', 60000);
  if ((await isDisabledSelector('[data-testid="export-start-btn"]')) !== true) throw new Error('Start button not disabled for EXPORT_OUTPUT_EXISTS');
  await screenshot('14_I5_preflight_output_exists_overwrite_off_blocked.png');
  const jobsAfterNeg = await apiJson('GET', `/api/v1/projects/${pid}/exports?limit=10&offset=0`);
  if (Number(jobsAfterNeg.body.total) !== jobsCountAfterMain) throw new Error('Negative preflight must not write export_jobs rows');
  record('I.5', '负向预检：项目源目录内输出 EXPORT_DIR_FORBIDDEN 与同名覆盖关闭 EXPORT_OUTPUT_EXISTS 均阻断且开始按钮禁用、零新增账本', 'PASS', { jobsCountUnchanged: jobsCountAfterMain });

  // ==================== I.6 ====================
  await fillInput('[data-testid="export-filename-input"]', 'e2e_stage7_cancel');
  await fillInput('[data-testid="export-width-input"]', '1920');
  await fillInput('[data-testid="export-height-input"]', '1080');
  await clickSelector('[data-testid="export-preflight-btn"]');
  await waitFor(`(() => { const el = document.querySelector('[data-testid="export-preflight-status"]'); return el && el.innerText.includes('can_export=true'); })()`, '1080p preflight can_export=true', 90000);

  await clickSelector('[data-testid="export-start-btn"]');
  const runningJob = await pollApi(async () => {
    const r = await apiJson('GET', `/api/v1/projects/${pid}/exports?limit=10&offset=0`);
    if (r.status !== 200) return null;
    return r.body.items.find((j) => (j.filename || j.output_path || '').includes('e2e_stage7_cancel') && (j.status === 'running' || j.status === 'pending'));
  }, Boolean, 30000, 200);
  const cancelEid = runningJob.export_id;

  await clickSelector('[data-testid="close-project-btn"]');
  await waitFor(`(() => { return [...document.querySelectorAll('.ant-modal-content')].some(e => e.getBoundingClientRect().height > 0 && e.innerText.includes('EXPORT_JOB_RUNNING')); })()`, 'close project rejected modal with EXPORT_JOB_RUNNING', 20000);
  const stillOpenDuringJob = await apiJson('GET', '/api/v1/projects/current');
  if (stillOpenDuringJob.body?.project?.id !== pid) throw new Error('Project was closed while export job running (must be blocked 409)');
  await screenshot('15_I6_close_project_blocked_export_job_running_modal.png');

  for (let i = 0; i < 5 && (await visibleModalText()); i++) {
    await tryClickModalFooter(['知道了']);
    if (await visibleModalText()) await closeLastModal();
    await sleep(300);
  }
  if (await visibleModalText()) throw new Error('EXPORT_JOB_RUNNING modal did not dismiss');
  await clickSubTab('export').catch(() => {});
  await waitFor(`!!(${visibleElJs('[data-testid="export-cancel-btn"]')})`, 'export cancel button visible', 15000);
  await sleep(500);
  if ((await isDisabledSelector('[data-testid="export-cancel-btn"]')) !== true) {
    await clickSelector('[data-testid="export-cancel-btn"]');
  } else {
    await clickSelector(`[data-testid="export-cancel-${cancelEid}"]`);
  }
  const cancelledJob = await pollApi(() => apiJson('GET', `/api/v1/projects/${pid}/exports/${cancelEid}`), (r) => r.status === 200 && r.body?.status === 'cancelled', 60000, 400);
  await sleep(1500);
  await clickSubTab('export').catch(() => {});
  await sleep(600);
  const dirFilesAfterCancel = fs.existsSync(EXPORT_DIR) ? fs.readdirSync(EXPORT_DIR) : [];
  const leftoverParts = dirFilesAfterCancel.filter((n) => n.includes('.part.mp4') || n.includes('.partial.mp4') || n.includes(cancelEid));
  if (leftoverParts.length > 0) throw new Error('Cancelled export left partial files on disk: ' + JSON.stringify(leftoverParts));
  boundaryFacts.cancelJobCheck = { exportId: cancelEid, status: cancelledJob.status, outputDirEntriesAfterCancel: dirFilesAfterCancel, leftoverPartialFiles: leftoverParts, mainMp4StillIntact: fs.existsSync(mainOutPath) };
  await screenshot('16_I6_export_cancelled_no_partial_files_disk_clean.png');

  if (!(await closeProjectCleanly())) throw new Error('Project did not close after cancelling export');
  await screenshot('17_I6_after_cancel_project_closed_cleanly.png');
  record('I.6', '导出运行中关闭项目返回 409 EXPORT_JOB_RUNNING 保护弹窗且项目保持打开；取消后任务 cancelled、无 .part.mp4 残留、可正常关闭项目', 'PASS', { cancelEid, status: cancelledJob.status, leftoverPartCount: leftoverParts.length });

  // ==================== I.7 ====================
  await openProjectViaUi(PROJ, pid);
  await clickNav('视频制作');
  await clickSubTab('export');
  await sleep(1800);
  const sbReopen = await apiJson('GET', `/api/v1/projects/${pid}/storyboard`);
  const sbReopenData = sbReopen.body?.storyboard || sbReopen.body;
  const jobsReopen = await apiJson('GET', `/api/v1/projects/${pid}/exports?limit=50&offset=0`);
  if (Number(sbReopenData.revision) !== 1 || sbReopenData.shots.length !== 2 || !jobsReopen.body.items.some((j) => j.export_id === mainExportId)) {
    throw new Error('Reopen did not restore storyboard revision 1 / 2 shots and main export record');
  }
  await screenshot('18_I7_reopen_storyboard_and_export_history_restored.png');

  await clickNav('项目主页');
  await clickByText({ selector: '.ant-tabs-tab-btn', text: '备份、恢复与自动保存', exact: true });
  await waitFor(`!!(${visibleElJs('[data-testid="backup-tab"]')})`, 'backup tab visible', 15000);
  const backupsBefore = await apiJson('GET', '/api/v1/projects/backups');
  const beforeBackupIds = new Set((backupsBefore.body.items || backupsBefore.body.backups || []).map((b) => b.backup_id));
  const jobsAtBackupResp = await apiJson('GET', `/api/v1/projects/${pid}/exports?limit=50&offset=0`);
  const jobsTotalAtBackup = Number(jobsAtBackupResp.body.total);

  await clickByText({ selector: 'button', text: '立即创建手动备份', exact: true });
  const backupObj = await pollApi(async () => {
    const r = await apiJson('GET', '/api/v1/projects/backups');
    const list = r.body?.items || r.body?.backups || [];
    return list.find((b) => !beforeBackupIds.has(b.backup_id)) || null;
  }, Boolean, 30000, 400);
  const backupId = backupObj.backup_id;
  await sleep(500);
  await screenshot('19_I7_manual_backup_created_via_ui.png');

  await clickNav('视频制作');
  await clickSubTab('shots');
  await waitFor(`!!(${visibleElJs(`[data-testid="storyboard-remove-${shot2Id}"]`)})`, 'shot2 remove button before post-backup edit', 20000);
  await clickSelector(`[data-testid="storyboard-remove-${shot2Id}"]`);
  await clickSelector('[data-testid="save-storyboard-btn"]');
  await waitFor(`!!(${visibleElJs('[data-testid="storyboard-clean-tag"]')})`, 'storyboard clean after removing shot2', 20000);
  const sbModified = await apiJson('GET', `/api/v1/projects/${pid}/storyboard`);
  const sbModData = sbModified.body?.storyboard || sbModified.body;
  if (Number(sbModData.revision) <= 1 || sbModData.shots.length !== 1) throw new Error('Storyboard not modified past backup as expected');
  await screenshot('20_I7_storyboard_modified_after_backup_revision_bumped.png');

  await clickSubTab('export');
  await waitFor(`!!(${visibleElJs('[data-testid="export-filename-input"]')})`, 'export filename input for extra job', 15000);
  await fillInput('[data-testid="export-output-dir-input"]', EXPORT_DIR);
  await selectRetry(selectAntOption, '[data-testid="export-encoder-mode-select"]', 'cpu');
  await fillInput('[data-testid="export-filename-input"]', 'e2e_stage7_extra');
  await fillInput('[data-testid="export-width-input"]', '320');
  await fillInput('[data-testid="export-height-input"]', '180');
  await clickSelector('[data-testid="export-preflight-btn"]');
  await waitFor(`(() => { const el = document.querySelector('[data-testid="export-preflight-status"]'); return el && el.innerText.includes('can_export=true'); })()`, 'extra export preflight can_export=true', 60000);
  await clickSelector('[data-testid="export-start-btn"]');
  const extraJob = await pollApi(async () => {
    const r = await apiJson('GET', `/api/v1/projects/${pid}/exports?limit=20&offset=0`);
    if (r.status !== 200) return null;
    return r.body.items.find((j) => (j.filename || j.output_path || '').includes('e2e_stage7_extra') && j.status === 'succeeded');
  }, Boolean, 120000, 800);
  const extraExportId = extraJob.export_id;
  const jobsBeforeRestoreResp = await apiJson('GET', `/api/v1/projects/${pid}/exports?limit=50&offset=0`);
  const jobsCountBeforeRestore = Number(jobsBeforeRestoreResp.body.total);
  if (jobsCountBeforeRestore <= jobsTotalAtBackup) throw new Error('Extra export did not increase export_jobs count beyond backup moment');
  await screenshot('21_I7_extra_export_added_after_backup_ledger_grew.png');

  await clickNav('项目主页');
  await clickByText({ selector: '.ant-tabs-tab-btn', text: '备份、恢复与自动保存', exact: true });
  await waitFor(`!!(${visibleElJs('[data-testid="backup-tab"]')})`, 'backup tab visible for restore', 15000);
  await pollApi(async () => await evalJs(`(() => {
    const rows = [...document.querySelectorAll('[data-testid="backup-tab"] table tbody tr')];
    return rows.some(tr => (tr.innerText || '').includes(${JSON.stringify(backupObj.created_at)}) || (tr.innerText || '').includes('恢复此备份'));
  })()`), Boolean, 15000, 300);
  const rBtnPos = await evalJs(`(() => {
    const rows = [...document.querySelectorAll('[data-testid="backup-tab"] table tbody tr')];
    const tr = rows.find(r => (r.querySelector('td')?.innerText || '').trim() === ${JSON.stringify(backupObj.created_at)});
    if (!tr) throw new Error('Target backup row not found by created_at; available=' + rows.map(r => (r.querySelector('td')?.innerText || '').trim()).join(','));
    const btn = tr && [...tr.querySelectorAll('button')].find(b => (b.innerText || '').includes('恢复此备份'));
    if (!btn) throw new Error('Restore button missing on matched backup row');
    btn.scrollIntoView({ block: 'center' });
    const r = btn.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  })()`);
  await realMouseDownUpAt(rBtnPos.x, rBtnPos.y);
  await sleep(600);
  const modalTxtRestore = await visibleModalText();
  if (!modalTxtRestore.includes(backupId)) throw new Error('Restore confirmation modal text must include backup_id: ' + modalTxtRestore);
  await screenshot('22_I7_restore_modal_contains_backup_id.png');
  await clickModalFooter(['确认恢复（先生成恢复前保护备份）']);

  await pollApi(async () => {
    const r = await apiJson('GET', `/api/v1/projects/${pid}/storyboard`);
    if (r.status !== 200) return null;
    const sb = r.body?.storyboard || r.body;
    return { rev: Number(sb.revision), count: sb.shots?.length };
  }, (v) => v && v.rev === 1 && v.count === 2, 60000, 500);
  await pollApi(async () => {
    const r = await apiJson('GET', `/api/v1/projects/${pid}/exports?limit=50&offset=0`);
    return r.status === 200 ? { total: Number(r.body.total) } : null;
  }, (v) => v && v.total === jobsTotalAtBackup, 60000, 500);

  const sqliteProof = runPythonJson(`
import sqlite3, json
from pathlib import Path
db = Path(r'${path.join(PROJ, 'project.sqlite3').replace(/\\/g, '\\\\')}')
con = sqlite3.connect('file:' + db.as_posix() + '?mode=ro', uri=True)
try:
    total_jobs = con.execute('SELECT COUNT(*) FROM export_jobs').fetchone()[0]
    extra_rows = con.execute('SELECT COUNT(*) FROM export_jobs WHERE export_id=?', ('${extraExportId}',)).fetchone()[0]
    main_rows = con.execute('SELECT COUNT(*) FROM export_jobs WHERE export_id=?', ('${mainExportId}',)).fetchone()[0]
    sb_row = con.execute('SELECT revision FROM video_storyboards LIMIT 1').fetchone()
finally:
    con.close()
print(json.dumps({'sqlite_export_jobs_total': total_jobs, 'extra_job_rows_after_restore': extra_rows, 'main_job_rows_after_restore': main_rows, 'sqlite_storyboard_revision': sb_row[0] if sb_row else None}))
`);
  boundaryFacts.restoreSqliteProof = { ...sqliteProof, jobsTotalAtBackup, jobsCountBeforeRestore, extraExportId, mainExportId };

  const curAfterRestore = await apiJson('GET', '/api/v1/projects/current');
  if (curAfterRestore.body?.project) await closeProjectCleanly();
  await openProjectViaUi(PROJ, pid);
  await clickNav('视频制作');
  await clickSubTab('shots');
  await waitFor(`(() => { const tb = document.querySelector('[data-testid="storyboard-shots-table"]'); return tb && tb.querySelectorAll('button[data-testid^="storyboard-move-up-"]').length === 2; })()`, 'UI storyboard has 2 shot rows after restore and reopen', 25000);
  await clickSubTab('export');
  await waitFor(`(() => { const t = document.querySelector('[data-testid="export-jobs-table"]')?.innerText || ''; return t.includes('succeeded'); })()`, 'export jobs table shows restored succeeded job after reopen', 20000);
  await sleep(800);
  await screenshot('23_I7_after_backup_restore_storyboard_and_jobs_rolled_back.png');
  record('I.7', '重开项目完整恢复分镜 revision=1 两镜头与 I.4 导出记录；手动备份后改分镜并新增导出，经 UI 备份恢复与再重开后分镜与 export_jobs 均精确回退', 'PASS', { backupId, jobsTotalAtBackup, jobsCountBeforeRestore, afterRestoreJobsTotal: sqliteProof.sqlite_export_jobs_total, extraJobRowsAfterRestore: sqliteProof.extra_job_rows_after_restore, storyboardRevisionAfterRestore: sqliteProof.sqlite_storyboard_revision });

  // ==================== I.8 ====================
  await clickSubTab('shots');
  await sleep(800);
  const shotPngs = fs.readdirSync(SHOT_DIR).filter((f) => f.endsWith('.png') && f !== '99_e2e_failure.png').sort();
  if (uncaughtExceptions.length !== 0 || consoleErrors.length !== 0) {
    throw new Error(`Stability failed: uncaught=${uncaughtExceptions.length} consoleErrors=${consoleErrors.length} ${JSON.stringify(consoleErrors.slice(0, 3))}`);
  }
  if (interactionAuditCounts.real_ui_mouse_keyboard_input < 15 || interactionAuditCounts.api_fixture_preset_disclosed < 1 || shotPngs.length < 16) {
    throw new Error(`Audit counts too low: ${JSON.stringify(interactionAuditCounts)} shots=${shotPngs.length}`);
  }
  const summaryOut = {
    allPassed: true,
    pure_cpu: true,
    gpu_used_for_main_export: false,
    note: 'Main export I.4 and all gate checks ran with video_encoder_mode=cpu (libx264). In I.1 auto mode probe only, encoder self-check ran hardware 1-frame tests; auto selected_encoder on this machine is recorded in boundaryFacts.autoModeSelection.',
    project_db_schema_version: 7,
    project_id: pid,
    scene_ids: boundaryFacts.sceneIds,
    export_id_main: mainExportId,
    backup_id_used: backupId,
    results,
    interactionAudit,
    interactionAuditCounts,
    uncaughtExceptions,
    consoleErrors,
    screenshots: shotPngs,
    navLabels,
    boundaryFacts,
  };
  fs.writeFileSync(path.join(TMP, 'e2e_results.json'), JSON.stringify(summaryOut, null, 2), 'utf-8');
  finished = true;
  const progFile = path.join(SHOT_DIR, 'e2e_progress.json');
  if (fs.existsSync(progFile)) fs.unlinkSync(progFile);
  try { ws.close(); } catch {}
  console.log('E2E ALL PASSED:', JSON.stringify({ steps: results.length, shots: shotPngs.length, audit: interactionAuditCounts }));
  process.exit(0);
}

main().catch(async (err) => {
  try { if (ws && !finished) await screenshot('99_e2e_failure.png'); } catch {}
  const failOut = {
    allPassed: false,
    error: err?.stack || String(err),
    results,
    interactionAudit,
    interactionAuditCounts,
    uncaughtExceptions,
    consoleErrors,
    navLabels,
    boundaryFacts,
  };
  try { fs.writeFileSync(path.join(TMP, 'e2e_results.json'), JSON.stringify(failOut, null, 2), 'utf-8'); } catch {}
  try { fs.writeFileSync(path.join(SHOT_DIR, 'e2e_progress.json'), JSON.stringify({ failed: true, error: String(err) }, null, 2), 'utf-8'); } catch {}
  console.error('E2E FAILED:', err?.stack || err);
  process.exit(1);
});
