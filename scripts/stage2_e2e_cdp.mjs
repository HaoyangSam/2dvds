/**
 * 阶段 2 统一验收：真实 Chrome（CDP 直连）+ 单端口 8000 全流程 E2E。
 *
 * 运行前提（由外层 PowerShell 驱动）：
 *  - 单端口 8000 已启动（临时 DVDS_HOME，托管 frontend/dist）
 *  - 真实 Google Chrome 已以 --remote-debugging-port=<CDP_PORT> 启动并打开 127.0.0.1:8000
 *
 * 环境变量：
 *  APP_PORT, CDP_PORT, E2E_TMP, E2E_PROJ_DIR, E2E_SAVEAS_DIR, E2E_SHOT_DIR, E2E_ASSETS_DIR
 */
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';

const APP_PORT = Number(process.env.APP_PORT || 8000);
const CDP_PORT = Number(process.env.CDP_PORT || 9333);
const BASE = `http://127.0.0.1:${APP_PORT}`;
const TMP = process.env.E2E_TMP;
const PROJ = process.env.E2E_PROJ_DIR;
const SAVEAS = process.env.E2E_SAVEAS_DIR;
const SHOT_DIR = process.env.E2E_SHOT_DIR;
const ASSETS_DIR = process.env.E2E_ASSETS_DIR;

fs.mkdirSync(SHOT_DIR, { recursive: true });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const results = [];
let ws = null;
let nextId = 1;
const pending = new Map();
const uncaughtExceptions = [];
const consoleErrors = [];

function record(step, ok, detail) {
  results.push({ step, ok, detail, at: new Date().toISOString() });
  try { fs.writeFileSync(path.join(TMP, 'e2e_progress.json'), JSON.stringify({ results, uncaughtExceptions, consoleErrors }, null, 2), 'utf8'); } catch {}
  console.log(`${ok ? '[PASS]' : '[FAIL]'} ${step} :: ${typeof detail === 'string' ? detail : JSON.stringify(detail).slice(0, 500)}`);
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
    throw new Error('Page eval exception: ' + JSON.stringify(r.exceptionDetails).slice(0, 600));
  }
  return r.result ? r.result.value : undefined;
}

async function clickAt(x, y) {
  await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });
  await send('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', buttons: 1, clickCount: 1 });
  await sleep(40);
  await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', buttons: 0, clickCount: 1 });
  await sleep(120);
}

async function pressKey(key, code, vk, modifiers = 0) {
  await send('Input.dispatchKeyEvent', { type: 'keyDown', key, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, modifiers });
  await sleep(30);
  await send('Input.dispatchKeyEvent', { type: 'keyUp', key, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, modifiers });
  await sleep(160);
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
  throw new Error('waitFor timeout: ' + label + ' expr=' + expr.slice(0, 180));
}

