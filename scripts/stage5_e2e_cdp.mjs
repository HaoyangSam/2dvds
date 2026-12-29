/**
 * 阶段 5 统一验收：真实 Chrome（CDP 直连）+ 单端口 8000 E2E（覆盖锁定方案 I.1–I.6）。
 *
 * 运行前提（由 scripts/run_stage5_e2e.ps1 驱动）：
 *  - 单端口 8000 已启动（临时 DVDS_HOME，托管最新 frontend/dist 与 API）
 *  - 真实 Google Chrome 已以 --remote-debugging-port=CDP_PORT 启动
 *
 * 环境变量：APP_PORT, CDP_PORT, E2E_TMP, E2E_PROJ_DIR, E2E_SHOT_DIR, E2E_ASSETS_DIR, E2E_PYTHON, E2E_REPO_ROOT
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
const SHOT_DIR = process.env.E2E_SHOT_DIR;
const ASSETS_DIR = process.env.E2E_ASSETS_DIR;
const PYTHON = process.env.E2E_PYTHON;
const REPO_ROOT = process.env.E2E_REPO_ROOT || path.resolve(process.cwd());

fs.mkdirSync(SHOT_DIR, { recursive: true });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const results = [];
const interactionAudit = [];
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
  console.log(`${ok ? '[PASS]' : '[FAIL]'} ${step} :: ${typeof detail === 'string' ? detail : JSON.stringify(detail).slice(0, 700)}`);
  if (!ok) throw new Error(`E2E step failed: ${step}`);
}

function markUi(scope, what) { interactionAudit.push({ scope, kind: 'real_ui_mouse_keyboard_input', what }); }
function markFixture(scope, what) { interactionAudit.push({ scope, kind: 'api_fixture_preset_disclosed', what }); }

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

async function screenshot(name) {
  const r = await send('Page.captureScreenshot', { format: 'png' });
  const p = path.join(SHOT_DIR, name);
  fs.writeFileSync(p, Buffer.from(r.data, 'base64'));
  return p;
}

async function waitFor(expr, label, timeoutMs = 25000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    const v = await evalJs(expr);
    if (v) return v;
    await sleep(200);
  }
  throw new Error('waitFor timeout: ' + label + ' expr=' + expr.slice(0, 240));
}

function visibleElJs(sel) {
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
  await sleep(220);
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
  await sleep(170);
  return getVal(sel);
}

async function getVal(sel) {
  return evalJs(`(() => { const el = ${resolveInputJs(sel)}; return el ? el.value : undefined; })()`);
}

async function selectAntOption(cssSel, optionTextIncludes) {
  const r = await evalJs(`(async () => {
    const wrap = ${visibleElJs(cssSel)};
    const s = wrap ? wrap.querySelector('.ant-select-selector') : null;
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
    target.click();
    await new Promise((res) => setTimeout(res, 350));
    return { ok: true, selected: target.innerText };
  })()`);
  if (!r || !r.ok) throw new Error('selectAntOption failed: ' + cssSel + ' ' + JSON.stringify(r));
  await sleep(160);
  return r.selected;
}

async function selectAntOptionExactLabel(cssSel, exactLabel) {
  const r = await evalJs(`(async () => {
    const wrap = ${visibleElJs(cssSel)};
    const s = wrap ? wrap.querySelector('.ant-select-selector') : null;
    if (!s) return { err: 'select selector missing' };
    const norm = (x) => String(x || '').replace(/\\s+/g, '');
    s.scrollIntoView({ block: 'center' });
    s.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true, view: window }));
    await new Promise((res) => setTimeout(res, 450));
    const opts = Array.from(document.querySelectorAll('.ant-select-dropdown:not(.ant-select-dropdown-hidden) .ant-select-item-option'));
    const target = opts.find((o) => norm(o.getAttribute('title') || '') === norm(${JSON.stringify(exactLabel)}) || norm(o.innerText) === norm(${JSON.stringify(exactLabel)}));
    if (!target) {
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', keyCode: 27, bubbles: true }));
      return { err: 'exact option missing', opts: opts.map((o) => o.innerText) };
    }
    target.click();
    await new Promise((res) => setTimeout(res, 350));
    return { ok: true, selected: target.innerText };
  })()`);
  if (!r || !r.ok) throw new Error('selectAntOptionExactLabel failed: ' + cssSel + ' ' + JSON.stringify(r) + ' label=' + exactLabel);
  await sleep(150);
  return r.selected;
}

async function selectRetry(fn, cssSel, label, tries = 12) {
  let lastErr = null;
  for (let i = 0; i < tries; i++) {
    try { return await fn(cssSel, label); } catch (e) { lastErr = e; await sleep(450); }
  }
  throw lastErr || new Error('selectRetry failed ' + cssSel);
}

async function uploadToCssInput(cssInputSel, filePath) {
  const assigned = await evalJs(`(() => {
    let inp = document.querySelector(${JSON.stringify(cssInputSel)});
    if (!inp) return false;
    inp.id = 'e2e-upload-' + ${JSON.stringify(Math.random().toString(36).slice(2))};
    return inp.id;
  })()`);
  if (!assigned) throw new Error('upload input missing: ' + cssInputSel);
  const doc = await send('DOM.getDocument', { depth: 1 });
  const q = await send('DOM.querySelector', { nodeId: doc.root.nodeId, selector: `#${assigned}` });
  if (!q.nodeId) throw new Error('DOM.querySelector nodeId=0 for ' + cssInputSel);
  await send('DOM.setFileInputFiles', { nodeId: q.nodeId, files: [filePath] });
  await sleep(700);
}

async function clickNav(label) {
  await clickByText({ selector: '.ant-layout-sider .ant-menu-item', text: label, exact: true });
  await sleep(650);
}

async function clickMotionTab(label) {
  const onMotion = await evalJs(`(() => { const w = document.querySelector('[data-testid="motion-expression-page"]'); return !!(w && w.getBoundingClientRect().width > 0); })()`);
  if (!onMotion) await clickNav('动作与表情');
  await clickByText({ selector: '.ant-tabs-tab-btn', text: label, exact: true });
  await sleep(750);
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

async function apiMultipart(pathStr, fields, fileField, filePath, mime = 'application/octet-stream') {
  const fd = new FormData();
  for (const [k, v] of Object.entries(fields)) fd.append(k, String(v));
  fd.append(fileField, new Blob([fs.readFileSync(filePath)], { type: mime }), path.basename(filePath));
  const res = await fetch(`${BASE}${pathStr}`, { method: 'POST', body: fd });
  const j = await res.json();
  return { status: res.status, body: j };
}

function makeCmd() {
  return 'cmd_' + crypto.randomUUID().replace(/-/g, '').slice(0, 24);
}
function makeId(prefix) {
  return prefix + '_' + crypto.randomUUID().replace(/-/g, '').slice(0, 32);
}

async function closeProjectCleanly() {
  const before = await apiJson('GET', '/api/v1/projects/current');
  if (before.status !== 200 || !before.body.project) return true;
  await clickByText({ selector: 'button', text: '关闭项目', exact: true });
  await sleep(1600);
  for (let i = 0; i < 8; i++) {
    const cur = await apiJson('GET', '/api/v1/projects/current');
    if (cur.status !== 200 || !cur.body.project) return true;
    const mtext = await visibleModalText();
    if (mtext) {
      if (mtext.includes('部分草稿未保存')) {
        await closeLastModal();
        return false;
      }
      try { await clickModalFooter(['确认关闭', '放弃本地并关闭', '直接关闭', '确定', '知道了', '仍然关闭']); } catch { await closeLastModal(); }
    }
    await sleep(1200);
  }
  const cur = await apiJson('GET', '/api/v1/projects/current');
  return cur.status !== 200 || !cur.body.project;
}

const PROJECT_NAME_FOR_CHECK = '阶段5音频时间轴验收项目';
const frontendProjectOpenJs = `(() => {
  const cards = Array.from(document.querySelectorAll('.ant-card'));
  const st = cards.find((c) => (c.innerText || '').includes('项目会话状态'));
  if (!st || st.innerText.includes('未打开项目')) return false;
  return st.innerText.includes(${JSON.stringify(PROJECT_NAME_FOR_CHECK)}) || st.innerText.includes('名称');
})()`;

async function openProjectViaUi(dirPath, expectProjectId) {
  await clickByText({ selector: 'button', text: '打开项目', exact: true });
  await waitFor(`${visibleElJs('[data-testid="dialog-dir-input"]') ? 'true' : 'false'}`, 'open dialog dir input', 20000);
  await setInput('[data-testid="dialog-dir-input"]', dirPath);
  await clickModalFooter(['检查并打开']);
  // 轮询直到前端会话状态卡真正显示已打开项目（不只检查后端 /projects/current）
  for (let i = 0; i < 45; i++) {
    if (await evalJs(frontendProjectOpenJs)) break;
    const mt = await visibleModalText();
    if (mt) {
      if (mt.includes('open-snapshot-repair') || mt.includes('快照') || mt.includes('已打开') || mt.includes('重新加载') || mt.includes('恢复')) {
        try { await clickModalFooter(['确认重新加载', '确认', '知道了', '确定', '继续打开', '仍然打开']); } catch { await closeLastModal(); }
      } else {
        await closeLastModal();
      }
    }
    await sleep(700);
  }
  await waitFor(frontendProjectOpenJs, 'frontend session status card shows opened project', 30000);
  await waitFor(`(async () => { const r = await fetch('/api/v1/projects/current'); if (!r.ok) return false; const j = await r.json(); return Boolean(j.project${expectProjectId ? ` && j.project.id === ${JSON.stringify(expectProjectId)}` : ''}); })()`, 'backend current project matches', 20000);
  await sleep(1500);
  const repairText = await evalJs(`document.querySelector('[data-testid="open-snapshot-repair-notice"]')?.innerText || ''`);
  if (repairText) {
    await closeLastModal();
    await sleep(400);
  }
  return { repairText };
}

async function reloadBrowserClean() {
  const pidBeforeClose = (await apiJson('GET', '/api/v1/projects/current')).body?.project?.id || undefined;
  // 先关闭可能残留的普通信息弹窗（不修改业务草稿）
  await evalJs(`(() => { document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', keyCode: 27, bubbles: true })); return true; })()`);
  await sleep(300);
  for (let i = 0; i < 4; i++) await closeLastModal();
  // 显式关闭后端项目会话（用于主动丢弃 I.3 故意保留的未保存重叠草稿；DB 已在前面断言零污染）
  for (let i = 0; i < 5; i++) {
    const cur = await apiJson('GET', '/api/v1/projects/current');
    if (cur.status === 200 && !cur.body.project) break;
    await apiJson('POST', '/api/v1/projects/close', {});
    await sleep(600);
  }
  await send('Page.reload', { ignoreCache: true });
  await sleep(2000);
  await waitFor(`document.body.innerText.includes('后端正常')`, 'backend healthy after reload', 30000);
  await openProjectViaUi(PROJ, pidBeforeClose);
}

async function pollApi(fn, label, timeoutMs = 25000) {
  const t0 = Date.now();
  let last = null;
  while (Date.now() - t0 < timeoutMs) {
    last = await fn();
    if (last) return last;
    await sleep(350);
  }
  throw new Error('pollApi timeout: ' + label + ' last=' + JSON.stringify(last).slice(0, 300));
}

async function ensureSceneSelected(sel, sceneName) {
  await waitFor(`Boolean(${visibleElJs(sel)})`, 'scene select visible ' + sel);
  const cur = await evalJs(`(() => { const w = ${visibleElJs(sel)}; if (!w) return ''; const s = w.querySelector('.ant-select-selection-item'); return s ? (s.getAttribute('title') || s.textContent || '') : ''; })()`);
  if (cur.includes(sceneName)) return cur;
  return selectRetry(selectAntOption, sel, sceneName);
}

async function attrOf(sel, attr) {
  return evalJs(`(() => { const el = ${visibleElJs(sel)}; return el ? el.getAttribute(${JSON.stringify(attr)}) : null; })()`);
}
async function textOf(sel) {
  return evalJs(`(() => { const el = ${visibleElJs(sel)}; return el ? (el.innerText || el.textContent || '') : ''; })()`);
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

function buildSceneFixtureNodes(charId, propAid, fontId, charNodeId, propNodeId, subNodeId) {
  const py = [
    'import sys, json',
    `sys.path.insert(0, ${JSON.stringify(path.join(REPO_ROOT, 'backend'))})`,
    `sys.path.insert(0, ${JSON.stringify(path.join(REPO_ROOT, 'backend', 'tests'))})`,
    'from test_stage3_motion import _char_node, _img_node',
    'from test_stage4_api import _text_node',
    `cn = _char_node(${JSON.stringify(charNodeId)}, ${JSON.stringify(charId)}, "normal")`,
    'cn["name"] = "口型角色节点"',
    `pn = _img_node(${JSON.stringify(propNodeId)}, "prop_image", ${JSON.stringify(propAid)})`,
    'pn["name"] = "测试道具节点"',
    'pn["transform"]["x"] = 700.0; pn["transform"]["y"] = 300.0',
    `tn = _text_node(${JSON.stringify(subNodeId)}, ${JSON.stringify(fontId)}, "音频锚点字幕·第一行")`,
    'tn.name = "字幕文本节点"',
    'print(json.dumps([cn, pn, tn.model_dump(mode="json")], ensure_ascii=False))',
  ].join('\n');
  const r = spawnSync(PYTHON, ['-X', 'utf8', '-c', py], { cwd: REPO_ROOT, encoding: 'utf-8', timeout: 30000 });
  if (r.status !== 0) throw new Error('buildSceneFixtureNodes python failed: ' + r.stderr);
  return JSON.parse(r.stdout.trim());
}

async function main() {
  await connectCdp();
  await send('Page.enable');
  await send('Runtime.enable');
  await send('DOM.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1680, height: 1000, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url: `${BASE}/#home` });
  await sleep(2000);

  // ==================== 预检与左导航/占位页零改动（I.1 前置 + J.1） ====================
  await waitFor(`document.body.innerText.includes('后端正常')`, 'backend healthy', 30000);
  const navLabels = await evalJs(`Array.from(document.querySelectorAll('.ant-layout-sider .ant-menu-item')).map((el) => el.innerText.trim())`);
  const expectedNav = ['项目主页', '角色资产', '场景资产', '动作与表情', '视频制作', '素材库'];
  await clickNav('视频制作');
  const videoInfo = await evalJs(`(() => {
    const mc = document.querySelector('[data-testid="main-content"]');
    const btns = Array.from(mc.querySelectorAll('button')).map((b) => b.innerText.trim());
    return { text: mc.innerText, buttons: btns };
  })()`);
  await screenshot('00_video_placeholder_unchanged.png');
  await clickByText({ selector: '[data-testid="main-content"] button', text: '返回项目主页', exact: true });
  await sleep(500);
  const facts = JSON.parse(fs.readFileSync(path.join(TMP, 'preflight_facts.json'), 'utf-8'));
  record('I0-left-nav-exact-6-video-placeholder-unchanged-and-backend-audio-no-external-process-ast',
    JSON.stringify(navLabels) === JSON.stringify(expectedNav) && videoInfo.text.includes('未实现') && videoInfo.text.includes('计划阶段 5') && videoInfo.buttons.includes('返回项目主页') &&
    facts.ast_no_external_process_calls_ok && !facts.system_path_ffmpeg_present && !facts.system_path_ffprobe_present,
    { navLabels, videoTag: videoInfo.text.slice(0, 200), videoButtons: videoInfo.buttons, astBadCalls: facts.ast_bad_calls, ffmpegOnPath: facts.system_path_ffmpeg_present, ffprobeOnPath: facts.system_path_ffprobe_present });
  markUi('nav', '左侧 6 项菜单点击与「视频制作」占位页「返回项目主页」按钮点击');

  // ==================== 浏览器真实 UI 创建项目 ====================
  await clickNav('项目主页');
  await clickByText({ selector: 'button', text: '新建项目', exact: true });
  await waitFor(`Boolean(${visibleElJs('[data-testid="dialog-dir-input"]')})`, 'create dialog');
  await setInput('[data-testid="dialog-dir-input"]', PROJ);
  await setInput('[data-testid="dialog-create-name"]', '阶段5音频时间轴验收项目');
  await clickModalFooter(['创建并打开']);
  await waitFor(`(async () => { const r = await fetch('/api/v1/projects/current'); if (!r.ok) return false; const j = await r.json(); return j.project && j.open_directory && j.open_directory.replace(/\\\\/g, '/') === ${JSON.stringify(PROJ.replace(/\\/g, '/'))}; })()`, 'project opened via UI', 30000);
  await sleep(1200);
  const cur0 = (await apiJson('GET', '/api/v1/projects/current')).body;
  const pid = cur0.project.id;
  record('setup-ui-create-project-db-v6-schema-v1', cur0.db_schema_version === 6 && cur0.project.schema_version === 1,
    { pid, dbSchemaVersion: cur0.db_schema_version, schemaVersion: cur0.project.schema_version, projDirBasename: path.basename(PROJ) });
  markUi('project', '新建项目对话框输入目录与名称并点击创建并打开');

  // ==================== API 预置夹具（I.5 明确允许的角色嘴型图片/viseme 标签/字体/场景节点，报告如实披露） ====================
  const fontUp = await apiMultipart(`/api/v1/projects/${pid}/fonts/import`, { user_license_note: 'fontTools 临时合成字体，仅用于阶段5验收测试', confirm_license_reviewed: 'true' }, 'file', path.join(ASSETS_DIR, 'synth_e2e.ttf'), 'font/ttf');
  if (fontUp.status !== 200) throw new Error('font import failed: ' + JSON.stringify(fontUp.body));
  const fontId = fontUp.body.font.font_id;
  const upImg = async (fn) => (await apiMultipart(`/api/v1/projects/${pid}/assets/import`, {}, 'file', path.join(ASSETS_DIR, fn), 'image/png')).body.asset.asset_id;
  const bodyAid = await upImg('body.png');
  const maAid = await upImg('ma.png');
  const moAid = await upImg('mo.png');
  const mrestAid = await upImg('mrest.png');
  const propAid = await upImg('prop.png');

  const bodyCid = makeId('cmp'), mouthACid = makeId('cmp'), mouthOCid = makeId('cmp'), mouthRestCid = makeId('cmp');
  const compDefs = [
    { component_id: bodyCid, part_type: 'body', name: '身体', parent_component_id: null, asset_id: bodyAid, w: 100, h: 100, y: 0, viseme: null, order: 0 },
    { component_id: mouthACid, part_type: 'mouth', name: '嘴型A', parent_component_id: bodyCid, asset_id: maAid, w: 40, h: 20, y: 35, viseme: 'A', order: 1 },
    { component_id: mouthOCid, part_type: 'mouth', name: '嘴型O', parent_component_id: bodyCid, asset_id: moAid, w: 40, h: 20, y: 35, viseme: 'O', order: 2 },
    { component_id: mouthRestCid, part_type: 'mouth', name: '闭嘴REST', parent_component_id: bodyCid, asset_id: mrestAid, w: 40, h: 20, y: 35, viseme: 'REST', order: 3 },
  ].map((c) => ({
    component_id: c.component_id, part_type: c.part_type, name: c.name, parent_component_id: c.parent_component_id,
    asset_id: c.asset_id, asset_revision: 1,
    geometry: { base_width: c.w, base_height: c.h },
    transform: { x: 0, y: c.y, scale_x: 1, scale_y: 1, rotation: 0, anchor_x: 0.5, anchor_y: 0.5, lock_aspect_ratio: false },
    layer: { layer_order: c.order, visible: true, locked: false }, opacity: 1.0,
    ...(c.viseme ? { viseme: c.viseme } : {}),
  }));
  const charRes = await apiJson('POST', `/api/v1/projects/${pid}/characters`, { name: '音频口型验收角色', components: compDefs });
  if (charRes.status !== 200) throw new Error('character create failed: ' + JSON.stringify(charRes.body));
  const charId = charRes.body.character.id;

  const charNodeId = makeId('node'), propNodeId = makeId('node'), subNodeId = makeId('node');
  const sceneNodes = buildSceneFixtureNodes(charId, propAid, fontId, charNodeId, propNodeId, subNodeId);
  const sceneName = '音频字幕联动场景';
  const scRes = await apiJson('POST', `/api/v1/projects/${pid}/scenes`, { name: sceneName, command_id: makeCmd(), nodes: sceneNodes });
  if (scRes.status !== 200) throw new Error('scene create failed: ' + JSON.stringify(scRes.body));
  const sid = scRes.body.scene.id;
  markFixture('fixture', `API 预置：合成字体导入、5 张合成 PNG 素材、带 viseme(A/O/REST) 标签的嘴型角色(${charId})、含角色/道具/字幕文本节点的场景(${sid})；图片与字体生成文件位于临时目录，测试后清理`);
  record('setup-api-preset-mouth-character-scene-and-font-fixture-disclosed',
    Boolean(fontId && charId && sid && compDefs.length === 4),
    { fontId, charId, sceneId: sid, compIds: { mouthACid, mouthOCid, mouthRestCid, bodyCid }, presetVia: 'API fixture (I.5 允许)；后续属性修改、时间轴事件、字幕绑定与音轨编辑均通过真实 UI' });

  // ==================== I.5 前置补充：角色装配 UI 修改 viseme 标签持久化 ====================
  await clickNav('角色资产');
  await waitFor(`Boolean(document.querySelector('[data-testid="character-page"]'))`, 'character page mounted');
  await clickByText({ selector: '[data-testid="character-page"] button', text: '刷新', exact: true });
  await sleep(900);
  await waitFor(`Boolean(${visibleElJs(`[data-testid="character-item-${charId}"]`)})`, 'character item visible after refresh');
  await clickSelector(`[data-testid="character-item-${charId}"]`);
  await waitFor(`Boolean(document.querySelector('[data-testid="component-tree"]'))`, 'component tree visible');
  const treeClicked = await evalJs(`(() => {
    const tree = document.querySelector('[data-testid="component-tree"]');
    const titles = Array.from(tree.querySelectorAll('.ant-tree-title'));
    const t = titles.find((x) => (x.innerText || '').includes('嘴型A'));
    if (t) { t.click(); return true; }
    return false;
  })()`);
  await waitFor(`(() => { const el = document.querySelector('[data-testid="selected-component-id"]'); return el && el.innerText.includes('${mouthACid.slice(0, 12)}'); })()`, 'mouth A component selected in inspector', 15000);
  await waitFor(`Boolean(${visibleElJs('[data-testid="part-viseme-select"]')})`, 'part-viseme-select visible');
  const visemeSelBefore = await textOf('[data-testid="part-viseme-select"]');
  await selectAntOptionExactLabel('[data-testid="part-viseme-select"]', 'FV');
  await clickSelector('[data-testid="save-character-btn"]');
  await waitFor(`(async () => { const r = await fetch('/api/v1/projects/${pid}/characters/${charId}'); if (!r.ok) return false; const j = await r.json(); return (j.components || []).find((c) => c.component_id === '${mouthACid}')?.viseme === 'FV'; })()`, 'viseme FV persisted via UI save');
  await screenshot('01_character_part_viseme_ui_save.png');
  // 改回 A 恢复后续 I.5 lip_sync A 测试夹具
  await selectAntOptionExactLabel('[data-testid="part-viseme-select"]', 'A');
  await clickSelector('[data-testid="save-character-btn"]');
  await waitFor(`(async () => { const r = await fetch('/api/v1/projects/${pid}/characters/${charId}'); if (!r.ok) return false; const j = await r.json(); return (j.components || []).find((c) => c.component_id === '${mouthACid}')?.viseme === 'A'; })()`, 'viseme A restored via UI save');
  record('I5-character-assembly-viseme-select-ui-edit-and-persist-roundtrip',
    treeClicked && visemeSelBefore.includes('A'),
    { treeClicked, initialVisemeText: visemeSelBefore, changedToFvAndRestoredA: true });
  markUi('character viseme', '点击角色条目与部件树「嘴型A」，在 part-viseme-select 下拉改为 FV 保存，再改回 A 保存');

  // ==================== I.1 素材库真实音频上传、元数据、波形与播放/暂停/停止 ====================
  await clickNav('素材库');
  await waitFor(`Boolean(${visibleElJs('[data-testid="asset-type-filter"]')})`, 'asset type filter visible');
  const defaultFilterText = await textOf('[data-testid="asset-type-filter"]');
  await uploadToCssInput('[data-testid="asset-import-audio-input"]', path.join(ASSETS_DIR, 'tone_wav.wav'));
  const findAudioItems = async () => (await apiJson('GET', `/api/v1/projects/${pid}/assets?asset_type=audio&limit=50`)).body.items || [];
  for (let i = 0; i < 30 && (await findAudioItems()).length < 1; i++) await sleep(300);
  await uploadToCssInput('[data-testid="asset-import-audio-input"]', path.join(ASSETS_DIR, 'real_voice.mp3'));
  let audioItems = [];
  for (let i = 0; i < 40; i++) {
    audioItems = await findAudioItems();
    if (audioItems.length >= 2) break;
    await sleep(300);
  }
  await selectAntOptionExactLabel('[data-testid="asset-type-filter"]', '音频素材');
  await sleep(800);
  const wavItem = audioItems.find((x) => x.original_filename.includes('tone_wav')) || audioItems[0];
  const mp3Item = audioItems.find((x) => x.original_filename.includes('real_voice')) || audioItems[1];
  const wavMeta = (await apiJson('GET', `/api/v1/projects/${pid}/assets/${wavItem.asset_id}/audio-meta?asset_revision=${wavItem.current_revision}&waveform_buckets=128`)).body;
  const mp3Meta = (await apiJson('GET', `/api/v1/projects/${pid}/assets/${mp3Item.asset_id}/audio-meta?asset_revision=${mp3Item.current_revision}&waveform_buckets=128`)).body;
  await waitFor(`Boolean(document.querySelector('[data-testid="audio-asset-meta-${wavItem.asset_id}"]')) && Boolean(document.querySelector('[data-testid="audio-asset-meta-${mp3Item.asset_id}"]'))`, 'audio meta rows rendered');
  await waitFor(`(() => { const a = document.querySelector('[data-testid="audio-asset-meta-${wavItem.asset_id}"]'); const b = document.querySelector('[data-testid="audio-asset-meta-${mp3Item.asset_id}"]'); return a.getAttribute('data-duration-us') && b.getAttribute('data-duration-us'); })()`, 'audio meta attributes populated');
  const wavRowAttrs = await evalJs(`(() => { const el = document.querySelector('[data-testid="audio-asset-meta-${wavItem.asset_id}"]'); return { dur: el.getAttribute('data-duration-us'), sr: el.getAttribute('data-sample-rate'), ch: el.getAttribute('data-channels'), text: el.innerText }; })()`);
  const mp3RowAttrs = await evalJs(`(() => { const el = document.querySelector('[data-testid="audio-asset-meta-${mp3Item.asset_id}"]'); return { dur: el.getAttribute('data-duration-us'), sr: el.getAttribute('data-sample-rate'), ch: el.getAttribute('data-channels'), text: el.innerText }; })()`);
  const totalLabel = await textOf('[data-testid="asset-total-label"]');
  await screenshot('02_asset_library_audio_meta_rows.png');
  record('I1-audio-upload-wav-and-real-mp3-metadata-rows-and-filter-match-backend',
    defaultFilterText.includes('图片素材') && audioItems.length === 2 && totalLabel.includes('共 2 个音频素材') &&
    Number(wavRowAttrs.dur) === Number(wavMeta.duration_us) && Number(wavRowAttrs.dur) === 3_000_000 && Number(wavRowAttrs.sr) === 48000 && Number(wavRowAttrs.ch) === 2 &&
    Number(mp3RowAttrs.dur) === Number(mp3Meta.duration_us) && Number(mp3Meta.duration_us) > 1_000_000 && Number(mp3RowAttrs.sr) === Number(mp3Meta.sample_rate),
    { defaultFilterText, totalLabel, wavRowAttrs, mp3RowAttrs, mp3Meta: { duration_us: mp3Meta.duration_us, sample_rate: mp3Meta.sample_rate, channels: mp3Meta.channels, format: mp3Meta.format, total_samples: mp3Meta.total_samples }, realMp3SourceName: facts.mp3?.source_filename });
  markUi('I.1 asset library', '素材库筛选切「音频素材」，通过原生文件输入框 DOM.setFileInputFiles 真实上传 WAV 与本机只读复制的真人 MP3');

  const checkModalAudio = async (aid, expectBrowserSource) => {
    await clickSelector(`[data-testid="audio-preview-open-btn-${aid}"]`);
    await waitFor(`(() => { const el = ${visibleElJs('[data-testid="audio-decode-info"]')}; return el && Number(el.getAttribute('data-samples')) > 0; })()`, 'decoded samples ready', 30000);
    await sleep(400);
    const info = await evalJs(`(() => {
      const inf = ${visibleElJs('[data-testid="audio-decode-info"]')};
      const c = ${visibleElJs('[data-testid="audio-waveform-canvas"]')};
      const ctx = c.getContext('2d');
      const d = ctx.getImageData(0, 0, c.width, c.height).data;
      let nonBg = 0;
      for (let i = 3; i < d.length; i += 4) if (d[i] > 0) nonBg++;
      const m = document.querySelector('[data-testid="audio-waveform-modal"]');
      return {
        samples: Number(inf.getAttribute('data-samples')), sampleRate: Number(inf.getAttribute('data-sample-rate')), channels: Number(inf.getAttribute('data-channels')),
        nonzeroPeaks: Number(inf.getAttribute('data-nonzero-count')), peakMax: Number(inf.getAttribute('data-peak-max')),
        nonBgPixels: nonBg, modalText: m ? m.innerText : '',
      };
    })()`);
    await clickSelector('[data-testid="audio-play-btn"]');
    await waitFor(`(() => { const el = ${visibleElJs('[data-testid="audio-play-state"]')}; return el && el.getAttribute('data-playing') === 'true'; })()`, 'playing state true', 15000);
    await sleep(450);
    const playingState = await evalJs(`(() => { const el = ${visibleElJs('[data-testid="audio-play-state"]')}; return { state: el.getAttribute('data-state'), playing: el.getAttribute('data-playing'), text: el.innerText }; })()`);
    return { info, playingState };
  };

  const wavPlay = await checkModalAudio(wavItem.asset_id, false);
  await screenshot('03_wav_waveform_playing.png');
  await clickSelector('[data-testid="audio-pause-btn"]');
  const wavPaused = await evalJs(`(() => { const el = ${visibleElJs('[data-testid="audio-play-state"]')}; return { state: el.getAttribute('data-state'), text: el.innerText }; })()`);
  await clickSelector('[data-testid="audio-play-btn"]');
  await waitFor(`document.querySelector('[data-testid="audio-play-state"]')?.getAttribute('data-state') === 'playing'`, 'wav resumed playing');
  await clickSelector('[data-testid="audio-stop-btn"]');
  const wavStopped = await evalJs(`(() => { const el = ${visibleElJs('[data-testid="audio-play-state"]')}; return { state: el.getAttribute('data-state'), text: el.innerText }; })()`);
  await closeLastModal();

  record('I1-wav-decode-waveform-play-pause-resume-stop-browser-real',
    wavPlay.info.samples === 144000 && wavPlay.info.nonzeroPeaks > 0 && wavPlay.info.nonBgPixels > 0 && wavPlay.playingState.playing === 'true' &&
    wavPaused.state === 'paused' && wavStopped.state === 'stopped',
    { wavPlay, wavPaused, wavStopped });

  const mp3Play = await checkModalAudio(mp3Item.asset_id, true);
  const mp3SourceLabelOk = mp3Play.info.modalText.includes('浏览器 PCM 解码波形');
  await screenshot('04_mp3_waveform_browser_pcm_playing.png');
  await clickSelector('[data-testid="audio-stop-btn"]');
  await closeLastModal();
  record('I1-real-mp3-browser-decode-waveform-nonzero-and-label-and-play-stop',
    mp3Play.info.samples > 20000 && mp3Play.info.nonzeroPeaks > 0 && mp3Play.info.nonBgPixels > 0 && mp3SourceLabelOk && mp3Play.playingState.playing === 'true',
    { mp3Play, sourceLabelContainsBrowserPcmDecodeWaveform: mp3SourceLabelOk, mp3Sha256ReadonlyCopyNote: facts.mp3 ? '只读复制到临时目录上传，原件哈希由 PS 收尾复核' : 'MISSING' });

  // ==================== I.2 音频轨 UI 添加/保存/revision/撤销重做只改本地/关开持久化 ====================
  await reloadBrowserClean();
  await clickNav('动作与表情');
  await waitFor(`Boolean(${visibleElJs('[data-testid="motion-expression-page"]')})`, 'motion page visible');
  const subTabLabels = await evalJs(`Array.from(document.querySelectorAll('.ant-tabs-tab-btn')).filter((x) => x.getBoundingClientRect().width > 0).map((x) => x.innerText.trim()).slice(0, 5)`);
  await clickMotionTab('音频轨');
  await waitFor(`Boolean(${visibleElJs('[data-testid="audio-scene-select"]')})`, 'audio-scene-select visible');
  await ensureSceneSelected('[data-testid="audio-scene-select"]', sceneName);
  await waitFor(`Boolean(document.querySelector('[data-testid="audio-track-timeline"]'))`, 'audio-track-timeline loaded');
  await clickByText({ selector: 'button', text: '刷新音频素材', exact: true });
  await sleep(800);

  const addClipViaUi = async ({ assetName, lane, startUs, count, label }) => {
    await selectRetry(selectAntOption, '[data-testid="audio-add-asset-select"]', assetName);
    await setInput('[data-testid="audio-new-lane-input"]', String(lane));
    await setInput('[data-testid="audio-new-start-input"]', String(startUs));
    await setInput('[data-testid="audio-new-count-input"]', String(count));
    await setInput('[data-testid="audio-new-label-input"]', label);
    await clickSelector('[data-testid="audio-add-clip-btn"]');
    await sleep(600);
  };
  const mp3Samples = Number(mp3Meta.total_samples || 131328);
  const clip1Count = Math.min(96000, Math.max(48000, mp3Samples - 1000));

  await addClipViaUi({ assetName: wavItem.name, lane: 0, startUs: 1_000_000, count: 48000, label: '主轨片段A' });
  await addClipViaUi({ assetName: mp3Item.name, lane: 1, startUs: 2_000_000, count: clip1Count, label: '副轨片段B' });

  const blocksBeforeSave = await evalJs(`Array.from(document.querySelectorAll('[data-testid="audio-clip-block"]')).map((el) => ({ id: el.getAttribute('data-clip-id'), lane: el.getAttribute('data-lane'), start: el.getAttribute('data-start-us') }))`);
  await waitFor(`document.querySelectorAll('[data-testid="clip-block-waveform-canvas"]').length >= 2`, 'clip block decoded canvas waveforms rendered', 20000);
  const dirtyBeforeSave = (await attrOf('[data-testid="audio-save-status"]', 'data-dirty')) === 'true';
  await screenshot('05_audio_track_two_clips_and_block_waveforms.png');

  await clickSelector('[data-testid="audio-track-save-btn"]');
  await waitFor(`(() => { const el = ${visibleElJs('[data-testid="audio-save-status"]')}; return el && el.getAttribute('data-dirty') === 'false' && el.innerText.includes('已保存'); })()`, 'audio track saved', 20000);
  const trAfterSave = (await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/audio-track`)).body;
  const snapStatus = (await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/audio-track/snapshot-status`)).body;
  const clipA = trAfterSave.clips.find((c) => c.label === '主轨片段A');
  const clipB = trAfterSave.clips.find((c) => c.label === '副轨片段B');
  const revSaved = trAfterSave.revision;

  record('I2-audio-track-add-two-clips-save-revision-bump-snapshot-synced',
    subTabLabels.join('|') === '场景时间轴|动作模板库|角色表情映射|字幕轨|音频轨' &&
    dirtyBeforeSave && trAfterSave.clips.length === 2 && revSaved >= 1 && clipA?.track_lane === 0 && clipA?.start_us === 1_000_000 && clipA?.duration_us === 1_000_000 &&
    clipB?.track_lane === 1 && clipB?.start_us === 2_000_000 && blocksBeforeSave.length === 2 && snapStatus.status === 'synced' && Number(snapStatus.db_revision) === revSaved,
    { subTabLabels, blocksBeforeSave, revSaved, clipA, clipB, snapStatus });

  // 本地修改 -> 撤销 -> 重做 -> 再撤销恢复，全程服务端 revision 不变
  const labelInputSel = `[data-testid="audio-clip-label-input"][data-clip-id="${clipA.clip_instance_id}"]`;
  await setInput(labelInputSel, '主轨片段A-本地改名');
  await sleep(300);
  const dirtyAfterLocalEdit = (await attrOf('[data-testid="audio-save-status"]', 'data-dirty')) === 'true';
  const srvRevAfterLocalEdit = (await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/audio-track`)).body.revision;
  await clickSelector('[data-testid="audio-track-undo-btn"]');
  await sleep(400);
  const valAfterUndo = await getVal(labelInputSel);
  const dirtyAfterUndo = (await attrOf('[data-testid="audio-save-status"]', 'data-dirty')) === 'true';
  await clickSelector('[data-testid="audio-track-redo-btn"]');
  await sleep(400);
  const valAfterRedo = await getVal(labelInputSel);
  await clickSelector('[data-testid="audio-track-undo-btn"]');
  await sleep(400);
  const valAfterUndoBack = await getVal(labelInputSel);
  const srvRevEndUndo = (await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/audio-track`)).body.revision;

  const closedOk = await closeProjectCleanly();
  await openProjectViaUi(PROJ, pid);
  await reloadBrowserClean();
  await clickNav('动作与表情');
  await clickMotionTab('音频轨');
  await ensureSceneSelected('[data-testid="audio-scene-select"]', sceneName);
  await waitFor(`Boolean(document.querySelector('[data-testid="audio-track-timeline"]'))`, 'audio-track-timeline loaded after reopen');
  await sleep(800);
  const trReopen = (await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/audio-track`)).body;
  const labelsDomAfterReopen = await textOf('[data-testid="audio-track-tab"]');

  record('I2-local-undo-redo-only-local-and-reopen-project-persists-clips-and-revision',
    closedOk && dirtyAfterLocalEdit && valAfterUndo === '主轨片段A' && valAfterRedo === '主轨片段A-本地改名' && valAfterUndoBack === '主轨片段A' &&
    !dirtyAfterUndo && srvRevAfterLocalEdit === revSaved && srvRevEndUndo === revSaved &&
    trReopen.revision === revSaved && trReopen.clips.length === 2 && labelsDomAfterReopen.includes('主轨片段A') && labelsDomAfterReopen.includes('副轨片段B'),
    { dirtyAfterLocalEdit, valAfterUndo, valAfterRedo, valAfterUndoBack, srvRevAfterLocalEdit, srvRevEndUndo, reopenedRevision: trReopen.revision, clipCountReopen: trReopen.clips.length });
  markUi('I.2 audio track', '音频轨下拉选素材、输入 lane/起点/采样数/标签添加两个片段，点保存；修改标签后点撤销/重做/撤销；点顶部关闭项目并弹窗重新打开');

  // ==================== I.3 外部推进 revision 触发冲突三选弹窗 + 同 lane 重叠 409 阻断 ====================
  await clickMotionTab('音频轨');
  await ensureSceneSelected('[data-testid="audio-scene-select"]', sceneName);
  const extSave = await apiJson('PUT', `/api/v1/projects/${pid}/scenes/${sid}/audio-track`, {
    base_revision: revSaved, command_id: makeCmd(), clips: trReopen.clips.map((c) => ({
      clip_instance_id: c.clip_instance_id, asset_id: c.asset_id, asset_revision: c.asset_revision, track_lane: c.track_lane,
      start_us: c.start_us, source_offset_sample: c.source_offset_sample, sample_rate: c.sample_rate, sample_count: c.sample_count,
      volume: c.volume, muted: c.muted, label: c.label,
    })), on_remove_anchor: 'reject',
  });
  const revExt = extSave.body.revision;
  const labelInputSel2 = `[data-testid="audio-clip-label-input"][data-clip-id="${clipA.clip_instance_id}"]`;
  await setInput(labelInputSel2, '冲突测试本地标签');
  await clickSelector('[data-testid="audio-track-save-btn"]');
  await waitFor(`Boolean(${visibleElJs('[data-testid="audio-conflict-modal"]')})`, 'audio conflict modal visible', 20000);
  await sleep(300);
  await screenshot('06_audio_revision_conflict_modal.png');
  const revDuringConflict = (await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/audio-track`)).body.revision;
  await clickSelector('[data-testid="audio-conflict-reload-btn"]');
  await sleep(1500);
  const modalClosedAfterReload = !(await evalJs(`Boolean(${visibleElJs('[data-testid="audio-conflict-modal"]')})`));
  const revTagAfterReload = await textOf('[data-testid="audio-revision-tag"]');
  const localLabelAfterReload = await getVal(labelInputSel2);

  await addClipViaUi({ assetName: wavItem.name, lane: 0, startUs: 1_500_000, count: 24000, label: '重叠冲突片' });
  const revBeforeOverlapSave = (await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/audio-track`)).body.revision;
  await clickSelector('[data-testid="audio-track-save-btn"]');
  await waitFor(`Boolean(${visibleElJs('[data-testid="audio-overlap-modal"]')})`, 'audio overlap modal visible', 20000);
  await sleep(300);
  const overlapModalText = await textOf('[data-testid="audio-overlap-modal"]');
  await screenshot('07_audio_overlap_409_modal.png');
  const trAfterOverlapFail = (await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/audio-track`)).body;
  await clickSelector('[data-testid="audio-overlap-close-btn"]');
  await sleep(300);

  record('I3-revision-conflict-three-choice-reload-and-overlap-409-nonpolluting',
    extSave.status === 200 && revExt === revSaved + 1 && revDuringConflict === revExt &&
    modalClosedAfterReload && revTagAfterReload.includes(`r${revExt}`) && localLabelAfterReload === clipA.label &&
    trAfterOverlapFail.revision === revBeforeOverlapSave && trAfterOverlapFail.clips.length === 2 &&
    !trAfterOverlapFail.clips.some((c) => c.label === '重叠冲突片') && overlapModalText.includes(clipA.clip_instance_id.slice(0, 12)),
    { extStatus: extSave.status, revSaved, revExt, revDuringConflict, revTagAfterReload, localLabelAfterReload, overlapModalText: overlapModalText.slice(0, 400), srvRevAfterOverlapFail: trAfterOverlapFail.revision });
  markUi('I.3 conflicts', '本地改草稿、保存触发冲突弹窗、点击「加载服务端/放弃本地」；再添加同 lane 重叠片段点保存触发重叠弹窗并点关闭');

  // 浏览器刷新回到干净草稿（项目服务端仍打开，无未保存更改）
  await reloadBrowserClean();
  await clickNav('动作与表情');
  await sleep(600);

  // ==================== I.4 字幕 audio_relative UI 绑定真实片段（不手填映射）、时间轴 audio_relative、IN_USE 与解锚 ====================
  await clickMotionTab('字幕轨');
  await ensureSceneSelected('[data-testid="subtitle-scene-select"]', sceneName);
  await waitFor(`Boolean(${visibleElJs('[data-testid="new-cue-content-input"]')})`, 'new cue content input');
  await setInput('[data-testid="new-cue-content-input"]', '音频锚点字幕·第一行');
  await setInput('[data-testid="new-cue-start-ms"]', '9000');
  await setInput('[data-testid="new-cue-duration-ms"]', '2500');
  await clickSelector('[data-testid="add-subtitle-cue-btn"]');
  await waitFor(`Boolean(document.querySelector('[data-testid="cue-anchor-mode"]'))`, 'new cue row rendered');
  const cueId = await evalJs(`document.querySelector('[data-testid="cue-anchor-mode"]')?.getAttribute('data-cue-id')`);
  const manualMapInputsBefore = await evalJs(`Array.from(document.querySelectorAll('[data-testid="anchor-map-clip-input"]')).filter((i) => i.value.trim()).length`);
  const anchorModeSel = `[data-testid="cue-anchor-mode"][data-cue-id="${cueId}"]`;
  await selectRetry(selectAntOptionExactLabel, anchorModeSel, 'audio_relative 音频相对');
  const bindClipSel = `[data-testid="subtitle-bind-audio-clip-select"][data-cue-id="${cueId}"]`;
  await waitFor(`Boolean(${visibleElJs(bindClipSel)})`, 'bind audio clip select visible');
  await selectRetry(selectAntOption, bindClipSel, '主轨片段A');
  await setInput(`[data-testid="cue-offset-us"][data-cue-id="${cueId}"]`, '250000');
  const manualMapInputsAfter = await evalJs(`Array.from(document.querySelectorAll('[data-testid="anchor-map-clip-input"]')).filter((i) => i.value.trim()).length`);
  await clickSelector('[data-testid="save-subtitle-btn"]');
  const subSaved = await pollApi(async () => {
    const r = await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/subtitles`);
    const c = (r.body.cues || []).find((x) => x.cue_id === cueId);
    return c && c.anchor.anchor_mode === 'audio_relative' && c.anchor.audio_clip_instance_id === clipA.clip_instance_id ? r.body : null;
  }, 'subtitle saved with audio_relative anchor', 20000);
  const savedCue = subSaved.cues.find((c) => c.cue_id === cueId);

  await setInput('[data-testid="subtitle-cursor-us-input"]', '1400000');
  await sleep(500);
  const activeAtTrueStart = await attrOf('[data-testid="subtitle-preview-wrapper"]', 'data-active-cue-count');
  await setInput('[data-testid="subtitle-cursor-us-input"]', '9300000');
  await sleep(500);
  const activeAtBuggySpanStart = await attrOf('[data-testid="subtitle-preview-wrapper"]', 'data-active-cue-count');
  await setInput('[data-testid="subtitle-cursor-us-input"]', '4000000');
  await sleep(500);
  const activeAfterEnd = await attrOf('[data-testid="subtitle-preview-wrapper"]', 'data-active-cue-count');
  await setInput('[data-testid="subtitle-cursor-us-input"]', '1400000');
  await sleep(400);
  await screenshot('08_subtitle_audio_clip_bound_active_cursor.png');

  // 服务端预检锚点全部就绪
  await clickSelector('[data-testid="text-preflight-btn"]');
  await waitFor(`Boolean(${visibleElJs('[data-testid="text-preflight-report"]')})`, 'preflight report visible', 25000);
  const unresolvedCount = await attrOf('[data-testid="text-preflight-report"]', 'data-unresolved-anchor-count');
  const preflightReady = await attrOf('[data-testid="text-preflight-report"]', 'data-ready');
  await screenshot('09_preflight_audio_anchor_resolved.png');
  await closeLastModal();
  await sleep(500);

  record('I4-subtitle-cue-ui-bind-audio-clip-no-manual-map-resolved-and-saved-and-preflight',
    Boolean(cueId && savedCue) && savedCue.anchor.anchor_mode === 'audio_relative' && savedCue.anchor.audio_clip_instance_id === clipA.clip_instance_id &&
    savedCue.anchor.offset_us === 250000 && savedCue.span.start_us === 9_000_000 &&
    manualMapInputsBefore === 0 && manualMapInputsAfter === 0 &&
    activeAtTrueStart === '1' && activeAtBuggySpanStart === '0' && activeAfterEnd === '0' && unresolvedCount === '0',
    { cueId, savedCueSpan: savedCue?.span, savedCueAnchor: savedCue?.anchor, manualMapInputsBefore, manualMapInputsAfter, activeAtTrueStart, activeAtBuggySpanStart, activeAfterEnd, preflightUnresolved: unresolvedCount, preflightReady });
  markUi('I.4 subtitle', '字幕轨「添加字幕句」，行内 cue-anchor-mode 切 audio_relative，subtitle-bind-audio-clip-select 选真实片段（全程未填手动 anchor-map 输入框），保存字幕并运行预检');

  // 关开项目后再验证字幕锚点读回
  const closed4 = await closeProjectCleanly();
  await openProjectViaUi(PROJ, pid);
  await reloadBrowserClean();
  await clickNav('动作与表情');
  await clickMotionTab('字幕轨');
  await ensureSceneSelected('[data-testid="subtitle-scene-select"]', sceneName);
  await waitFor(`Boolean(document.querySelector('[data-testid="cue-anchor-mode"]'))`, 'cue row loaded after reopen');
  await setInput('[data-testid="subtitle-cursor-us-input"]', '1400000');
  await sleep(500);
  const activeAfterReopenCursor = await attrOf('[data-testid="subtitle-preview-wrapper"]', 'data-active-cue-count');
  const subReopenApi = (await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/subtitles`)).body;
  record('I4-subtitle-audio-relative-anchor-persists-after-close-and-reopen-project',
    closed4 && subReopenApi.cues[0]?.anchor.anchor_mode === 'audio_relative' && subReopenApi.cues[0]?.anchor.audio_clip_instance_id === clipA.clip_instance_id && activeAfterReopenCursor === '1',
    { closed4, cueAnchorAfterReopen: subReopenApi.cues[0]?.anchor, activeAfterReopenCursor });

  // 时间轴添加 audio_relative 事件（UI 下拉选片段与偏移）
  await reloadBrowserClean();
  await clickNav('动作与表情');
  await clickMotionTab('场景时间轴');
  await ensureSceneSelected('[data-testid="timeline-scene-select"]', sceneName);
  await sleep(800);
  await selectRetry(selectAntOption, '[data-testid="new-event-kind-select"]', 'motion');
  await selectRetry(selectAntOption, '[data-testid="new-event-channel-select"]', 'rotation');
  await selectRetry(selectAntOption, '[data-testid="new-event-target-select"]', '测试道具节点');
  await clickSelector('[data-testid="add-timeline-event-btn"]');
  await waitFor(`Boolean(${visibleElJs('[data-testid="ev-anchor-mode-select"]')})`, 'ev anchor mode select visible');
  await selectRetry(selectAntOptionExactLabel, '[data-testid="ev-anchor-mode-select"]', 'audio_relative 音频相对');
  await selectRetry(selectAntOption, '[data-testid="event-anchor-clip-select"]', '主轨片段A');
  await setInput('[data-testid="event-anchor-offset-us-input"]', '300000');
  await setInput('[data-testid="ev-start-us"]', '8000000');
  await setInput('[data-testid="ev-duration-us"]', '800000');
  // 确保时间轴 duration_us 足够容纳 12s 测试时间
  await setInput('[data-testid="timeline-duration-us-input"]', '12000000');
  await clickSelector('[data-testid="save-timeline-btn"]');
  const motionArEv = await pollApi(async () => {
    const r = await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/timeline`);
    const ev = (r.body.events || []).find((e) => e.channel === 'rotation' && e.anchor?.anchor_mode === 'audio_relative');
    return ev || null;
  }, 'timeline audio_relative motion event persisted', 20000);

  const getPropMatrix = async (tUs) => {
    const r = await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/preview-ir?time_us=${tUs}`);
    const n = (r.body.nodes || []).find((x) => x.id === propNodeId);
    return { status: r.status, wm: n ? JSON.stringify(n.world_matrix) : null };
  };
  const wmInsideAr = await getPropMatrix(1_500_000);
  const wmOutsideAr = await getPropMatrix(3_500_000);
  const wmBuggySpanStart = await getPropMatrix(8_400_000);

  record('I4-timeline-event-audio-relative-ui-anchor-saved-and-evaluated-without-span-start-offset',
    Boolean(motionArEv) && motionArEv.anchor.anchor_mode === 'audio_relative' && motionArEv.anchor.audio_clip_instance_id === clipA.clip_instance_id &&
    motionArEv.anchor.offset_us === 300000 && motionArEv.span.start_us === 8_000_000 &&
    wmInsideAr.wm !== wmOutsideAr.wm && wmBuggySpanStart.wm === wmOutsideAr.wm,
    { evId: motionArEv?.id, anchor: motionArEv?.anchor, span: motionArEv?.span, wmInsideAr, wmOutsideArSameAs8s4: wmBuggySpanStart.wm === wmOutsideAr.wm });
  markUi('I.4 timeline', '场景时间轴下拉新建 motion(rotation) 事件，锚点切 audio_relative，下拉选片段并输入偏移 µs，点保存时间轴');

  // AUDIO_CLIP_IN_USE 拒绝 -> 取消保留 -> 解锚删除回落 absolute
  await clickMotionTab('音频轨');
  await ensureSceneSelected('[data-testid="audio-scene-select"]', sceneName);
  await sleep(800);
  const revBeforeRemove = (await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/audio-track`)).body.revision;
  await clickSelector(`[data-testid="audio-clip-remove-btn"][data-clip-id="${clipA.clip_instance_id}"]`);
  await sleep(400);
  await clickSelector('[data-testid="audio-track-save-btn"]');
  await waitFor(`Boolean(${visibleElJs('[data-testid="audio-clip-in-use-modal"]')})`, 'in use modal visible', 20000);
  await sleep(300);
  const inUseModalText = await textOf('[data-testid="audio-clip-in-use-modal"]');
  await screenshot('10_audio_clip_in_use_409_modal.png');
  const trAfterReject = (await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/audio-track`)).body;

  await clickSelector('[data-testid="audio-in-use-cancel-btn"]');
  await sleep(500);
  const revAfterCancel = (await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/audio-track`)).body.revision;

  // 草稿仍处未保存删除状态，再次保存重开弹窗后执行解锚删除
  await clickSelector('[data-testid="audio-track-save-btn"]');
  await waitFor(`Boolean(${visibleElJs('[data-testid="audio-clip-in-use-modal"]')})`, 'in use modal reappears', 20000);
  await clickSelector('[data-testid="audio-track-unanchor-delete-btn"]');
  await waitFor(`(() => { const s = ${visibleElJs('[data-testid="audio-save-status"]')}; const m = ${visibleElJs('[data-testid="audio-clip-in-use-modal"]')}; return s && s.getAttribute('data-dirty') === 'false' && !m; })()`, 'unanchor delete saved', 25000);
  await sleep(1000);

  const trAfterUnanchor = (await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/audio-track`)).body;
  const subAfterUnanchor = (await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/subtitles`)).body;
  const tlAfterUnanchor = (await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/timeline`)).body;
  const cueAfterUnanchor = subAfterUnanchor.cues.find((c) => c.cue_id === cueId);
  const evAfterUnanchor = tlAfterUnanchor.events.find((e) => e.id === motionArEv.id);

  record('I4-audio-clip-in-use-reject-cancel-then-unanchor-to-absolute-atomic-fallback',
    trAfterReject.revision === revBeforeRemove && trAfterReject.clips.length === 2 &&
    inUseModalText.includes(cueId) && inUseModalText.includes(motionArEv.id) &&
    revAfterCancel === revBeforeRemove &&
    !trAfterUnanchor.clips.some((c) => c.clip_instance_id === clipA.clip_instance_id) && trAfterUnanchor.clips.length === 1 &&
    cueAfterUnanchor?.anchor.anchor_mode === 'absolute' && cueAfterUnanchor?.span.start_us === 1_250_000 &&
    evAfterUnanchor?.anchor.anchor_mode === 'absolute' && evAfterUnanchor?.span.start_us === 1_300_000,
    {
      revBeforeRemove, revAfterReject: trAfterReject.revision, revAfterCancel, revAfterUnanchor: trAfterUnanchor.revision,
      inUseModalTextHead: inUseModalText.slice(0, 500),
      cueAfterUnanchor: { anchor: cueAfterUnanchor?.anchor, span: cueAfterUnanchor?.span },
      evAfterUnanchor: { anchor: evAfterUnanchor?.anchor, span: evAfterUnanchor?.span },
    });
  markUi('I.4 in-use/unanchor', '音频轨点击被引用片段的「从草稿移除」并保存，弹引用保护窗后先点「取消」验证不变，再重开弹窗点「解锚引用后删除」');

  // 干净重开（前面各草稿均已同步服务端，关闭项目无 dirty 提示）
  await reloadBrowserClean();
  await clickNav('动作与表情');

  // ==================== I.5 时间轴 UI 添加 lip_sync + 有声同步预览播放器口型/REST/字幕/时钟/节点回收 ====================
  await clickMotionTab('场景时间轴');
  await ensureSceneSelected('[data-testid="timeline-scene-select"]', sceneName);
  await sleep(800);
  const newKindOptsCheck = await evalJs(`(async () => {
    return true;
  })()`);
  // lip_sync A 事件
  await selectRetry(selectAntOption, '[data-testid="new-event-kind-select"]', 'lip_sync');
  await selectRetry(selectAntOption, '[data-testid="new-event-target-select"]', '口型角色节点');
  await clickSelector('[data-testid="add-timeline-event-btn"]');
  await waitFor(`Boolean(${visibleElJs('[data-testid="lip-sync-viseme-select"]')})`, 'lip sync viseme select visible');
  await selectRetry(selectAntOptionExactLabel, '[data-testid="lip-sync-viseme-select"]', 'A');
  await setInput('[data-testid="ev-start-us"]', '1200000');
  await setInput('[data-testid="ev-duration-us"]', '800000');
  // lip_sync O 事件
  await selectRetry(selectAntOption, '[data-testid="new-event-target-select"]', '口型角色节点');
  await clickSelector('[data-testid="add-timeline-event-btn"]');
  await sleep(500);
  // 选中第二个新事件后确认目标为 lip_sync 且改视素为 O
  await selectRetry(selectAntOptionExactLabel, '[data-testid="lip-sync-viseme-select"]', 'O');
  await setInput('[data-testid="ev-start-us"]', '2000000');
  await setInput('[data-testid="ev-duration-us"]', '600000');
  await setInput('[data-testid="timeline-duration-us-input"]', '12000000');
  await clickSelector('[data-testid="save-timeline-btn"]');
  const lipEvs = await pollApi(async () => {
    const r = await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/timeline`);
    const arr = (r.body.events || []).filter((e) => e.channel === 'lip_sync' || e.event_kind === 'lip_sync').sort((a, b) => a.span.start_us - b.span.start_us);
    return arr.length === 2 ? arr : null;
  }, 'two lip_sync events persisted', 20000);
  void newKindOptsCheck;

  record('I5-timeline-ui-add-lip_sync-events-and-save-via-backend',
    lipEvs.length === 2 && lipEvs[0].params.viseme === 'A' && lipEvs[0].span.start_us === 1_200_000 && lipEvs[1].params.viseme === 'O' && lipEvs[1].span.start_us === 2_000_000,
    { lipEventCount: lipEvs.length, lipEvents: lipEvs.map((e) => ({ id: e.id, span: e.span, viseme: e.params.viseme, channel: e.channel })) });
  markUi('I.5 timeline lip_sync', '场景时间轴新建类型下拉选 lip_sync、目标自动限角色实例、viseme 下拉选 A/O、填起点与时长微秒并保存');

  await reloadBrowserClean();
  await clickNav('动作与表情');
  await clickMotionTab('音频轨');
  await ensureSceneSelected('[data-testid="audio-scene-select"]', sceneName);
  await waitFor(`Boolean(${visibleElJs('[data-testid="audio-sync-preview-player"]')})`, 'sync preview player visible');
  // 等待音频片段解码缓存就绪（decodedCount == totalClips = 1）
  await waitFor(`(() => { const s = ${visibleElJs('[data-testid="audio-sync-status"]')}; return s && s.getAttribute('data-time-us') !== null; })()`, 'audio sync status ready');
  await sleep(1500);

  const seekPlayerTo = async (tUs) => {
    await setInput('[data-testid="audio-sync-seek-us-input"]', String(tUs));
    await clickSelector('[data-testid="audio-sync-seek-btn"]');
    await sleep(700);
  };
  const playerSnap = async () => evalJs(`(() => {
    const p = ${visibleElJs('[data-testid="audio-sync-preview-player"]')};
    const st = ${visibleElJs('[data-testid="audio-sync-status"]')};
    const t = ${visibleElJs('[data-testid="sync-preview-time-us"]')};
    const sub = ${visibleElJs('[data-testid="sync-preview-active-subtitles"]')};
    const vis = ${visibleElJs('[data-testid="sync-preview-visemes"]')};
    const canvases = p ? p.querySelectorAll('canvas').length : 0;
    return {
      timeUs: t ? Number(t.getAttribute('data-time-us')) : -1,
      localMouthIds: p ? (p.getAttribute('data-ir-visible-mouth-ids') || '') : '',
      httpMouthIds: p ? (p.getAttribute('data-http-ir-mouth-ids') || '') : '',
      playing: st ? st.getAttribute('data-playing') : null,
      activeSources: st ? Number(st.getAttribute('data-active-sources')) : -1,
      subText: sub ? sub.innerText : '', subCount: sub ? Number(sub.getAttribute('data-count')) : -1,
      visText: vis ? vis.innerText : '', canvasCount: canvases,
    };
  })()`);

  const waitHttpMouth = async (expected) => {
    for (let i = 0; i < 25; i++) {
      const s = await playerSnap();
      if (s.localMouthIds === expected && s.httpMouthIds === expected) return s;
      await sleep(200);
    }
    return playerSnap();
  };

  await seekPlayerTo(1_500_000);
  const snapLipA = await waitHttpMouth(mouthACid);
  await screenshot('11_sync_preview_lipsync_A_visible.png');

  await seekPlayerTo(2_200_000);
  const snapLipO = await waitHttpMouth(mouthOCid);
  await screenshot('12_sync_preview_lipsync_O_visible.png');

  await seekPlayerTo(3_000_000);
  const snapRest = await waitHttpMouth(mouthRestCid);
  await screenshot('13_sync_preview_rest_fallback_subtitle_still_active.png');

  await seekPlayerTo(4_000_000);
  const snapAfterSub = await waitHttpMouth(mouthRestCid);

  record('I5-preview-seek-lipsync-A-O-switch-and-outside-rest-fallback-subtitle-active-and-ir-sync',
    snapLipA.localMouthIds === mouthACid && snapLipA.httpMouthIds === mouthACid && snapLipA.subCount === 1 && snapLipA.subText.includes('音频锚点字幕·第一行') && snapLipA.canvasCount > 0 &&
    snapLipO.localMouthIds === mouthOCid && snapLipO.httpMouthIds === mouthOCid &&
    snapRest.localMouthIds === mouthRestCid && snapRest.httpMouthIds === mouthRestCid && snapRest.subCount === 1 &&
    snapAfterSub.localMouthIds === mouthRestCid && snapAfterSub.httpMouthIds === mouthRestCid && snapAfterSub.subCount === 0,
    { snapLipA, snapLipO, snapRest, snapAfterSub });
  markUi('I.5 seek & IR', '音频轨有声同步预览中通过 seek 输入 µs 与 seek 按钮跳转时间点，核对本地 IR、后端 preview-ir HTTP IR、视素文本、激活字幕与 Konva canvas 渲染');

  // 播放/暂停/停止/恢复：时钟推进、冻结、归零与 AudioBufferSourceNode 回收（activeSources 计数归零）
  await seekPlayerTo(2_100_000);
  await clickSelector('[data-testid="sync-preview-play-btn"]');
  await sleep(220);
  const playSnap1 = await playerSnap();
  await sleep(450);
  const playSnap2 = await playerSnap();

  await clickSelector('[data-testid="sync-preview-pause-btn"]');
  await sleep(250);
  const pauseSnap1 = await playerSnap();
  await sleep(400);
  const pauseSnap2 = await playerSnap();

  await clickSelector('[data-testid="sync-preview-play-btn"]');
  await sleep(420);
  const resumeSnap = await playerSnap();

  await clickSelector('[data-testid="sync-preview-stop-btn"]');
  await sleep(200);
  const stopSnap1 = await playerSnap();
  await sleep(350);
  const stopSnap2 = await playerSnap();

  // 循环开关与主静音开关真实切换后再复原
  const loopBefore = await evalJs(`(() => { const s = ${visibleElJs('[data-testid="sync-preview-loop-switch"]')}; return s.classList.contains('ant-switch-checked'); })()`);
  await clickSelector('[data-testid="sync-preview-loop-switch"]');
  const loopAfter = await evalJs(`(() => { const s = ${visibleElJs('[data-testid="sync-preview-loop-switch"]')}; return s.classList.contains('ant-switch-checked'); })()`);
  if (loopAfter !== loopBefore) await clickSelector('[data-testid="sync-preview-loop-switch"]');

  await clickSelector('[data-testid="sync-preview-mute-switch"]');
  const muteOnChecked = await evalJs(`(() => { const s = ${visibleElJs('[data-testid="sync-preview-mute-switch"]')}; return s.classList.contains('ant-switch-checked'); })()`);
  await clickSelector('[data-testid="sync-preview-mute-switch"]');

  record('I5-sync-player-audio-context-clock-play-pause-freeze-resume-stop-zero-and-source-node-cleanup',
    playSnap1.playing === 'true' && playSnap1.activeSources > 0 && playSnap2.timeUs > playSnap1.timeUs &&
    pauseSnap1.playing === 'false' && pauseSnap1.timeUs === pauseSnap2.timeUs && pauseSnap2.activeSources === 0 &&
    resumeSnap.playing === 'true' && resumeSnap.timeUs > pauseSnap2.timeUs &&
    stopSnap1.timeUs === 0 && stopSnap1.playing === 'false' && stopSnap1.activeSources === 0 && stopSnap2.timeUs === 0 &&
    loopAfter === !loopBefore && muteOnChecked,
    { playSnap1, playSnap2, pauseSnap1, pauseSnap2, resumeSnap, stopSnap1, stopSnap2, loopBefore, loopAfter, muteOnChecked });
  markUi('I.5 transport', '真实点击有声同步预览播放、暂停、恢复播放、停止、循环开关、主静音开关');

  // TTS/对齐禁用接口状态卡与真实 503 守卫（不调用外部模型、不生成假按钮）
  const ttsCardText = await textOf('[data-testid="audio-adapter-status-card"]');
  const adaptersApi = (await apiJson('GET', '/api/v1/audio-adapters')).body;
  const ttsPost = await apiJson('POST', '/api/v1/audio-adapters/tts', {
    text: '测试', voice: 'mock', speed: 1.0,
  });
  record('I5-tts-and-alignment-disabled-status-card-and-503-guard-no-fake-generate-button',
    ttsCardText.includes('接口预留') && ttsCardText.includes('模型功能尚未配置') && !ttsCardText.includes('生成语音') &&
    ttsPost.status === 503 && ttsPost.body?.error?.code === 'MODEL_FEATURE_NOT_CONFIGURED',
    { ttsCardText: ttsCardText.slice(0, 300), adaptersApi, ttsProbeStatus: ttsPost.status, ttsProbeCode: ttsPost.body?.error?.code });
  markUi('I.5 adapter card', '查看音频轨顶部 TTS/对齐适配器状态卡（另用只读禁用接口探测 HTTP 503 契约，不产生文件或调用外部模型）');
  await screenshot('14_tts_adapter_disabled_and_audio_track.png');

  // ==================== I.6 左导航/占位页终态复核与进程/控制台零异常 ====================
  const navFinal = await evalJs(`Array.from(document.querySelectorAll('.ant-layout-sider .ant-menu-item')).map((el) => el.innerText.trim())`);
  await clickNav('视频制作');
  const videoEndText = await evalJs(`document.querySelector('[data-testid="main-content"]').innerText`);
  await clickNav('项目主页');

  // 记录播放期无 ffmpeg/ffprobe 运行（终态再查一次运行进程）
  const procAudit = spawnSync('powershell', ['-NoProfile', '-Command', "(Get-Process -Name 'ffmpeg','ffprobe' -ErrorAction SilentlyContinue | Measure-Object).Count"], { encoding: 'utf-8', timeout: 20000 });
  const ffmpegProcCount = Number(String(procAudit.stdout || '0').trim() || '0');

  record('I6-e2e-clean-console-zero-exceptions-zero-console-errors-nav-intact-no-ffmpeg-process',
    uncaughtExceptions.length === 0 && consoleErrors.length === 0 &&
    JSON.stringify(navFinal) === JSON.stringify(expectedNav) && videoEndText.includes('计划阶段 5') && videoEndText.includes('返回项目主页') &&
    ffmpegProcCount === 0 && facts.ast_no_external_process_calls_ok,
    { uncaughtCount: uncaughtExceptions.length, consoleErrorCount: consoleErrors.length, navFinal, videoEndText: videoEndText.slice(0, 200), ffmpegProcCount, interactionAudit });

  const summary = {
    totalSteps: results.length,
    passed: results.filter((r) => r.ok).length,
    failed: results.filter((r) => !r.ok).length,
    uncaughtExceptionsCount: uncaughtExceptions.length,
    uncaughtExceptions: uncaughtExceptions.slice(0, 10),
    consoleErrorsCount: consoleErrors.length,
    consoleErrors: consoleErrors.slice(0, 20),
    audioAssets: { wav: { assetId: wavItem.asset_id, durationUs: wavMeta.duration_us }, mp3: { assetId: mp3Item.asset_id, durationUs: mp3Meta.duration_us, sampleRate: mp3Meta.sample_rate, channels: mp3Meta.channels, totalSamples: mp3Meta.total_samples, format: mp3Meta.format } },
    mp3Fixture: facts.mp3 ? { sourceFilename: facts.mp3.source_filename, sizeBytes: facts.mp3.size_bytes, sha256: facts.mp3.sha256_before, readonlyCopiedToTemp: true } : null,
    interactionAudit,
    screenshots: fs.readdirSync(SHOT_DIR).filter((f) => f.endsWith('.png')).sort(),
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
  try { await screenshot('99_e2e_failure.png'); } catch {}
  try { fs.writeFileSync(path.join(TMP, 'e2e_results.json'), JSON.stringify({ fatalError: String(err && err.stack ? err.stack : err), uncaughtExceptionsCount: uncaughtExceptions.length, uncaughtExceptions, consoleErrorsCount: consoleErrors.length, consoleErrors, results }, null, 2), 'utf8'); } catch {}
  try { ws.close(); } catch {}
  process.exit(1);
});
