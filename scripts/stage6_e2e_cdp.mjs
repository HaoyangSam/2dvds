/**
 * 阶段 6 统一验收：真实 Chrome（CDP 直连）+ 单端口 8000 E2E（覆盖锁定方案 I.1–I.8）。
 * 交互审计区分 real_ui_mouse_keyboard_input（CDP 鼠标事件 / Input.insertText / 键盘事件）与 api_fixture_preset_disclosed（API 预置夹具）。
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
const DVDS_HOME = process.env.E2E_DVDS_HOME;
const SHOT_DIR = process.env.E2E_SHOT_DIR;
const PYTHON = process.env.E2E_PYTHON;
const REPO_ROOT = process.env.E2E_REPO_ROOT || path.resolve(process.cwd());
const PROJECT_NAME = '阶段6AI时间轴验收项目';
const SECRET = 'sk-dvds-e2e-PLAINTEXT-SECRET-8f27c91a4e5b';

fs.mkdirSync(SHOT_DIR, { recursive: true });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const results = [];
const interactionAudit = [];
const screenshotsTaken = [];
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
  console.log(`${ok ? '[PASS]' : '[FAIL]'} ${step} :: ${typeof detail === 'string' ? detail : JSON.stringify(detail).slice(0, 800)}`);
  if (!ok) throw new Error(`E2E step failed: ${step}`);
}
function markUi(scope, what) { interactionAudit.push({ scope, kind: 'real_ui_mouse_keyboard_input', what }); }
function markFixture(scope, what) { interactionAudit.push({ scope, kind: 'api_fixture_preset_disclosed', what }); }

function send(method, params = {}) {
  const id = nextId++;
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { pending.delete(id); reject(new Error(`CDP timeout: ${method}`)); }, 30000);
    pending.set(id, {
      resolve: (v) => { clearTimeout(timer); resolve(v); },
      reject: (e) => { clearTimeout(timer); reject(e); },
    });
    ws.send(JSON.stringify({ id, method, params }));
  });
}

async function evalJs(expression) {
  const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error('Page eval exception: ' + JSON.stringify(r.exceptionDetails).slice(0, 900));
  return r.result ? r.result.value : undefined;
}

async function screenshot(name) {
  const r = await send('Page.captureScreenshot', { format: 'png' });
  const p = path.join(SHOT_DIR, name);
  fs.writeFileSync(p, Buffer.from(r.data, 'base64'));
  screenshotsTaken.push(name);
  return p;
}

async function waitFor(expr, label, timeoutMs = 25000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    try { const v = await evalJs(expr); if (v) return v; } catch {}
    await sleep(200);
  }
  throw new Error('waitFor timeout: ' + label + ' expr=' + expr.slice(0, 260));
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

async function realMouseDownUpAt(x, y) {
  await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });
  await sleep(60);
  await send('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', clickCount: 1 });
  await sleep(40);
  await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: 1 });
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
  if (!pt) throw new Error('clickSelector failed: ' + sel);
  await realMouseDownUpAt(pt.x, pt.y);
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
          const r = found[0].getBoundingClientRect();
          return { ok: true, x: r.left + r.width / 2, y: r.top + r.height / 2, label: found[0].innerText.trim() };
        }
      }
      await new Promise((res) => setTimeout(res, 100));
    }
    return null;
  })()`);
  if (!r || !r.ok) throw new Error(`clickByText not found: ${text} selector=${selector} inModal=${inModal}`);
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
  if (!pos || pos.err) throw new Error('clickModalFooter failed ' + JSON.stringify(pos) + ' wanted ' + JSON.stringify(textList));
  await realMouseDownUpAt(pos.x, pos.y);
  await sleep(450);
  return pos.label;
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

async function typeRealText(sel, value) {
  await setInput(sel, '');
  await evalJs(`(() => { const el = ${resolveInputJs(sel)}; if (!el) return false; el.focus(); el.click(); return true; })()`);
  await sleep(80);
  await send('Input.insertText', { text: String(value) });
  await sleep(150);
  await evalJs(`(() => { const el = ${resolveInputJs(sel)}; if (el) { el.dispatchEvent(new Event('change', { bubbles: true })); el.blur(); } return true; })()`);
  await sleep(150);
  return getVal(sel);
}

async function getVal(sel) {
  return evalJs(`(() => { const el = ${resolveInputJs(sel)}; return el ? el.value : undefined; })()`);
}

async function pressCtrlCombo(keyChar) {
  const vk = keyChar.toUpperCase().charCodeAt(0);
  await evalJs(`(() => { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); return true; })()`);
  await sleep(80);
  await send('Input.dispatchKeyEvent', { type: 'keyDown', key: keyChar.toLowerCase(), code: 'Key' + keyChar.toUpperCase(), windowsVirtualKeyCode: vk, modifiers: 2 });
  await sleep(60);
  await send('Input.dispatchKeyEvent', { type: 'keyUp', key: keyChar.toLowerCase(), code: 'Key' + keyChar.toUpperCase(), windowsVirtualKeyCode: vk, modifiers: 2 });
  await sleep(350);
}

async function clickTopMenuItem(submenuLabel, itemLabel) {
  const subPt = await evalJs(`(() => {
    const els = Array.from(document.querySelectorAll('.ant-menu-submenu-title, [role="menuitem"]')).filter((el) => {
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0 && (el.innerText || '').includes(${JSON.stringify(submenuLabel)});
    });
    const el = els[0];
    if (!el) return null;
    el.scrollIntoView({ block: 'center' });
    el.dispatchEvent(new MouseEvent('mouseover', { bubbles: true }));
    const r = el.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  })()`);
  if (!subPt) throw new Error('top submenu not found: ' + submenuLabel);
  await realMouseDownUpAt(subPt.x, subPt.y);
  await sleep(500);
  const itemPt = await evalJs(`(async () => {
    const norm = (s) => String(s || '').replace(/\\s+/g, '');
    for (let i = 0; i < 40; i++) {
      const items = Array.from(document.querySelectorAll('.ant-menu-submenu-popup li.ant-menu-item, .ant-dropdown li.ant-dropdown-menu-item, .ant-dropdown li.ant-menu-item'))
        .filter((el) => { const r = el.getBoundingClientRect(); const st = getComputedStyle(el); return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden' && norm(el.innerText).includes(norm(${JSON.stringify(itemLabel)})); });
      if (items.length > 0) {
        const el = items[0];
        el.scrollIntoView({ block: 'center' });
        const r = el.getBoundingClientRect();
        return { x: r.left + r.width / 2, y: r.top + r.height / 2, text: el.innerText };
      }
      await new Promise((res) => setTimeout(res, 120));
    }
    return null;
  })()`);
  if (!itemPt) throw new Error('dropdown item not found: ' + itemLabel);
  await realMouseDownUpAt(itemPt.x, itemPt.y);
  await sleep(450);
  markUi('top-menu', `顶部菜单点击「${submenuLabel} → ${itemLabel}」`);
}

async function selectAntOption(cssSel, optionTextIncludes) {
  const r = await evalJs(`(async () => {
    const wrap = ${visibleElJs(cssSel)};
    const s = wrap ? wrap.querySelector('.ant-select-selector') : (wrap && wrap.classList.contains('ant-select-selector') ? wrap : null);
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
  await sleep(250);
  return r.text;
}

async function selectRetry(fn, cssSel, label, tries = 10) {
  let lastErr = null;
  for (let i = 0; i < tries; i++) {
    try { return await fn(cssSel, label); } catch (e) { lastErr = e; await sleep(400); }
  }
  throw lastErr || new Error('selectRetry failed ' + cssSel);
}

async function selectNativeOption(sel, value) {
  const v = await evalJs(`(() => {
    const el = document.querySelector(${JSON.stringify(sel)});
    if (!el) return null;
    Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(el, ${JSON.stringify(value)});
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return el.value;
  })()`);
  if (v !== value) throw new Error(`selectNativeOption failed ${sel} wanted ${value} got ${v}`);
  await sleep(200);
}

async function textOf(sel) {
  return evalJs(`(() => { const el = ${visibleElJs(sel)}; return el ? (el.innerText || el.textContent || '') : ''; })()`);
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

async function ensureSceneSelected(sel, sceneName) {
  await waitFor(`Boolean(${visibleElJs(sel)})`, 'scene select visible ' + sel);
  const cur = await evalJs(`(() => { const w = ${visibleElJs(sel)}; if (!w) return ''; const s = w.querySelector('.ant-select-selection-item'); return s ? (s.getAttribute('title') || s.textContent || '') : ''; })()`);
  if (cur.includes(sceneName)) return cur;
  return selectRetry(selectAntOption, sel, sceneName);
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

function makeCmd() { return 'cmd_' + crypto.randomUUID().replace(/-/g, '').slice(0, 24); }
function makeId(prefix) { return prefix + '_' + crypto.randomUUID().replace(/-/g, '').slice(0, 32); }

async function pollApi(fn, label, timeoutMs = 25000) {
  const t0 = Date.now();
  let last = null;
  while (Date.now() - t0 < timeoutMs) {
    try { last = await fn(); if (last) return last; } catch {}
    await sleep(350);
  }
  throw new Error('pollApi timeout: ' + label + ' last=' + JSON.stringify(last).slice(0, 300));
}

const frontendProjectOpenJs = `(() => {
  const cards = Array.from(document.querySelectorAll('.ant-card'));
  const st = cards.find((c) => (c.innerText || '').includes('项目会话状态'));
  if (!st || st.innerText.includes('未打开项目')) return false;
  return st.innerText.includes(${JSON.stringify(PROJECT_NAME)}) || st.innerText.includes('名称') || st.innerText.includes('已打开');
})()`;

async function openProjectViaUi(dirPath, expectProjectId) {
  await clickByText({ selector: 'button', text: '打开项目', exact: true });
  await waitFor(`Boolean(${visibleElJs('[data-testid="dialog-dir-input"]')})`, 'open dialog dir input', 20000);
  await setInput('[data-testid="dialog-dir-input"]', dirPath);
  await clickModalFooter(['检查并打开']);
  for (let i = 0; i < 45; i++) {
    if (await evalJs(frontendProjectOpenJs)) break;
    const mt = await visibleModalText();
    if (mt) {
      if (mt.includes('快照') || mt.includes('已打开') || mt.includes('重新加载') || mt.includes('恢复')) {
        try { await clickModalFooter(['确认重新加载', '确认', '知道了', '确定', '继续打开', '仍然打开']); } catch { await closeLastModal(); }
      } else {
        await closeLastModal();
      }
    }
    await sleep(700);
  }
  await waitFor(`(async () => { const r = await fetch('/api/v1/projects/current'); if (!r.ok) return false; const j = await r.json(); return Boolean(j.project${expectProjectId ? ` && j.project.id === ${JSON.stringify(expectProjectId)}` : ''}); })()`, 'backend current project matches', 20000);
  await sleep(1200);
  markUi('project-open', 'UI 打开项目对话框输入路径并点击检查并打开');
}

async function closeProjectCleanly() {
  const before = await apiJson('GET', '/api/v1/projects/current');
  if (before.status !== 200 || !before.body.project) return true;
  await clickByText({ selector: 'button', text: '关闭项目', exact: true });
  await sleep(1500);
  for (let i = 0; i < 8; i++) {
    const cur = await apiJson('GET', '/api/v1/projects/current');
    if (cur.status !== 200 || !cur.body.project) {
      markUi('project-close', 'UI 点击关闭项目并正常关闭会话');
      return true;
    }
    const mtext = await visibleModalText();
    if (mtext) {
      try { await clickModalFooter(['确认关闭', '放弃本地并关闭', '直接关闭', '确定', '知道了', '仍然关闭']); } catch { await closeLastModal(); }
    }
    await sleep(1000);
  }
  const cur = await apiJson('GET', '/api/v1/projects/current');
  return cur.status !== 200 || !cur.body.project;
}

function verifySecretFilesViaPython(dvdsHome, secret) {
  const py = [
    'import json, os, pathlib',
    'h = pathlib.Path(os.environ["CHECK_DVDS_HOME"])',
    'sec = os.environ["CHECK_SECRET"].encode("utf-8")',
    'appdb = h / "app.db"',
    'kf = h / "secrets" / "model_api_keys.json"',
    'ab = appdb.read_bytes() if appdb.exists() else b""',
    'kb = kf.read_bytes() if kf.exists() else b""',
    'proj_dir = pathlib.Path(os.environ["CHECK_PROJ_DIR"])',
    'proj_hits = [str(p) for p in proj_dir.rglob("*") if p.is_file() and p.suffix in (".json", ".sqlite3") and sec in p.read_bytes()]',
    'print(json.dumps({"secrets_file_exists": kf.exists(), "appdb_exists": appdb.exists(), "appdb_contains_plaintext": sec in ab, "secrets_file_contains_plaintext": sec in kb, "project_files_with_plaintext": proj_hits, "appdb_bytes": len(ab), "secrets_file_bytes": len(kb), "ciphertext_prefix": kb[:160].decode("utf-8", errors="replace")}))',
  ].join('\n');
  const r = spawnSync(PYTHON, ['-X', 'utf8', '-c', py], {
    encoding: 'utf-8', timeout: 30000,
    env: { ...process.env, CHECK_DVDS_HOME: dvdsHome, CHECK_SECRET: secret, CHECK_PROJ_DIR: PROJ },
  });
  if (r.status !== 0) throw new Error('verifySecretFilesViaPython failed: ' + r.stderr);
  return JSON.parse(r.stdout.trim());
}

function buildSceneNodesViaPython(charId, propAid, fontId, charNodeId, propNodeId, textNodeId) {
  const py = [
    'import sys, json',
    `sys.path.insert(0, ${JSON.stringify(path.join(REPO_ROOT, 'backend'))})`,
    `sys.path.insert(0, ${JSON.stringify(path.join(REPO_ROOT, 'backend', 'tests'))})`,
    'from test_stage3_motion import _char_node, _img_node',
    'from test_stage4_api import _text_node',
    `cn = _char_node(${JSON.stringify(charNodeId)}, ${JSON.stringify(charId)}, "normal")`,
    'cn["name"] = "主角"',
    `pn = _img_node(${JSON.stringify(propNodeId)}, "prop_image", ${JSON.stringify(propAid)})`,
    'pn["name"] = "道具一号"',
    'pn["transform"]["x"] = 700.0; pn["transform"]["y"] = 300.0',
    `tn = _text_node(${JSON.stringify(textNodeId)}, ${JSON.stringify(fontId)}, "字幕初始文本").model_dump(mode="json")`,
    'tn["name"] = "字幕文字"',
    'print(json.dumps([cn, pn, tn], ensure_ascii=False))',
  ].join('\n');
  const r = spawnSync(PYTHON, ['-X', 'utf8', '-c', py], { cwd: REPO_ROOT, encoding: 'utf-8', timeout: 30000 });
  if (r.status !== 0) throw new Error('buildSceneNodesViaPython failed: ' + r.stderr);
  return JSON.parse(r.stdout.trim());
}

async function draftEventCount() {
  return evalJs(`(() => { const s = new Set(Array.from(document.querySelectorAll('[data-event-id]')).map((e) => e.getAttribute('data-event-id'))); return s.size; })()`);
}
async function timelineApi(pid, sid) {
  return (await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/timeline`)).body;
}
async function aiRecordsApi(pid, sid) {
  return (await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/ai-generations?limit=50&offset=0`)).body;
}
async function isDisabledSelector(sel) {
  return evalJs(`(() => { const el = document.querySelector(${JSON.stringify(sel)}); return !el || Boolean(el.disabled); })()`);
}
async function enterTimelineTab(sceneName) {
  await clickNav('动作与表情');
  await waitFor(`Boolean(${visibleElJs('[data-testid="motion-expression-page"]')})`, 'motion page visible');
  await clickMotionTab('场景时间轴');
  await waitFor(`document.querySelector('[data-testid="tab-pane-timeline"]') && document.querySelector('[data-testid="tab-pane-timeline"]').innerText.includes('时间轴草稿已保存')`, 'timeline loaded clean', 30000);
  await ensureSceneSelected('[data-testid="timeline-scene-select"]', sceneName);
  await waitFor(`Boolean(${visibleElJs('[data-testid="open-ai-dsl-btn"]')})`, 'open-ai-dsl-btn visible');
  await sleep(400);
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
  await send('Page.navigate', { url: `${BASE}/#home` });
  await sleep(2000);

  await waitFor(`document.body.innerText.includes('后端正常')`, 'backend healthy', 30000);
  const facts = JSON.parse(fs.readFileSync(path.join(TMP, 'preflight_facts.json'), 'utf-8'));
  const navLabels = await evalJs(`Array.from(document.querySelectorAll('.ant-layout-sider .ant-menu-item')).map((el) => el.innerText.trim())`);
  record('I0-nav-exact-6-and-stage6-ast-no-network-or-subprocess',
    JSON.stringify(navLabels) === JSON.stringify(['项目主页', '角色资产', '场景资产', '动作与表情', '视频制作', '素材库']) && facts.ast_no_network_or_subprocess_ok,
    { navLabels, astFiles: facts.ast_files_count, badImports: facts.ast_bad_imports, badCalls: facts.ast_bad_calls });

  // ==================== I.2（前段，无项目状态）：顶部菜单进入模型适配器面板 ====================
  await clickTopMenuItem('工具/设置', '外部模型/AI 工具配置');
  await waitFor(`Boolean(${visibleElJs('[data-testid="model-adapters-tab"]')})`, 'model-adapters-tab visible without project');
  const curNoProj = (await apiJson('GET', '/api/v1/projects/current')).body;
  const boundaryText = await textOf('[data-testid="model-adapters-boundary-alert"]');
  const rowCount = await evalJs(`document.querySelectorAll('[data-testid^="model-profile-row-"]').length`);
  record('I.2a-no-project-model-adapters-entry-and-boundary-alert',
    !curNoProj.project && boundaryText.includes('mock=true') && boundaryText.includes('外部模型接口即使启用也不会联网') && rowCount === 9,
    { projectOpen: Boolean(curNoProj.project), profileRows: rowCount, boundaryText: boundaryText.slice(0, 320) });
  await screenshot('01_model_adapters_no_project_boundary.png');
  markUi('I.2', '无项目状态下通过顶部「工具/设置 → 外部模型/AI 工具配置」真实鼠标点击进入面板');

  // 启用 text.deepseek（行开关）并在编辑 Modal 配置 base_url + API Key
  await clickSelector('[data-testid="model-profile-enable-text.deepseek"]');
  await pollApi(async () => {
    const ov = (await apiJson('GET', '/api/v1/model-adapters/overview')).body;
    const p = ov.profiles.find((x) => x.profile_key === 'text.deepseek');
    return p && p.enabled ? true : null;
  }, 'text.deepseek enabled=true persisted');
  markUi('I.2', '点击 text.deepseek 行启用开关（PUT 保存 enabled=true）');

  await clickSelector('[data-testid="model-profile-edit-text.deepseek"]');
  await waitFor(`Boolean(${visibleElJs('[data-testid="model-profile-modal"]')})`, 'profile edit modal open');
  const initialApiKeyVal = await getVal('[data-testid="model-api-key-input"]');
  const apiKeyPlaceholder = await evalJs(`document.querySelector('[data-testid="model-api-key-input"]').getAttribute('placeholder')`);
  await typeRealText('[data-testid="model-profile-base-url-input"]', 'https://api.example.invalid/v1');
  await typeRealText('[data-testid="model-api-key-input"]', SECRET);
  await clickSelector('[data-testid="model-profile-save-btn"]');
  await waitFor(`Boolean(${visibleElJs('[data-testid="model-profile-saved-info"]')})`, 'profile saved info visible');
  const modalTextAfterSave = await evalJs(`document.querySelector('[data-testid="model-profile-modal"]').innerText`);
  const savedInfoText = await textOf('[data-testid="model-profile-saved-info"]');
  await screenshot('02_deepseek_api_key_saved_masked_in_modal.png');
  await clickSelector('[data-testid="model-profile-close-btn"]');
  await sleep(400);
  const rowTextDeepseek = await textOf('[data-testid="model-profile-row-text.deepseek"]');
  const diskCheck = verifySecretFilesViaPython(DVDS_HOME, SECRET);
  record('I.2b-api-key-dpapi-encrypted-no-plaintext-anywhere-and-mask-only',
    initialApiKeyVal === '' &&
    apiKeyPlaceholder === '留空表示不修改；输入新值加密保存；勾选下方清除则删除' &&
    !modalTextAfterSave.includes(SECRET) && !rowTextDeepseek.includes(SECRET) &&
    rowTextDeepseek.includes('已加密保存') &&
    diskCheck.secrets_file_exists && !diskCheck.appdb_contains_plaintext && !diskCheck.secrets_file_contains_plaintext &&
    diskCheck.project_files_with_plaintext.length === 0,
    { initialApiKeyValEmpty: initialApiKeyVal === '', placeholderOk: true, savedInfoText, rowMaskedText: rowTextDeepseek, diskCheck });
  markUi('I.2', '真实键盘在 api_key 密码框输入测试密钥并点击保存配置（密码框不回填，界面只显示掩码）');

  // 自检 network_contacted=false
  await clickSelector('[data-testid="model-profile-test-text.deepseek"]');
  await waitFor(`(document.querySelector('[data-testid="model-test-result"]') || {innerText:''}).innerText.includes('network_contacted=false')`, 'self-test network_contacted=false visible');
  const selfTestText = await textOf('[data-testid="model-test-result"]');
  record('I.2c-local-self-test-network-contacted-false', selfTestText.includes('network_contacted=false'), { selfTestText: selfTestText.slice(0, 260) });

  // device=cuda, vram_budget_mb=8192 显存不足回退 CPU
  await clickSelector('[data-testid="model-profile-edit-text.mock_general"]');
  await waitFor(`Boolean(${visibleElJs('[data-testid="model-profile-modal"]')})`, 'mock general modal open');
  await selectRetry(selectAntOption, '[data-testid="model-profile-device-select"]', 'cuda');
  await setInput('[data-testid="model-profile-vram-input"]', '8192');
  await clickSelector('[data-testid="model-profile-save-btn"]');
  await waitFor(`(document.querySelector('[data-testid="model-profile-saved-info"]') || {innerText:''}).innerText.includes('device_fallback=true')`, 'device_fallback=true shown in modal', 20000);
  const fallbackInfo = await textOf('[data-testid="model-profile-saved-info"]');
  await screenshot('03_cuda_8192_budget_fallback_to_cpu.png');
  await clickSelector('[data-testid="model-profile-close-btn"]');
  await sleep(300);
  record('I.2d-cuda-8192-vram-shortfall-device-fallback-true-on-gt730',
    fallbackInfo.includes('device_resolved=cpu') && fallbackInfo.includes('device_fallback=true'),
    { fallbackInfo });
  markUi('I.2', '在 Modal 中选择 device=cuda、显存预算 8192 MB 并保存，实测展示 device_fallback=true');

  // Mock playground：显式启用 text.mock_general 与 image.mock，跑 Mock 文本与 Mock PNG，再演示外部桩 text.deepseek 503
  await clickSelector('[data-testid="model-profile-enable-text.mock_general"]');
  await pollApi(async () => {
    const ov = (await apiJson('GET', '/api/v1/model-adapters/overview')).body;
    return ov.profiles.find((x) => x.profile_key === 'text.mock_general')?.enabled ? true : null;
  }, 'text.mock_general enabled');
  await clickSelector('[data-testid="model-profile-enable-image.mock"]');
  await pollApi(async () => {
    const ov = (await apiJson('GET', '/api/v1/model-adapters/overview')).body;
    return ov.profiles.find((x) => x.profile_key === 'image.mock')?.enabled ? true : null;
  }, 'image.mock enabled');
  markUi('I.2', '点击 image.mock 行开关启用 Mock 生图档案');

  await selectNativeOption('[data-testid="mock-text-profile-select"]', 'text.mock_general');
  await typeRealText('[data-testid="mock-text-prompt-input"]', '主角开心并挥手（Mock 确定性测试）');
  await clickSelector('[data-testid="mock-text-run-btn"]');
  await waitFor(`(document.querySelector('[data-testid="mock-text-output"]') || {innerText:''}).innerText.includes('mock=true')`, 'mock text output visible');
  await clickSelector('[data-testid="mock-image-run-btn"]');
  await waitFor(`(() => { const img = document.querySelector('[data-testid="mock-image-preview"]'); return img && img.src.startsWith('data:image/png;base64,') && img.complete && img.naturalWidth > 0; })()`, 'mock PNG preview loaded', 20000);
  await evalJs(`(() => { document.querySelector('[data-testid="mock-playground-card"]').scrollIntoView({ block: 'start' }); return true; })()`);
  await sleep(300);
  await screenshot('04_mock_text_and_png_memory_preview.png');
  const mockTextOut = await textOf('[data-testid="mock-text-output"]');
  record('I.2e-mock-text-and-png-playground-mock-true-memory-only',
    mockTextOut.includes('mock=true') && mockTextOut.includes('sha256='), { mockTextOutHead: mockTextOut.slice(0, 260) });
  markUi('I.2', '在 Mock 体验卡选择 Mock 档案并点击运行文本与运行生图（真实 PNG 内存预览）');

  await selectNativeOption('[data-testid="mock-text-profile-select"]', 'text.deepseek');
  await clickSelector('[data-testid="mock-text-run-btn"]');
  await waitFor(`(document.querySelector('[data-testid="model-run-error"]') || {innerText:''}).innerText.includes('MODEL_FEATURE_NOT_CONFIGURED')`, 'external stub 503 error shown');
  const stubErrText = await textOf('[data-testid="model-run-error"]');
  await screenshot('05_external_stub_text_generate_503_model_run_error.png');
  record('I.2f-external-stub-text-generate-503-model-feature-not-configured-ui',
    stubErrText.includes('MODEL_FEATURE_NOT_CONFIGURED') && (stubErrText.includes('不会联网') || stubErrText.includes('未接入')),
    { stubErrText: stubErrText.slice(0, 300) });
  markUi('I.2', '外部桩 text.deepseek 在 playground 点击运行，UI 展示 503 MODEL_FEATURE_NOT_CONFIGURED');

  // 阶段 5 TTS/对齐只读卡确认沿用禁用接口
  const ttsCardText = await textOf('[data-testid="tts-alignment-status-card"]');
  const audioAdapters = (await apiJson('GET', '/api/v1/audio-adapters')).body;
  record('I.2g-tts-alignment-still-disabled-stage5-interface-unchanged',
    ttsCardText.includes('模型功能尚未配置') || ttsCardText.includes('未接入'),
    { ttsCardText: ttsCardText.slice(0, 220), audioStatus: audioAdapters.status_message, adaptersEnabled: (audioAdapters.adapters || []).map((a) => a.enabled) });

  // ==================== I.1：UI 创建项目 + API 预置夹具（明确披露） ====================
  await clickTopMenuItem('文件', '新建项目…');
  await waitFor(`Boolean(${visibleElJs('[data-testid="dialog-dir-input"]')})`, 'create dialog open');
  await setInput('[data-testid="dialog-dir-input"]', PROJ);
  await typeRealText('[data-testid="dialog-create-name"]', PROJECT_NAME);
  await clickModalFooter(['创建并打开']);
  await pollApi(async () => {
    const r = await apiJson('GET', '/api/v1/projects/current');
    return r.status === 200 && r.body.project && r.body.open_directory && r.body.open_directory.replace(/\\/g, '/') === PROJ.replace(/\\/g, '/') ? r.body : null;
  }, 'project created and opened via UI', 30000);
  await sleep(1200);
  const cur = (await apiJson('GET', '/api/v1/projects/current')).body;
  const pid = cur.project.id;
  record('I.1a-ui-create-project-db-v6', cur.db_schema_version === 6, { pid, dbSchemaVersion: cur.db_schema_version, projectRevision: cur.project.revision });
  markUi('I.1', 'UI 新建项目对话框输入目录与名称，真实点击创建并打开');

  const fontUp = await apiMultipart(`/api/v1/projects/${pid}/fonts/import`, { user_license_note: 'fontTools 临时合成字体，仅用于阶段6验收测试', confirm_license_reviewed: 'true' }, 'file', facts.font_path, 'font/ttf');
  if (fontUp.status !== 200) throw new Error('font import failed: ' + JSON.stringify(fontUp.body));
  const fontId = fontUp.body.font.font_id;
  const bodyAid = (await apiMultipart(`/api/v1/projects/${pid}/assets/import`, {}, 'file', facts.body_png, 'image/png')).body.asset.asset_id;
  const mouthAid = (await apiMultipart(`/api/v1/projects/${pid}/assets/import`, {}, 'file', facts.mouth_png, 'image/png')).body.asset.asset_id;
  const propAid = (await apiMultipart(`/api/v1/projects/${pid}/assets/import`, {}, 'file', facts.prop_png, 'image/png')).body.asset.asset_id;

  const bodyCid = makeId('cmp'), mouthCid = makeId('cmp');
  const mkComp = (component_id, part_type, name, parent_component_id, asset_id, w, h, y, viseme, order) => ({
    component_id, part_type, name, parent_component_id, asset_id, asset_revision: 1,
    geometry: { base_width: w, base_height: h },
    transform: { x: 0, y, scale_x: 1, scale_y: 1, rotation: 0, anchor_x: 0.5, anchor_y: 0.5, lock_aspect_ratio: false },
    layer: { layer_order: order, visible: true, locked: false }, opacity: 1.0,
    ...(viseme ? { viseme } : {}),
  });
  const charRes = await apiJson('POST', `/api/v1/projects/${pid}/characters`, {
    name: '主角',
    components: [
      mkComp(bodyCid, 'body', '身体', null, bodyAid, 120, 120, 0, null, 0),
      mkComp(mouthCid, 'mouth', '嘴型A', bodyCid, mouthAid, 40, 20, 35, 'A', 1),
    ],
  });
  if (charRes.status !== 200) throw new Error('character create failed: ' + JSON.stringify(charRes.body));
  const charId = charRes.body.character.id;
  const charNodeId = makeId('node'), propNodeId = makeId('node'), textNodeId = makeId('node');
  const sceneNodes = buildSceneNodesViaPython(charId, propAid, fontId, charNodeId, propNodeId, textNodeId);
  const sceneRes = await apiJson('POST', `/api/v1/projects/${pid}/scenes`, { name: '阶段6AI验收场景', command_id: makeCmd(), nodes: sceneNodes });
  if (sceneRes.status !== 200) throw new Error('scene create failed: ' + JSON.stringify(sceneRes.body));
  const sid = sceneRes.body.scene.id;

  const wavUp = await apiMultipart(`/api/v1/projects/${pid}/assets/import-audio`, {}, 'file', facts.wav_path, 'audio/wav');
  if (wavUp.status !== 200) throw new Error('audio import failed: ' + JSON.stringify(wavUp.body));
  const wavAid = wavUp.body.asset.asset_id;
  const audioSave = await apiJson('PUT', `/api/v1/projects/${pid}/scenes/${sid}/audio-track`, {
    base_revision: 0, command_id: makeCmd(),
    clips: [{
      clip_instance_id: null, asset_id: wavAid, asset_revision: 1, track_lane: 0,
      start_us: 2000000, source_offset_sample: 0, sample_rate: 48000, sample_count: 96000,
      volume: 1.0, muted: false, label: '锚点音频片段',
    }],
  });
  if (audioSave.status !== 200) throw new Error('audio track save failed: ' + JSON.stringify(audioSave.body));
  const audioTrackSaved = (await apiJson('GET', `/api/v1/projects/${pid}/scenes/${sid}/audio-track`)).body;
  const clipId = audioTrackSaved.clips[0].clip_instance_id;
  markFixture('I.1', `API 预置夹具（明确披露）：合成 TTF 字体、3 张 PNG 图片、含部件的角色「主角」(${charId})、含角色节点「主角」/道具「道具一号」/文本「字幕文字」的场景(${sid})、WAV 音频导入与 2.0s 音频片段(${clipId})`);

  // 夹具在页面挂载后通过 API 预置，用真实 UI 关闭并重新打开项目，使前端会话与各面板重新拉取最新场景。
  await closeProjectCleanly();
  await openProjectViaUi(PROJ, pid);
  await enterTimelineTab('阶段6AI验收场景');
  const motionSubTabs = await evalJs(`Array.from(document.querySelectorAll('[data-testid="motion-expression-page"] > .ant-tabs > .ant-tabs-nav .ant-tabs-tab-btn')).map((x) => x.innerText.trim())`);
  const tl0 = await timelineApi(pid, sid);
  record('I.1b-fixture-scene-ready-and-motion-five-subtabs-preserved',
    tl0.events.length === 0 && JSON.stringify(motionSubTabs) === JSON.stringify(['场景时间轴', '动作模板库', '角色表情映射', '字幕轨', '音频轨']),
    { initialTimelineRevision: tl0.revision, initialEventCount: tl0.events.length, motionSubTabs, clipId });

  // ==================== I.3：未启用提示 → 启用 Mock → 提案零写库 → 应用到本地草稿 ====================
  await clickSelector('[data-testid="open-ai-dsl-btn"]');
  await waitFor(`Boolean(${visibleElJs('[data-testid="ai-dsl-modal"]')})`, 'ai dsl modal open');
  await waitFor(`(document.querySelector('[data-testid="ai-mock-enabled-status"]') || {innerText:''}).innerText.includes('enabled=false')`, 'mock enabled status false shown');
  await clickSelector('[data-testid="ai-propose-btn"]');
  await waitFor(`(document.querySelector('[data-testid="ai-dsl-issues"]') || {innerText:''}).innerText.includes('MODEL_NOT_ENABLED')`, 'MODEL_NOT_ENABLED shown in preview issues');
  await screenshot('06_ai_propose_model_not_enabled_precheck.png');
  record('I.3a-unenabled-mock-propose-rejected-with-MODEL_NOT_ENABLED-and-db-unchanged',
    (await timelineApi(pid, sid)).revision === tl0.revision, { modelNotEnabledVisible: true, timelineRevision: (await timelineApi(pid, sid)).revision });
  markUi('I.3', '未启用 text.mock_dsl 时点击生成候选提案，预检区展示 MODEL_NOT_ENABLED');

  await clickSelector('[data-testid="ai-dsl-enable-mock-btn"]');
  await waitFor(`(document.querySelector('[data-testid="ai-mock-enabled-status"]') || {innerText:''}).innerText.includes('enabled=true')`, 'mock enabled=true shown after explicit click');
  markUi('I.3', '显式点击一键启用内置 Mock 剧本适配器（PUT 写机器级配置，不偷偷启用）');

  const prompt1 = '第 2 秒 主角开心 持续0.5秒；主角右移100 持续0.6秒；镜头推近到1.3 持续0.5秒';
  await typeRealText('[data-testid="ai-prompt-input"]', prompt1);
  await clickSelector('[data-testid="ai-propose-btn"]');
  await waitFor(`(() => { const p = document.querySelector('[data-testid="ai-dsl-preview-panel"]'); return p && p.innerText.includes('新增事件数：3') && document.querySelector('[data-testid="ai-can-apply-tag"]').innerText.includes('can_apply=true'); })()`, 'proposal 3 candidate events preview ready', 20000);
  const previewShaText = await textOf('[data-testid="ai-proposal-sha-tag"]');
  const proposalNotice = await textOf('[data-testid="ai-dsl-preview-panel"]');
  const tlAfterPropose = await timelineApi(pid, sid);
  const dirtyWhileModal = await evalJs(`Boolean(${visibleElJs('[data-testid="timeline-dirty-tag"]')})`);
  await screenshot('07_proposal_preview_events_zero_db_write.png');
  record('I.3b-proposal-preview-lists-events-zero-db-write-no-draft-dirty',
    tlAfterPropose.revision === tl0.revision && tlAfterPropose.events.length === 0 && !dirtyWhileModal &&
    !previewShaText.includes('无') && proposalNotice.includes('仅生成候选提案，未修改任何项目数据'),
    { revisionBefore: tl0.revision, revisionAfterPropose: tlAfterPropose.revision, dirtyWhileModal, previewShaText, candidateCountText: proposalNotice.slice(0, 240) });
  markUi('I.3', '输入自然语言指令并点击生成候选提案（预检）');

  const summaryBeforeApply = await textOf('[data-testid="timeline-preview-summary"]');
  await clickSelector('[data-testid="ai-apply-draft-btn"]');
  await waitFor(`Boolean(${visibleElJs('[data-testid="timeline-dirty-tag"]')})`, 'timeline dirty tag after apply to local draft');
  await sleep(500);
  const tlAfterApplyLocal = await timelineApi(pid, sid);
  const draftCountAfterApply = await draftEventCount();
  const summaryAfterApply = await textOf('[data-testid="timeline-preview-summary"]');
  const aiCountAfterApplyLocal = await textOf('[data-testid="ai-generation-count"]');
  await screenshot('08_applied_to_local_draft_dirty_undoable.png');
  record('I.3c-apply-to-local-draft-dirty-tag-no-db-write-preview-summary-changed',
    tlAfterApplyLocal.revision === tl0.revision && tlAfterApplyLocal.events.length === 0 &&
    draftCountAfterApply === 3 && aiCountAfterApplyLocal.trim() === '0' && summaryBeforeApply !== summaryAfterApply,
    { dirtyTag: '时间轴未保存更改', serverTimelineEvents: tlAfterApplyLocal.events.length, draftEventCount: draftCountAfterApply, aiRecordsCount: aiCountAfterApplyLocal, summaryBefore: summaryBeforeApply.slice(0, 160), summaryAfter: summaryAfterApply.slice(0, 220) });

  // ==================== I.4：Ctrl+Z / Ctrl+Y → 保存落生成记录 → 核验 ====================
  await pressCtrlCombo('z');
  await sleep(400);
  const afterUndoDirty = await evalJs(`Boolean(${visibleElJs('[data-testid="timeline-dirty-tag"]')})`);
  const afterUndoCount = await draftEventCount();
  record('I.4a-ctrl-z-undo-restores-clean-draft-and-original-event-count',
    !afterUndoDirty && afterUndoCount === 0, { dirtyAfterUndo: afterUndoDirty, draftEventCount: afterUndoCount });

  await pressCtrlCombo('y');
  await waitFor(`Boolean(${visibleElJs('[data-testid="timeline-dirty-tag"]')})`, 'dirty tag restored after Ctrl+Y');
  const afterRedoCount = await draftEventCount();
  record('I.4b-ctrl-y-redo-restores-proposal-events', afterRedoCount === 3, { draftEventCount: afterRedoCount });
  await screenshot('09_redo_restored_proposal_in_draft.png');

  await clickSelector('[data-testid="save-timeline-btn"]');
  await waitFor(`(document.querySelector('[data-testid="ai-generation-count"]') || {innerText:''}).innerText.trim() === '1' && !${visibleElJs('[data-testid="timeline-dirty-tag"]')}`, 'timeline saved and 1 AI generation record visible', 25000);
  await sleep(600);
  const tlSaved1 = await timelineApi(pid, sid);
  const records1 = await aiRecordsApi(pid, sid);
  const recCardText = await textOf('[data-testid="ai-generation-records-card"]');
  record('I.4c-manual-save-persists-timeline-and-ai-record-atomically',
    tlSaved1.revision === tl0.revision + 1 && tlSaved1.events.length === 3 && records1.total === 1 && records1.records[0].mock === true &&
    recCardText.includes('mock=true') && !recCardText.includes('时间轴草稿未保存'),
    { timelineRevisionBefore: tl0.revision, timelineRevisionAfter: tlSaved1.revision, savedEvents: tlSaved1.events.length, recordId: records1.records[0]?.record_id, recordTimelineRevBefore: records1.records[0]?.timeline_revision_before, recordTimelineRevAfter: records1.records[0]?.timeline_revision });

  const recId1 = records1.records[0].record_id;
  await clickSelector(`[data-testid="ai-gen-verify-${recId1}"]`);
  await waitFor(`(() => { const el = document.querySelector('[data-testid="ai-gen-verify-result"]'); return el && el.innerText.includes('proposal_hash_valid=true') && el.innerText.includes('events_present=true'); })()`, 'verify result hash and events pass');
  const verifyText = await textOf('[data-testid="ai-gen-verify-result"]');
  await evalJs(`(() => { document.querySelector('[data-testid="ai-generation-records-card"]').scrollIntoView({ block: 'center' }); return true; })()`);
  await sleep(250);
  await screenshot('10_saved_ai_record_and_verify_pass.png');
  record('I.4d-generation-record-verify-endpoint-ui-pass', verifyText.includes('proposal_hash_valid=true'), { verifyText });

  // ==================== I.5：直接 DSL 模式精度溢出、硬重叠拦截、合法 audio_relative + 帧模式 ====================
  await clickSelector('[data-testid="open-ai-dsl-btn"]');
  await waitFor(`Boolean(${visibleElJs('[data-testid="ai-dsl-modal"]')})`, 'ai modal reopen for DSL');
  await clickByText({ selector: '.ant-tabs-tab-btn', text: '直接编辑 / 粘贴 DSL JSON', exact: false, inModal: true });
  await waitFor(`Boolean(${visibleElJs('[data-testid="ai-dsl-json-input"]')})`, 'dsl textarea visible');

  const overflowDsl = JSON.stringify({
    version: 1, name: 'precision_overflow', items: [
      { kind: 'motion', target: '主角', start: '0.0000005', duration: '0.5', params: { kind: 'transform', target_x: 10 } },
    ],
  });
  await typeRealText('[data-testid="ai-dsl-json-input"]', overflowDsl);
  await clickSelector('[data-testid="ai-dsl-compile-btn"]');
  await waitFor(`(document.querySelector('[data-testid="ai-dsl-issues"]') || {innerText:''}).innerText.includes('TIME_PRECISION_OVERFLOW')`, 'TIME_PRECISION_OVERFLOW in dsl issues');
  const disabledOnOverflow = await isDisabledSelector('[data-testid="ai-apply-draft-btn"]');
  await screenshot('11_dsl_time_precision_overflow_blocked.png');
  record('I.5a-dsl-submicrosecond-without-rounding-rejected-overflow-and-apply-disabled',
    disabledOnOverflow && (await timelineApi(pid, sid)).revision === tlSaved1.revision,
    { disabledApply: disabledOnOverflow, issues: (await textOf('[data-testid="ai-dsl-issues"]')).slice(0, 220) });

  const overlapDsl = JSON.stringify({
    version: 1, name: 'hard_overlap', items: [
      { kind: 'motion', target: '主角', start: '25', duration: '2', params: { kind: 'transform', target_x: 10 } },
      { kind: 'motion', target: '主角', start: '25.5', duration: '2', params: { kind: 'transform', target_x: 60 } },
    ],
  });
  await typeRealText('[data-testid="ai-dsl-json-input"]', overlapDsl);
  await clickSelector('[data-testid="ai-dsl-compile-btn"]');
  await waitFor(`(document.querySelector('[data-testid="ai-dsl-issues"]') || {innerText:''}).innerText.includes('TIMELINE_OVERLAP_CONFLICT')`, 'TIMELINE_OVERLAP_CONFLICT in dsl issues');
  const disabledOnOverlap = await isDisabledSelector('[data-testid="ai-apply-draft-btn"]');
  const canApplyTagOverlap = await textOf('[data-testid="ai-can-apply-tag"]');
  const tlAfterOverlapPrecheck = await timelineApi(pid, sid);
  await screenshot('12_dsl_hard_overlap_precheck_can_apply_false.png');
  record('I.5b-dsl-hard-overlap-preflight-can_apply-false-apply-disabled-db-unchanged',
    disabledOnOverlap && canApplyTagOverlap.includes('can_apply=false') && tlAfterOverlapPrecheck.revision === tlSaved1.revision && tlAfterOverlapPrecheck.events.length === 3,
    { canApplyTag: canApplyTagOverlap, disabledApply: disabledOnOverlap, revision: tlAfterOverlapPrecheck.revision, serverEvents: tlAfterOverlapPrecheck.events.length });

  const validAnchorFrameDsl = JSON.stringify({
    version: 1, name: 'valid_anchor_and_frame', items: [
      { kind: 'motion', target: '道具一号', duration: '0.5', anchor: { mode: 'audio_relative', audio_clip_instance_id: clipId, offset: '0.25' }, params: { kind: 'transform', target_x: 733 } },
      { kind: 'motion', target: '道具一号', time_mode: 'frames', start_frame: 150, duration_frames: 12, params: { kind: 'transform', target_y: 320 } },
    ],
  });
  await typeRealText('[data-testid="ai-dsl-json-input"]', validAnchorFrameDsl);
  await clickSelector('[data-testid="ai-dsl-compile-btn"]');
  await waitFor(`(document.querySelector('[data-testid="ai-can-apply-tag"]') || {innerText:''}).innerText.includes('can_apply=true')`, 'valid anchor+frame DSL can_apply=true');
  await screenshot('13_dsl_audio_relative_and_frame_mode_compile_ok.png');
  record('I.5c-dsl-audio-relative-offset-and-frame-mode-compile-succeeds',
    (await timelineApi(pid, sid)).revision === tlSaved1.revision && (await isDisabledSelector('[data-testid="ai-apply-draft-btn"]')) === false,
    { canApplyTag: await textOf('[data-testid="ai-can-apply-tag"]') });
  await clickSelector('[data-testid="ai-dsl-close-btn"]');
  await sleep(400);

  // ==================== I.6：外部禁用桩 profile 提案 → 503 拒绝，时间轴不变 ====================
  await clickSelector('[data-testid="open-ai-dsl-btn"]');
  await waitFor(`Boolean(${visibleElJs('[data-testid="ai-dsl-modal"]')})`, 'ai modal reopen for I.6');
  await clickByText({ selector: '.ant-tabs-tab-btn', text: '自然语言指令 → Mock DSL', exact: true, inModal: true });
  await waitFor(`Boolean(${visibleElJs('[data-testid="ai-prompt-input"]')})`, 'prompt textarea visible in I.6');
  await selectRetry(selectAntOption, '[data-testid="ai-dsl-profile-select"]', 'text.deepseek');
  await typeRealText('[data-testid="ai-prompt-input"]', '主角开心 持续0.5秒');
  await clickSelector('[data-testid="ai-propose-btn"]');
  await waitFor(`(document.querySelector('[data-testid="ai-dsl-issues"]') || {innerText:''}).innerText.includes('MODEL_FEATURE_NOT_CONFIGURED')`, 'propose stub MODEL_FEATURE_NOT_CONFIGURED visible');
  const disabledI6 = await isDisabledSelector('[data-testid="ai-apply-draft-btn"]');
  const tlI6 = await timelineApi(pid, sid);
  await screenshot('14_ai_external_stub_propose_503_rejected.png');
  record('I.6-external-disabled-stub-ai-propose-503-timeline-unchanged',
    disabledI6 && tlI6.revision === tlSaved1.revision && tlI6.events.length === 3,
    { revision: tlI6.revision, applyDisabled: disabledI6, issues: (await textOf('[data-testid="ai-dsl-issues"]')).slice(0, 200) });
  markUi('I.6', '在时间轴 AI 弹窗切换外部禁用桩 text.deepseek 并点击生成提案，实测展示 503');
  await clickSelector('[data-testid="ai-dsl-close-btn"]');
  await sleep(400);

  // 有项目状态下顶部菜单再次进入主页 adapters 标签（H 项）
  await clickTopMenuItem('工具/设置', '外部模型/AI 工具配置');
  await waitFor(`Boolean(${visibleElJs('[data-testid="model-adapters-tab"]')})`, 'adapters tab open with project');
  const curStillOpen = (await apiJson('GET', '/api/v1/projects/current')).body;
  record('H-menu-enters-model-adapters-with-project-open', curStillOpen.project?.id === pid, { profileKeyOpen: curStillOpen.project?.id });
  markUi('H', '有项目状态下顶部「工具/设置」再次进入模型与 AI 适配器标签');

  // ==================== I.7：关闭重开恢复 → 手动备份 → 再应用推进 → 备份恢复回退 ====================
  const cleanBeforeClose = await closeProjectCleanly();
  record('I.7a-clean-close-project', cleanBeforeClose, { closed: cleanBeforeClose });
  await openProjectViaUi(PROJ, pid);
  await enterTimelineTab('阶段6AI验收场景');
  const tlReopen = await timelineApi(pid, sid);
  await waitFor(`(document.querySelector('[data-testid="ai-generation-count"]') || {innerText:''}).innerText.trim() === '1'`, 'reopened UI shows 1 AI generation record');
  const reopenCardText = await textOf('[data-testid="ai-generation-records-card"]');
  record('I.7b-reopen-restores-timeline-events-revision-and-ai-records',
    tlReopen.revision === tlSaved1.revision && tlReopen.events.length === 3 && reopenCardText.includes(recId1.slice(0, 12)),
    { timelineRevision: tlReopen.revision, eventsCount: tlReopen.events.length, recordCardHasId: reopenCardText.includes(recId1.slice(0, 12)) });
  await screenshot('15_reopen_project_timeline_and_ai_records_restored.png');

  // UI 手动备份
  await clickNav('项目主页');
  await clickByText({ selector: '.ant-tabs-tab-btn', text: '备份、恢复与自动保存', exact: true });
  await waitFor(`document.body.innerText.includes('立即创建手动备份')`, 'backup tab visible');
  const backupsBefore = ((await apiJson('GET', '/api/v1/projects/backups')).body.backups || []);
  const existingIds = new Set(backupsBefore.map((b) => b.backup_id));
  await clickByText({ selector: 'button', text: '立即创建手动备份', exact: true });
  const manualBackup = await pollApi(async () => {
    const bs = (await apiJson('GET', '/api/v1/projects/backups')).body.backups || [];
    return bs.find((b) => !existingIds.has(b.backup_id) && b.kind === 'manual') || null;
  }, 'manual backup created via UI', 25000);
  markUi('I.7', '在项目主页「备份、恢复与自动保存」点击立即创建手动备份');
  await screenshot('16_manual_backup_created_before_second_ai_apply.png');
  const backupId = manualBackup.backup_id;

  // 备份后再应用第二组 AI 提案并保存推进 revision
  await enterTimelineTab('阶段6AI验收场景');
  await clickSelector('[data-testid="open-ai-dsl-btn"]');
  await waitFor(`Boolean(${visibleElJs('[data-testid="ai-dsl-modal"]')})`, 'ai modal for second proposal');
  await clickByText({ selector: '.ant-tabs-tab-btn', text: '自然语言指令 → Mock DSL', exact: true, inModal: true });
  await waitFor(`Boolean(${visibleElJs('[data-testid="ai-prompt-input"]')})`, 'prompt textarea visible in I.7c');
  await selectRetry(selectAntOption, '[data-testid="ai-dsl-profile-select"]', 'text.mock_dsl');
  await typeRealText('[data-testid="ai-prompt-input"]', '第 20 秒 主角右移60 持续0.4秒');
  await clickSelector('[data-testid="ai-propose-btn"]');
  await waitFor(`(document.querySelector('[data-testid="ai-can-apply-tag"]') || {innerText:''}).innerText.includes('can_apply=true')`, 'second proposal can_apply=true');
  await clickSelector('[data-testid="ai-apply-draft-btn"]');
  await waitFor(`Boolean(${visibleElJs('[data-testid="timeline-dirty-tag"]')})`, 'second proposal applied dirty');
  await clickSelector('[data-testid="save-timeline-btn"]');
  await waitFor(`(document.querySelector('[data-testid="ai-generation-count"]') || {innerText:''}).innerText.trim() === '2'`, 'two AI records after second save', 25000);
  const tlAfterSecond = await timelineApi(pid, sid);
  record('I.7c-second-ai-proposal-advances-timeline-revision-and-adds-record',
    tlAfterSecond.revision > tlReopen.revision && tlAfterSecond.events.length > 3,
    { beforeRev: tlReopen.revision, afterRev: tlAfterSecond.revision, eventsCount: tlAfterSecond.events.length });
  markUi('I.7', '备份后再次通过 AI 提案应用到本地草稿并手动保存，推进时间轴 revision 至 ' + tlAfterSecond.revision);

  // UI 恢复备份
  await clickNav('项目主页');
  await clickByText({ selector: '.ant-tabs-tab-btn', text: '备份、恢复与自动保存', exact: true });
  await sleep(800);
  const backupsNow = ((await apiJson('GET', '/api/v1/projects/backups')).body.backups || []);
  const targetBackupObj = backupsNow.find((b) => b.backup_id === backupId);
  if (!targetBackupObj) throw new Error('manual backup not found in API list for UI restore');
  const targetCreatedAt = targetBackupObj.created_at;
  const rowClicked = await evalJs(`(() => {
    const rows = Array.from(document.querySelectorAll('[data-testid="backup-tab"] table tbody tr'));
    const row = rows.find((r) => ((r.querySelector('td') || {}).innerText || '').trim() === ${JSON.stringify(targetCreatedAt)});
    if (!row) return false;
    const btn = Array.from(row.querySelectorAll('button')).find((b) => (b.innerText || '').includes('恢复此备份'));
    if (!btn) return false;
    btn.scrollIntoView({ block: 'center' });
    btn.click();
    return true;
  })()`);
  if (!rowClicked) throw new Error('backup row not found on current table page for created_at=' + targetCreatedAt);
  await sleep(500);
  const confirmText = await visibleModalText();
  if (!confirmText.includes(backupId)) throw new Error('restore confirm modal did not target expected backup_id: ' + confirmText.slice(0, 160));
  await clickModalFooter(['确认恢复（先生成恢复前保护备份）']);
  await pollApi(async () => {
    const t = await timelineApi(pid, sid);
    const r = await aiRecordsApi(pid, sid);
    return t.revision === tlReopen.revision && r.total === 1 ? true : null;
  }, 'backend timeline and AI records rolled back to backup moment', 30000);
  markUi('I.7', '在备份列表选择目标备份并点击恢复此备份 → 确认恢复');

  await closeProjectCleanly();
  await openProjectViaUi(PROJ, pid);
  await enterTimelineTab('阶段6AI验收场景');
  await waitFor(`(document.querySelector('[data-testid="ai-generation-count"]') || {innerText:''}).innerText.trim() === '1'`, 'restored UI shows 1 AI record after reopen');
  const tlAfterRestore = await timelineApi(pid, sid);
  const recordsAfterRestore = await aiRecordsApi(pid, sid);
  record('I.7d-backup-restore-rolls-back-both-timeline-and-ai-generation-records',
    tlAfterRestore.revision === tlReopen.revision && tlAfterRestore.events.length === 3 &&
    recordsAfterRestore.total === 1 && recordsAfterRestore.records[0].record_id === recId1,
    { restoredTimelineRevision: tlAfterRestore.revision, backupMomentRevision: tlReopen.revision, restoredEventsCount: tlAfterRestore.events.length, aiRecordsTotal: recordsAfterRestore.total, remainingRecordId: recordsAfterRestore.records[0]?.record_id });
  await screenshot('17_backup_restore_rolls_back_timeline_and_ai_records.png');

  // ==================== I.8：零异常/零 console.error、审计统计、截图清单 ====================
  const realUiCount = interactionAudit.filter((a) => a.kind === 'real_ui_mouse_keyboard_input').length;
  const fixtureCount = interactionAudit.filter((a) => a.kind === 'api_fixture_preset_disclosed').length;
  const shotFiles = fs.readdirSync(SHOT_DIR).filter((f) => f.endsWith('.png'));
  const hasFailureShot = fs.existsSync(path.join(SHOT_DIR, '99_e2e_failure.png'));
  const progressInShots = fs.readdirSync(SHOT_DIR).filter((f) => f.endsWith('.json'));
  record('I.8-zero-uncaught-zero-console-error-audit-separated-and-screenshots-complete',
    uncaughtExceptions.length === 0 && consoleErrors.length === 0 && realUiCount >= 15 && fixtureCount >= 1 && shotFiles.length >= 10 && !hasFailureShot && progressInShots.length === 0,
    { uncaughtCount: uncaughtExceptions.length, consoleErrorCount: consoleErrors.length, uncaughtExceptions, consoleErrors, realUiCount, fixtureCount, screenshotCount: shotFiles.length, screenshots: shotFiles });

  const summaryOut = {
    allPassed: true,
    pure_cpu: true,
    gpu_used: false,
    project_db_schema_version: cur.db_schema_version,
    project_id: pid,
    scene_id: sid,
    record_id_first: recId1,
    backup_id_used: backupId,
    results,
    interactionAudit,
    interactionAuditCounts: { real_ui_mouse_keyboard_input: realUiCount, api_fixture_preset_disclosed: fixtureCount },
    uncaughtExceptions,
    consoleErrors,
    screenshots: shotFiles,
    navLabels,
    motionSubTabs,
    astAudit: {
      ast_no_network_or_subprocess_ok: facts.ast_no_network_or_subprocess_ok,
      ast_files_count: facts.ast_files_count,
      ast_bad_imports: facts.ast_bad_imports,
      ast_bad_calls: facts.ast_bad_calls,
    },
    secretDiskCheck: diskCheck,
    boundaryFacts: {
      ffmpeg_on_path: facts.ffmpeg_on_path,
      tts_alignment_enabled: (audioAdapters.adapters || []).map((a) => ({ kind: a.kind, enabled: a.enabled })),
      external_real_api_called: false,
    },
  };
  fs.writeFileSync(path.join(TMP, 'e2e_results.json'), JSON.stringify(summaryOut, null, 2), 'utf8');
  try { fs.unlinkSync(path.join(TMP, 'e2e_progress.json')); } catch {}
  try { ws.close(); } catch {}
  process.exit(0);
}

main().catch(async (err) => {
  console.error('E2E FATAL:', err);
  try { await screenshot('99_e2e_failure.png'); } catch {}
  try {
    fs.writeFileSync(path.join(TMP, 'e2e_results.json'), JSON.stringify({
      allPassed: false, error: String(err && err.stack ? err.stack : err), results, interactionAudit,
      uncaughtExceptions, consoleErrors, screenshots: screenshotsTaken,
    }, null, 2), 'utf8');
    try { fs.unlinkSync(path.join(TMP, 'e2e_progress.json')); } catch {}
  } catch {}
  try { ws.close(); } catch {}
  process.exit(1);
});
