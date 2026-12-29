/**
 * 使用 Vite 自带 esbuild 将纯 TS 内核测试编译到系统临时目录，再用 Node 内置 node:test 执行。
 * 不引入 Vitest/Jest 等新测试框架；测试结束后只清理本脚本创建的临时目录。
 */
import { build } from 'esbuild';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const frontendDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const srcDir = path.join(frontendDir, 'src');

function collectTestFiles(dir) {
  const result = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(entry.name ? dir : dir, entry.name);
    if (entry.isDirectory()) result.push(...collectTestFiles(full));
    else if (entry.isFile() && entry.name.endsWith('.test.ts')) result.push(full);
  }
  return result.sort();
}

const entryPoints = collectTestFiles(srcDir);
if (entryPoints.length === 0) {
  console.error('未找到任何 .test.ts 测试文件');
  process.exit(1);
}

const tempOutDir = fs.mkdtempSync(path.join(os.tmpdir(), 'dvds-core-tests-'));
let exitCode = 1;
try {
  await build({
    entryPoints,
    outdir: tempOutDir,
    outbase: srcDir,
    outExtension: { '.js': '.mjs' },
    bundle: true,
    platform: 'node',
    format: 'esm',
    target: 'node22',
    logLevel: 'warning',
  });

  const compiled = [];
  function collectMjs(dir) {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) collectMjs(full);
      else if (entry.name.endsWith('.mjs')) compiled.push(full);
    }
  }
  collectMjs(tempOutDir);
  compiled.sort();

  const result = spawnSync(process.execPath, ['--test', ...compiled], {
    cwd: frontendDir,
    stdio: 'inherit',
  });
  exitCode = result.status ?? 1;
} finally {
  fs.rmSync(tempOutDir, { recursive: true, force: true });
}

process.exit(exitCode);