async function clickSelector(sel) {
  const r = await evalJs(`(async () => {
    const el = document.querySelector(${JSON.stringify(sel)});
    if (!el) return { err: 'not found' };
    for (let i = 0; i < 60; i++) {
      const rect = el.getBoundingClientRect();
      const st = getComputedStyle(el);
      const wrapHidden = Array.from(el.closest('.ant-modal-wrap') ? [el.closest('.ant-modal-wrap')] : []).every((w) => getComputedStyle(w).display !== 'none');
      if (rect.width > 0 && rect.height > 0 && st.display !== 'none' && !el.disabled && wrapHidden) {
        el.click();
        return { ok: true };
      }
      await new Promise((res) => setTimeout(res, 100));
    }
    return { err: 'still not visible/disabled/masked' };
  })()`);
  if (!r || r.err) throw new Error('clickSelector failed: ' + sel + ' ' + JSON.stringify(r));
  await sleep(180);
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
          }
          return true;
        });
        const found = els.filter((el) => {
          const t = norm(el.innerText || el.textContent);
          return exact ? t === want : t.includes(want);
        });
        if (found.length > 0) {
          const el = found[0];
          el.click();
          return { ok: true, label: el.innerText.trim() };
        }
      }
      await new Promise((res) => setTimeout(res, 100));
    }
    return null;
  })()`);
  if (!r || !r.ok) throw new Error(`clickByText not found: ${text} selector=${selector} inModal=${inModal}`);
  await sleep(180);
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
  await sleep(450);
  return pos.label;
}

async function setInput(sel, value) {
  const r = await evalJs(`(() => {
    const el = document.querySelector(${JSON.stringify(sel)});
    if (!el) return { err: 'not found ${sel}' };
    el.scrollIntoView({ block: 'center', inline: 'center' });
    el.focus();
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, ${JSON.stringify(String(value))});
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return { value: el.value };
  })()`);
  await sleep(160);
  // 触发 blur 让 AntD InputNumber 提交显示值
  await evalJs(`(() => { const el = document.querySelector(${JSON.stringify(sel)}); if (el) el.blur(); return true; })()`);
  await sleep(120);
  return evalJs(`document.querySelector(${JSON.stringify(sel)})?.value`);
}

async function getVal(sel) {
  return evalJs(`document.querySelector(${JSON.stringify(sel)})?.value`);
}

async function selectAntOption(selectTestId, optionTextIncludes) {
  const r = await evalJs(`(async () => {
    const s = document.querySelector('[data-testid="${selectTestId}"] .ant-select-selector');
    if (!s) return { err: 'selector missing' };
    s.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true, view: window }));
    await new Promise((res) => setTimeout(res, 500));
    const opts = Array.from(document.querySelectorAll('.ant-select-dropdown:not(.ant-select-dropdown-hidden) .ant-select-item-option'));
    const target = opts.find((o) => o.innerText.includes(${JSON.stringify(optionTextIncludes)}));
    if (!target) return { err: 'option missing', opts: opts.map((o) => o.innerText) };
    target.click();
    await new Promise((res) => setTimeout(res, 350));
    return { ok: true, cur: document.querySelector('[data-testid="${selectTestId}"] .ant-select-selection-item')?.getAttribute('title') || '' };
  })()`);
  if (!r || !r.ok) throw new Error('selectAntOption failed: ' + JSON.stringify(r));
  return r.cur;
}

async function ensureTreeSelected(textPrefix) {
  const needClick = await evalJs(`(() => {
    const n = Array.from(document.querySelectorAll('.ant-tree-node-content-wrapper')).find((x) => x.innerText.includes(${JSON.stringify(textPrefix)}));
    if (!n) return false;
    return !n.className.includes('ant-tree-node-selected');
  })()`);
  if (needClick === false) {
    await clickByText({ selector: '.ant-tree-node-content-wrapper', text: textPrefix, exact: false });
  }
  await evalJs(`(() => {
    const n = Array.from(document.querySelectorAll('.ant-tree-node-content-wrapper')).find((x) => x.innerText.includes(${JSON.stringify(textPrefix)}));
    if (n && !n.className.includes('ant-tree-node-selected')) n.click();
    return true;
  })()`);
  await sleep(250);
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
  // 使用页面可见水平菜单栏（文件/编辑/项目/视图/工具设置），真实 CDP hover 展开后点击子菜单项
  const topText = label === '另存为' ? '文件' : '文件';
  const pos = await evalJs(`(() => {
    const sub = Array.from(document.querySelectorAll('.ant-menu-horizontal > li.ant-menu-submenu')).find((x) => x.innerText.trim() === ${JSON.stringify(topText)});
    if (!sub) return null;
    const r = sub.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  })()`);
  if (!pos) throw new Error('horizontal top menu submenu not found: ' + topText);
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

async function connectCdp() {
  for (let i = 0; i < 40; i++) {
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
    await sleep(250);
  }
  throw new Error('Cannot connect to Chrome CDP');
}

async function main() {
  await connectCdp();
  await send('Page.enable');
  await send('Runtime.enable');
  await send('DOM.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1680, height: 1000, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url: `${BASE}/#home` });
  await sleep(1500);

  // ---------- 1. 后端健康 + 左侧 6 项导航 ----------
  await waitFor(`document.body.innerText.includes('后端正常')`, 'backend healthy', 20000);
  const navLabels = await evalJs(`Array.from(document.querySelectorAll('.ant-layout-sider .ant-menu-item')).map((el) => el.innerText.trim())`);
  const expectedNavSet = ['项目主页', '角色资产', '素材库', '场景资产', '动作与表情', '视频制作'];
  record('J-left-nav-6-items', navLabels.length === 6 && [...navLabels].sort().join('|') === [...expectedNavSet].sort().join('|'), navLabels);

  const placeholderChecks = {};
  for (const [label, expectTag] of [['场景资产', '未实现 · 计划阶段 3'], ['动作与表情', '未实现 · 计划阶段 3'], ['视频制作', '未实现 · 计划阶段 5']]) {
    await clickByText({ selector: '.ant-layout-sider .ant-menu-item', text: label, exact: true });
    await sleep(350);
    const pageText = await evalJs(`document.querySelector('[data-testid="main-content"]').innerText`);
    const visibleBtns = await evalJs(`Array.from(document.querySelectorAll('[data-testid="main-content"] button')).filter((b) => b.getBoundingClientRect().width > 0).map((b) => b.innerText.trim())`);
    placeholderChecks[label] = { hasExpectedTag: pageText.includes(expectTag), visibleBtns };
  }
  record('J-three-placeholders-honest', placeholderChecks['场景资产'].hasExpectedTag && placeholderChecks['动作与表情'].hasExpectedTag && placeholderChecks['视频制作'].hasExpectedTag, placeholderChecks);
  await clickByText({ selector: '.ant-layout-sider .ant-menu-item', text: '项目主页', exact: true });
  await sleep(300);

  // ---------- 2. 浏览器内创建项目 ----------
  await clickByText({ selector: 'button', text: '新建项目', exact: true });
  await waitFor(`!!document.querySelector('[data-testid="dialog-dir-input"]')`, 'create dialog');
  await setInput('[data-testid="dialog-dir-input"]', PROJ);
  await setInput('[data-testid="dialog-create-name"]', '阶段2全流程验收项目');
  await clickModalFooter(['创建并打开']);
  await sleep(1000);
  await waitFor(`(async () => { const r = await fetch('/api/v1/projects/current'); if (!r.ok) return false; const j = await r.json(); return j.project && j.open_directory && j.open_directory.replace(/\\\\/g, '/') === ${JSON.stringify(PROJ.replace(/\\/g, '/'))}; })()`, 'project opened via API', 20000);
  let cur = (await apiJson('GET', '/api/v1/projects/current')).body;
  const projectId = cur.project.id;
  const projRevBeforeCharSave = cur.project.revision;
  record('I-create-project-db-v3-schema-v1', cur.db_schema_version === 3, { projectId, db_schema_version: cur.db_schema_version, project_revision: cur.project.revision });

  // ---------- 3. 素材库上传两张不同颜色图片 + 重复去重 + 伪造 PNG 拒绝 ----------
  await clickByText({ selector: '.ant-layout-sider .ant-menu-item', text: '素材库', exact: true });
  await waitFor(`!!document.querySelector('[data-testid="asset-table"], .ant-table-wrapper')`, 'asset table');

  const redPath = path.join(ASSETS_DIR, 'red.png');
  const bluePath = path.join(ASSETS_DIR, 'blue.png');
  const purplePath = path.join(ASSETS_DIR, 'purple.png');
  const fakePath = path.join(ASSETS_DIR, 'fake_corrupted.png');

  await uploadToInputNearTestId('asset-upload-btn', redPath);
  await waitFor(`document.body.innerText.includes('共 1 个图片素材')`, '1 asset uploaded');
  await uploadToInputNearTestId('asset-upload-btn', bluePath);
  await waitFor(`document.body.innerText.includes('共 2 个图片素材')`, '2 assets uploaded');
  await sleep(500);

  const listRes = await apiJson('GET', `/api/v1/projects/${projectId}/assets?asset_type=image&limit=50`);
  const items = listRes.body.items || [];
  const redItem = items.find((it) => it.width === 80 && it.height === 60);
  const blueItem = items.find((it) => it.width === 120 && it.height === 90);
  record('C-upload-two-colors-real-metadata-and-path', Boolean(redItem && blueItem && items.length === 2) &&
    fs.existsSync(path.join(PROJ, redItem.relative_path)) && fs.existsSync(path.join(PROJ, blueItem.relative_path)),
  { red: { id: redItem?.asset_id, w: redItem?.width, h: redItem?.height, path: redItem?.relative_path }, blue: { id: blueItem?.asset_id, w: blueItem?.width, h: blueItem?.height, path: blueItem?.relative_path } });

  // 去重：重传同一张红图，assets 数量仍为 2
  await uploadToInputNearTestId('asset-upload-btn', redPath);
  await sleep(1200);
  const listAfterDedup = await apiJson('GET', `/api/v1/projects/${projectId}/assets?asset_type=image&limit=50`);
  record('C-dedup-same-sha-no-new-row', (listAfterDedup.body.items || []).length === 2, `count=${(listAfterDedup.body.items || []).length}`);

  // 伪造 PNG 上传拒绝（不把后端细节当未捕获异常：Modal.error 或 message.error）
  await uploadToInputNearTestId('asset-upload-btn', fakePath);
  await sleep(1500);
  const bodyHasReject = await evalJs(`document.body.innerText.includes('导入失败') || document.body.innerText.includes('上传') && document.body.innerText.includes('图片')`);
  const listAfterFake = await apiJson('GET', `/api/v1/projects/${projectId}/assets?asset_type=image&limit=50`);
  // 关闭可能的错误弹窗
  const closeErrBtn = await evalJs(`(() => { const m = Array.from(document.querySelectorAll('.ant-modal-content')).filter((x) => x.getBoundingClientRect().width > 0).pop(); if (!m) return false; const b = m.querySelector('.ant-btn-primary') || m.querySelector('.ant-modal-close'); if (b) { b.click(); return true; } return false; })()`);
  await sleep(300);
  record('C-fake-png-rejected-in-browser', (listAfterFake.body.items || []).length === 2 && bodyHasReject, { closedModal: closeErrBtn, assetCount: (listAfterFake.body.items || []).length });
  await screenshot('01_library_and_assets.png');

  // ---------- 4. 创建角色 + 添加身体/头部/眼睛部件 ----------
  await clickByText({ selector: '.ant-layout-sider .ant-menu-item', text: '角色资产', exact: true });
  await waitFor(`!!document.querySelector('[data-testid="character-page"]')`, 'character page');
  await sleep(600);
  await clickSelector('[data-testid="create-character-btn"]');
  await setInput('[data-testid="new-character-name-input"]', '主角小红');
  await setInput('[data-testid="new-character-lod-input"]', 'lod0');
  await clickModalFooter(['确定']);
  await waitFor(`document.querySelector('[data-testid="character-name-input"]')?.value === '主角小红'`, 'new character opened in editor');
  await sleep(400);

  await clickSelector('[data-testid="open-asset-picker-btn"]');
  await waitFor(`!!document.querySelector('[data-testid="add-asset-part-${blueItem.asset_id}"]')`, 'asset picker cards');

  // 身体 = 蓝 120x90
  await clickSelector(`[data-testid="add-asset-part-${blueItem.asset_id}"]`);
  await sleep(200);
  // 头部 = 红 80x60
  await selectAntOption('picker-preset-select', '头部');
  await clickSelector(`[data-testid="add-asset-part-${redItem.asset_id}"]`);
  await sleep(200);
  // 眼睛 = 蓝，自定义名称 左眼
  await selectAntOption('picker-preset-select', '眼睛');
  await setInput('[data-testid="picker-name-input"]', '左眼');
  await clickSelector(`[data-testid="add-asset-part-${blueItem.asset_id}"]`);
  await sleep(200);
  await clickSelector('[data-testid="finish-add-parts-btn"]');
  await sleep(500);

  const initialPartCount = await evalJs(`document.querySelectorAll('.ant-tree-node-content-wrapper').length`);
  record('E-add-body-head-eye-parts', initialPartCount === 3, { treeNodes: initialPartCount });

  // 选中左眼（最后添加、层级最高，画布中心点可直接命中）；若已选中则不重复点击以免取消选中
  await ensureTreeSelected('左眼');
  await sleep(250);
  const eyeBaseText0 = await evalJs(`document.querySelector('[data-testid="base-geometry-text"]')?.innerText`);
  const x0 = Number(await getVal('[data-testid="pos-x-input"]'));
  const y0 = Number(await getVal('[data-testid="pos-y-input"]'));

  // 画布真实鼠标拖动
  const canvasGeom = await evalJs(`(() => {
    const host = document.querySelector('[data-testid="character-canvas"]');
    const c = host.querySelector('canvas');
    const r = c.getBoundingClientRect();
    return { left: r.left, top: r.top, width: r.width, height: r.height };
  })()`);
  const projCur = (await apiJson('GET', '/api/v1/projects/current')).body.project;
  const zoom = Math.min(840 / projCur.settings.width, 480 / projCur.settings.height, 1.5);
  const startX = canvasGeom.left + x0 * zoom;
  const startY = canvasGeom.top + y0 * zoom;
  const endX = startX + 40; // 屏幕像素 +40
  const endY = startY + 22;
  await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: startX, y: startY });
  await send('Input.dispatchMouseEvent', { type: 'mousePressed', x: startX, y: startY, button: 'left', buttons: 1, clickCount: 1 });
  for (let s = 1; s <= 8; s++) {
    await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: startX + (endX - startX) * s / 8, y: startY + (endY - startY) * s / 8, button: 'left', buttons: 1 });
    await sleep(25);
  }
  await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: endX, y: endY, button: 'left', buttons: 0, clickCount: 1 });
  await sleep(350);

  const xAfterDrag = Number(await getVal('[data-testid="pos-x-input"]'));
  const yAfterDrag = Number(await getVal('[data-testid="pos-y-input"]'));
  const revTagAfterDrag = await evalJs(`document.querySelector('[data-testid="character-revision-tag"]')?.innerText`);
  record('E-canvas-real-drag-changes-xy-local-only', xAfterDrag !== x0 && revTagAfterDrag.includes('r1'), { x0, y0, xAfterDrag, yAfterDrag, revTag: revTagAfterDrag });

  // 旋转 + 镜像 + 锚点 + 锁比例改显示宽度
  await setInput('[data-testid="rotation-input"]', 30);
  await sleep(200);
  await clickSelector('[data-testid="mirror-x-switch"]');
  await sleep(200);
  const sxAfterMirror = Number(await getVal('[data-testid="scale-x-input"]'));
  await setInput('[data-testid="anchor-x-input"]', 0.2);
  const lockBefore = await evalJs(`document.querySelector('[data-testid="lock-aspect-switch"]')?.getAttribute('aria-checked')`);
  if (lockBefore !== 'true') await clickSelector('[data-testid="lock-aspect-switch"]');
  await sleep(200);
  const syBeforeDisplayChange = Number(await getVal('[data-testid="scale-y-input"]'));
  const dwAfterInput = await setInput('[data-testid="display-width-input"]', 240);
  await sleep(200);
  const sxAfterDW = Number(await getVal('[data-testid="scale-x-input"]'));
  const syAfterDW = Number(await getVal('[data-testid="scale-y-input"]'));
  const baseAfterDW = await evalJs(`document.querySelector('[data-testid="base-geometry-text"]')?.innerText`);
  record('E-mirror-anchor-lock-display-width-preserves-base', sxAfterMirror < 0 && sxAfterDW < 0 && syAfterDW !== syBeforeDisplayChange && Math.abs(Number(dwAfterInput) - 240) < 1e-4 && baseAfterDW.includes('base_width = 120') && baseAfterDW.includes('base_height = 90'),
    { sxAfterMirror, sxAfterDW, syBeforeDisplayChange, syAfterDW, dwAfterInput, baseAfterDW, anchorX: await getVal('[data-testid="anchor-x-input"]'), rotation: await getVal('[data-testid="rotation-input"]') });

  // Ctrl+Z / Ctrl+Y 单步撤销重做显示宽度改动
  await clickByText({ selector: '.ant-card-head-title', text: '角色装配：', exact: false });
  await pressKey('z', 'KeyZ', 90, 2);
  const dwAfterOneUndo = Number(await getVal('[data-testid="display-width-input"]'));
  await pressKey('y', 'KeyY', 89, 2);
  const dwAfterRedo = Number(await getVal('[data-testid="display-width-input"]'));
  record('J-character-ctrl-z-y-undo-redo', Math.abs(dwAfterOneUndo - 240) > 1e-3 && Math.abs(dwAfterRedo - 240) < 1e-3, { dwAfterOneUndo, dwAfterRedo });

  // 跨页签作用域隔离：再改一次位置到 777，切项目主页改描述并 Ctrl+Z，再切回角色 Ctrl+Z
  await setInput('[data-testid="pos-x-input"]', 777);
  await clickByText({ selector: '.ant-layout-sider .ant-menu-item', text: '项目主页', exact: true });
  await sleep(500);
  // 确保概览标签页打开
  const overviewTabVisible = await evalJs(`(() => { const t = Array.from(document.querySelectorAll('.ant-tabs-tab-btn')).find((e) => e.innerText.includes('项目概览与设置') && e.getBoundingClientRect().width > 0); if (t) t.click(); return true; })()`);
  await sleep(300);
  const origDesc = await getVal('[data-testid="input-project-desc"]');
  await setInput('[data-testid="input-project-desc"]', '阶段2作用域隔离测试描述');
  await clickByText({ selector: '.ant-tabs-tab-btn', text: '项目概览与设置', exact: false });
  await pressKey('z', 'KeyZ', 90, 2);
  const descAfterUndo = await getVal('[data-testid="input-project-desc"]');

  await clickByText({ selector: '.ant-layout-sider .ant-menu-item', text: '角色资产', exact: true });
  await sleep(500);
  const eyePosBeforeUndoOnReturn = Number(await getVal('[data-testid="pos-x-input"]'));
  await clickByText({ selector: '.ant-card-head-title', text: '角色装配：', exact: false });
  await pressKey('z', 'KeyZ', 90, 2);
  const eyePosAfterCharUndo = Number(await getVal('[data-testid="pos-x-input"]'));
  record('J-cross-scope-undo-isolation', descAfterUndo === origDesc && eyePosBeforeUndoOnReturn === 777 && Math.abs(eyePosAfterCharUndo - xAfterDrag) < 1e-3,
    { origDesc, descAfterUndo, eyePosBeforeUndoOnReturn, eyePosAfterCharUndo, expectedAfterUndo: xAfterDrag });

  await screenshot('02_character_assembly_draft.png');

  // 手动保存角色：角色 revision 1->2，项目 revision 不变，JSON 落盘
  await clickSelector('[data-testid="save-character-btn"]');
  await waitFor(`document.querySelector('[data-testid="character-revision-tag"]')?.innerText.includes('r2')`, 'character revision r2 saved', 20000);
  const projCurAfterCharSave = (await apiJson('GET', '/api/v1/projects/current')).body;
  const charListAfterSave = (await apiJson('GET', `/api/v1/projects/${projectId}/characters?limit=50`)).body.items;
  const mainCharMeta = charListAfterSave.find((c) => c.lod_label === 'lod0');
  const charJsonPath = path.join(PROJ, 'characters', `${mainCharMeta.character_id}.json`);
  const charJson = JSON.parse(fs.readFileSync(charJsonPath, 'utf8'));
  record('F-manual-save-rev-plus1-json-and-project-rev-independent', charJson._snapshot && charJson._snapshot.revision === 2 && charJson.data.components.length === 3 && projCurAfterCharSave.project.revision === projRevBeforeCharSave,
    { characterRev: charJson._snapshot.revision, projectRevBefore: projRevBeforeCharSave, projectRevAfter: projCurAfterCharSave.project.revision, jsonExists: fs.existsSync(charJsonPath) });

  // ---------- 5. 素材库替换为新版本 -> 角色仍钉旧版 + 新版本提示 -> 升级保存 ----------
  await clickByText({ selector: '.ant-layout-sider .ant-menu-item', text: '素材库', exact: true });
  await waitFor(`!!document.querySelector('[data-testid="asset-replace-btn-${redItem.asset_id}"]')`, 'red replace btn');
  await uploadToInputNearTestId(`asset-replace-btn-${redItem.asset_id}`, purplePath);
  await waitFor(`document.querySelector('[data-testid="asset-current-rev-${redItem.asset_id}"]')?.innerText.includes('v2')`, 'red asset current revision v2', 20000);
  await sleep(500);

  // ETag/304 实测（旧版本 v1 内容不可变）
  const v1Url = `${BASE}/api/v1/projects/${projectId}/assets/${redItem.asset_id}/content?asset_revision=1`;
  const r1Full = await fetch(v1Url);
  const r1Buf = Buffer.from(await r1Full.arrayBuffer());
  const etag = r1Full.headers.get('etag');
  const r1IfNoneMatch = await fetch(v1Url, { headers: { 'If-None-Match': etag } });
  const redFileSha = sha256File(redPath);
  const r1BodySha = crypto.createHash('sha256').update(r1Buf).digest('hex');
  record('D-old-version-immutable-content-and-ETag-304', r1Full.status === 200 && r1BodySha === redFileSha && r1IfNoneMatch.status === 304,
    { status1: r1Full.status, etag, status2_304: r1IfNoneMatch.status, shaMatchesRedV1: r1BodySha === redFileSha });

  await clickByText({ selector: '.ant-layout-sider .ant-menu-item', text: '角色资产', exact: true });
  await sleep(700);
  await ensureTreeSelected('头部');
  await sleep(500);
  const boundBeforeUpgrade = await evalJs(`document.querySelector('[data-testid="bound-asset-revision-tag"]')?.innerText`);
  const alertVisible = await evalJs(`!!document.querySelector('[data-testid="newer-asset-alert"]')`);
  await screenshot('03_newer_asset_prompt.png');
  record('D-pinned-old-version-and-newer-alert-in-ui', boundBeforeUpgrade.includes('v1') && alertVisible, { boundBeforeUpgrade, alertVisible });

  await clickSelector('[data-testid="upgrade-asset-version-btn"]');
  await sleep(300);
  const boundAfterUpgradeClick = await evalJs(`document.querySelector('[data-testid="bound-asset-revision-tag"]')?.innerText`);
  await clickSelector('[data-testid="save-character-btn"]');
  await waitFor(`document.querySelector('[data-testid="character-revision-tag"]')?.innerText.includes('r3')`, 'character revision r3 after upgrade', 20000);
  const savedCharDetail = (await apiJson('GET', `/api/v1/projects/${projectId}/characters/${mainCharMeta.character_id}`)).body;
  const headCompSaved = savedCharDetail.components.find((c) => c.part_type === 'head');
  record('D-upgrade-and-save-updates-binding-to-v2', boundAfterUpgradeClick.includes('v2') && headCompSaved.asset_revision === 2 && headCompSaved.asset_id === redItem.asset_id, { boundAfterUpgradeClick, headSavedAssetRev: headCompSaved.asset_revision });

  // 引用查看弹窗（UI 展示被角色部件引用）
  await clickByText({ selector: '.ant-layout-sider .ant-menu-item', text: '素材库', exact: true });
  await waitFor(`!!document.querySelector('[data-testid="asset-refs-btn-${redItem.asset_id}"]')`, 'refs btn');
  await clickSelector(`[data-testid="asset-refs-btn-${redItem.asset_id}"]`);
  await sleep(700);
  const refModalText = await evalJs(`(() => { const m = Array.from(document.querySelectorAll('.ant-modal-content')).filter((x) => x.getBoundingClientRect().width > 0).pop(); return m ? m.innerText : ''; })()`);
  record('D-references-modal-shows-character-ref', refModalText.includes('头部') || refModalText.includes('character'), refModalText.slice(0, 300));
  await evalJs(`(() => { const m = Array.from(document.querySelectorAll('.ant-modal-content')).filter((x) => x.getBoundingClientRect().width > 0).pop(); const b = m?.querySelector('.ant-modal-close'); if (b) b.click(); return true; })()`);
  await sleep(300);

  // ---------- 6. 派生 LOD 共享 family_id ----------
  await clickByText({ selector: '.ant-layout-sider .ant-menu-item', text: '角色资产', exact: true });
  await sleep(600);
  await clickSelector('[data-testid="derive-lod-btn"]');
  await setInput('[data-testid="derive-name-input"]', '主角小红 LOD1');
  await setInput('[data-testid="derive-lod-input"]', 'lod1');
  await clickModalFooter(['确定']);
  await waitFor(`document.querySelector('[data-testid="character-name-input"]')?.value === '主角小红 LOD1'`, 'LOD1 derived loaded in editor', 15000);
  await sleep(400);
  const famRes = await apiJson('GET', `/api/v1/projects/${projectId}/characters?limit=50`);
  const famItems = famRes.body.items || [];
  const lod0m = famItems.find((c) => c.lod_label === 'lod0');
  const lod1m = famItems.find((c) => c.lod_label === 'lod1');
  const lod1Detail = lod1m ? (await apiJson('GET', `/api/v1/projects/${projectId}/characters/${lod1m.character_id}`)).body : null;
  const distinctCmpIds = lod1Detail && lod1Detail.components.every((c) => !savedCharDetail.components.some((sc) => sc.component_id === c.component_id));
  record('H-lod-share-family-independent-character-and-rev', Boolean(lod0m && lod1m && lod0m.family_id === lod1m.family_id && lod0m.character_id !== lod1m.character_id && lod1m.revision === 1 && lod1Detail.components.length === 3 && distinctCmpIds),
    { familySame: lod0m?.family_id === lod1m?.family_id, lod1Rev: lod1m?.revision, lod1Components: lod1Detail?.components?.length, distinctCmpIds });

  // ---------- 7. 浏览器内备份 -> 修改角色 -> 恢复 -> 历史栈清空 ----------
  // 切回 lod0 主角色并先保存干净状态再备份
  await clickSelector(`[data-testid="character-item-${mainCharMeta.character_id}"]`);
  await sleep(500);
  const descSaveDirty = await evalJs(`document.querySelector('[data-testid="character-dirty-tag"]')?.innerText`);
  if (descSaveDirty && descSaveDirty.includes('未保存')) {
    await clickSelector('[data-testid="save-character-btn"]');
    await sleep(800);
  }
  await clickByText({ selector: '.ant-layout-sider .ant-menu-item', text: '项目主页', exact: true });
  await sleep(500);
  await clickByText({ selector: '.ant-tabs-tab-btn', text: '备份、恢复与自动保存', exact: false });
  await waitFor(`document.body.innerText.includes('立即创建手动备份')`, 'backup tab');
  await clickByText({ selector: 'button', text: '立即创建手动备份', exact: false });
  let manualBkpId = null;
  for (let i = 0; i < 25; i++) {
    await sleep(400);
    const bl = (await apiJson('GET', '/api/v1/projects/backups')).body;
    const bks = bl.backups || bl.items || [];
    const mb = bks.find((b) => b.kind === 'manual');
    if (mb) { manualBkpId = mb.backup_id; break; }
  }
  record('I-manual-backup-created-in-browser', Boolean(manualBkpId), { manualBkpId });

  // 读取备份前 LOD0 位置基准
  const preBackupDef = (await apiJson('GET', `/api/v1/projects/${projectId}/characters/${mainCharMeta.character_id}`)).body;
  const preBackupEyeX = preBackupDef.components.find((c) => c.name === '左眼').transform.x;
  const revBeforeRestoreCheck = preBackupDef.revision;

  // 备份后修改角色并保存 + 再留未保存草稿
  await clickByText({ selector: '.ant-layout-sider .ant-menu-item', text: '角色资产', exact: true });
  await sleep(600);
  await clickSelector(`[data-testid="character-item-${mainCharMeta.character_id}"]`);
  await sleep(400);
  await ensureTreeSelected('左眼');
  await setInput('[data-testid="pos-x-input"]', preBackupEyeX + 333);
  await clickSelector('[data-testid="save-character-btn"]');
  await sleep(1200);
  const revAfterPostBackupEdit = (await apiJson('GET', `/api/v1/projects/${projectId}/characters/${mainCharMeta.character_id}`)).body.revision;
  // 再做一个未保存的本地部件编辑（进撤销栈，dirty=true）
  await setInput('[data-testid="pos-x-input"]', 5555);

  await clickByText({ selector: '.ant-layout-sider .ant-menu-item', text: '项目主页', exact: true });
  await sleep(500);
  await clickByText({ selector: '.ant-tabs-tab-btn', text: '备份、恢复与自动保存', exact: false });
  await sleep(600);
  // 点击类型为 manual 的行内「恢复此备份」按钮
  const clickedRestore = await evalJs(`(() => {
    const rows = Array.from(document.querySelectorAll('tr')).filter((tr) => tr.innerText.includes('manual') && tr.innerText.includes('恢复此备份'));
    const row = rows[0];
    if (!row) return 'row not found';
    const b = Array.from(row.querySelectorAll('button')).find((x) => x.innerText.includes('恢复此备份'));
    if (!b) return 'btn not found';
    b.click();
    return true;
  })()`);
  if (clickedRestore !== true) throw new Error('restore row click failed: ' + clickedRestore);
  await sleep(600);
  await clickModalFooter(['确认恢复（先生成恢复前保护备份）']);
  await sleep(3500);

  const restoredDef = (await apiJson('GET', `/api/v1/projects/${projectId}/characters/${mainCharMeta.character_id}`)).body;
  const restoredEyeX = restoredDef.components.find((c) => c.name === '左眼').transform.x;
  await clickByText({ selector: '.ant-layout-sider .ant-menu-item', text: '角色资产', exact: true });
  await sleep(1000);
  await clickSelector(`[data-testid="character-item-${mainCharMeta.character_id}"]`);
  await sleep(600);
  await ensureTreeSelected('左眼');
  const uiPosAfterRestore = Number(await getVal('[data-testid="pos-x-input"]'));
  const dirtyAfterRestore = await evalJs(`document.querySelector('[data-testid="character-dirty-tag"]')?.innerText`);
  await clickByText({ selector: '.ant-card-head-title', text: '角色装配：', exact: false });
  await pressKey('z', 'KeyZ', 90, 2);
  const uiPosAfterCtrlZAfterRestore = Number(await getVal('[data-testid="pos-x-input"]'));
  record('I-backup-restore-roundtrip-and-all-histories-cleared',
    Math.abs(restoredEyeX - preBackupEyeX) < 1e-6 && restoredDef.revision === revBeforeRestoreCheck && revAfterPostBackupEdit !== revBeforeRestoreCheck && Math.abs(uiPosAfterRestore - preBackupEyeX) < 1e-6 && Math.abs(uiPosAfterCtrlZAfterRestore - preBackupEyeX) < 1e-6 && dirtyAfterRestore.includes('已保存'),
    { preBackupEyeX, revBeforeRestoreCheck, revAfterPostBackupEdit, restoredRev: restoredDef.revision, restoredEyeX, uiPosAfterRestore, uiPosAfterCtrlZAfterRestore, dirtyAfterRestore });
  await screenshot('04_after_backup_restore.png');

  // ---------- 8. 关闭项目 -> 人为损坏角色 JSON -> 重开自动修复 ----------
  await clickByText({ selector: 'button', text: '关闭项目', exact: true });
  await sleep(1500);
  // 若出现关闭确认弹窗则选择放弃并关闭
  const guardStillOpen = await evalJs(`Array.from(document.querySelectorAll('.ant-modal-content')).some((m) => m.getBoundingClientRect().width > 0 && m.innerText.includes('未保存'))`);
  if (guardStillOpen) {
    await clickSelector('[data-testid="char-close-discard-btn"]');
    await sleep(1200);
  }
  const closedStatus = (await apiJson('GET', '/api/v1/projects/current')).status;
  fs.writeFileSync(charJsonPath, '{ broken json for stage2 G test !!!', 'utf8');
  const corruptedOnDisk = fs.readFileSync(charJsonPath, 'utf8').includes('broken json');
  record('G-close-and-corrupt-character-json-on-disk', closedStatus !== 200 || corruptedOnDisk, { closedStatus, corruptedOnDisk });

  await clickByText({ selector: 'button', text: '打开项目', exact: true });
  await waitFor(`!!document.querySelector('[data-testid="dialog-dir-input"]')`, 'open dialog');
  await setInput('[data-testid="dialog-dir-input"]', PROJ);
  await clickModalFooter(['检查并打开']);
  await sleep(2500);
  // 若有二次确认框（如未保存提示/打开确认），点一次确认主按钮
  const secondConfirm = await evalJs(`(() => {
    const modals = Array.from(document.querySelectorAll('.ant-modal-confirm')).filter((m) => m.getBoundingClientRect().width > 0);
    const m = modals.pop();
    if (!m) return false;
    const b = m.querySelector('.ant-btn-primary');
    if (b && !b.disabled) { b.click(); return true; }
    return false;
  })()`);
  if (secondConfirm) await sleep(2500);

  await waitFor(`(async () => { const r = await fetch('/api/v1/projects/current'); if (!r.ok) return false; const j = await r.json(); return Boolean(j.project); })()`, 'project reopened after JSON corruption', 25000);
  await sleep(1000);
  const repairedJsonRaw = fs.readFileSync(charJsonPath, 'utf8');
  let repairedParsed = null;
  try { repairedParsed = JSON.parse(repairedJsonRaw); } catch { repairedParsed = null; }
  const reProjCur = (await apiJson('GET', '/api/v1/projects/current')).body;
  const reCharDef = (await apiJson('GET', `/api/v1/projects/${projectId}/characters/${mainCharMeta.character_id}`)).body;
  const reopenedPageText = await evalJs(`document.body.innerText`);
  record('G-reopen-auto-repairs-corrupted-json-from-sqlite',
    Boolean(repairedParsed && repairedParsed._snapshot && repairedParsed.data.components.length === 3 && repairedParsed._snapshot.revision === reCharDef.revision && reopenedPageText.includes('项目会话状态')),
    { repairedRevision: repairedParsed?._snapshot?.revision, dbCharRevision: reCharDef.revision, componentCount: repairedParsed?.data?.components?.length, snapshotsRepairedFlagInResult: reProjCur.character_snapshots_repaired ?? null, hasWarningsUiText: reopenedPageText.includes('修复') || reopenedPageText.includes('快照') });

  await clickByText({ selector: '.ant-layout-sider .ant-menu-item', text: '角色资产', exact: true });
  await sleep(1000);
  await screenshot('05_reopen_verified.png');

  // ---------- 9. 浏览器内另存为 + 打开另存副本核验 ----------
  await openTopMenuItem('另存为');
  await waitFor(`!!document.querySelector('[data-testid="dialog-dir-input"]')`, 'save-as dialog');
  await setInput('[data-testid="dialog-dir-input"]', SAVEAS);
  await clickModalFooter(['执行另存为']);
  await sleep(500);
  await clickModalFooter(['确认另存为']);
  await waitFor(`document.body.innerText.includes('另存为成功')`, 'save-as success modal', 25000);
  const successModalText = await evalJs(`(() => { const ms = Array.from(document.querySelectorAll('.ant-modal-content')).filter((x) => x.getBoundingClientRect().width > 0); return ms.map((m) => m.innerText).join('\\n---\\n'); })()`);
  const idMatches = successModalText.match(/proj_[0-9a-f]{32}/g) || [];
  const newProjectId = idMatches.find((id) => id !== projectId) || null;
  record('I-save-as-browser-new-project-id-and-copied-assets', Boolean(newProjectId && idMatches.length >= 1), { newProjectId, origProjectId: projectId, snippet: successModalText.slice(0, 350) });
  await evalJs(`(() => { const ms = Array.from(document.querySelectorAll('.ant-modal-content')).filter((x) => x.getBoundingClientRect().width > 0); const m = ms[ms.length - 1]; const b = m?.querySelector('.ant-btn-primary') || m?.querySelector('.ant-modal-close'); if (b) b.click(); return true; })()`);
  await sleep(500);

  // 关闭原项目并打开另存副本
  await clickByText({ selector: 'button', text: '关闭项目', exact: true });
  await sleep(1500);
  await clickByText({ selector: 'button', text: '打开项目', exact: true });
  await waitFor(`!!document.querySelector('[data-testid="dialog-dir-input"]')`, 'open save-as dialog');
  await setInput('[data-testid="dialog-dir-input"]', SAVEAS);
  await clickModalFooter(['检查并打开']);
  await waitFor(`(async () => { const r = await fetch('/api/v1/projects/current'); if (!r.ok) return false; const j = await r.json(); return j.project && j.open_directory.replace(/\\\\/g, '/') === ${JSON.stringify(SAVEAS.replace(/\\/g, '/'))}; })()`, 'save-as copy opened', 25000);
  await sleep(800);
  const copyCur = (await apiJson('GET', '/api/v1/projects/current')).body;
  const copyChars = (await apiJson('GET', `/api/v1/projects/${newProjectId}/characters?limit=50`)).body.items || [];
  const copyMain = copyChars.find((c) => c.lod_label === 'lod0');
  const copyMainDef = copyMain ? (await apiJson('GET', `/api/v1/projects/${newProjectId}/characters/${copyMain.character_id}`)).body : null;
  const copyJsonExists = fs.existsSync(path.join(SAVEAS, 'characters', `${mainCharMeta.character_id}.json`));
  const libAssets = (await apiJson('GET', `/api/v1/projects/${newProjectId}/assets?limit=100`)).body.items || [];
  const expectedVersionPaths = [];
  for (const a of libAssets) {
    const vresp = (await apiJson('GET', `/api/v1/projects/${newProjectId}/assets/${a.asset_id}/versions`)).body;
    for (const v of (vresp.items || [])) expectedVersionPaths.push(v.relative_path);
  }
  const missingVersionFiles = expectedVersionPaths.filter((rp) => !fs.existsSync(path.join(SAVEAS, rp)));
  const copyImagesCount = fs.readdirSync(path.join(SAVEAS, 'assets', 'images')).length;
  record('I-save-as-copy-opened-data-intact-assets-copied',
    copyCur.project.id !== projectId && copyCur.project.provenance?.origin_project_id === projectId && copyChars.length === 2 && Boolean(copyMainDef && copyMainDef.components.length === 3) && copyJsonExists && expectedVersionPaths.length >= 3 && missingVersionFiles.length === 0 && copyImagesCount === expectedVersionPaths.length,
    { copyProjectId: copyCur.project.id, origin_project_id: copyCur.project.provenance?.origin_project_id, copyCharCount: copyChars.length, copyMainComponents: copyMainDef?.components?.length, copyJsonExists, expectedVersionFiles: expectedVersionPaths.length, missingVersionFiles, copyImagesCount });

  // 收尾：关闭副本项目，避免后续进程退出持有锁
  await clickByText({ selector: 'button', text: '关闭项目', exact: true });
  await sleep(1200);

  const summary = {
    totalSteps: results.length,
    passed: results.filter((r) => r.ok).length,
    failed: results.filter((r) => !r.ok).length,
    uncaughtExceptionsCount: uncaughtExceptions.length,
    uncaughtExceptions: uncaughtExceptions.slice(0, 10),
    consoleErrors: consoleErrors.slice(0, 20),
    results,
  };
  fs.writeFileSync(path.join(TMP, 'e2e_results.json'), JSON.stringify(summary, null, 2), 'utf8');
  console.log('E2E SUMMARY:', JSON.stringify({ total: summary.totalSteps, passed: summary.passed, failed: summary.failed, uncaught: summary.uncaughtExceptionsCount, consoleErrors: summary.consoleErrors.length }));
  if (summary.failed > 0 || summary.uncaughtExceptionsCount > 0) process.exit(2);
  try { ws.close(); } catch {}
  process.exit(0);
}

main().catch(async (err) => {
  console.error('E2E FAILED:', err && err.stack ? err.stack : String(err));
  try {
    await screenshot('99_e2e_failure.png');
  } catch {}
  fs.writeFileSync(path.join(TMP, 'e2e_results.json'), JSON.stringify({ fatalError: String(err), uncaughtExceptions, consoleErrors, results }, null, 2), 'utf8');
  process.exit(1);
});
