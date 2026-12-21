#!/usr/bin/env node
/*
 * Node bridge for the local AntiGem "Blender Forge" extension.
 *
 * worker.js is a browser/extension bundle, but it exports the real generator
 * and software renderer through CommonJS. This bridge provides the file IO
 * the worker expects (chrome.antigem.*) using Node's fs and executes one tool
 * call, then prints the structured result as JSON.
 *
 * Usage: node forge_bridge.js <worker.js> <tool> '<json-args>'
 */
'use strict';

const fs = require('fs');
const os = require('os');
const path = require('path');

const workerPath = process.argv[2];
const tool = process.argv[3];
const rawArgs = process.argv[4] || '{}';

function expand(p) {
  let s = String(p || '');
  if (s.startsWith('~/')) s = path.join(os.homedir(), s.slice(2));
  else if (s === '~') s = os.homedir();
  return path.resolve(s);
}

function ensureParent(p) {
  const dir = path.dirname(expand(p));
  fs.mkdirSync(dir, { recursive: true });
}

const io = {
  async writeFile({ path: p, data, encoding }) {
    const target = expand(p);
    ensureParent(target);
    const buf = encoding === 'base64'
      ? Buffer.from(String(data || ''), 'base64')
      : Buffer.from(String(data == null ? '' : data), 'utf8');
    fs.writeFileSync(target, buf);
    return { path: target, ok: true, size: buf.length };
  },
  async readFile({ path: p, encoding }) {
    const target = expand(p);
    const buf = fs.readFileSync(target);
    return { path: target, data: buf.toString(encoding === 'base64' ? 'base64' : 'utf8') };
  },
  async copyFile({ from, to }) {
    const src = expand(from);
    let dest = expand(to);
    if (fs.existsSync(dest) && fs.statSync(dest).isDirectory()) {
      dest = path.join(dest, path.basename(src));
    }
    ensureParent(dest);
    fs.copyFileSync(src, dest);
    return { path: dest, ok: true };
  },
  async stat({ path: p }) {
    const target = expand(p);
    try {
      const st = fs.statSync(target);
      return { path: target, exists: true, size: st.size, is_dir: st.isDirectory() };
    } catch (e) {
      return { path: target, exists: false, size: 0 };
    }
  },
};

// The worker only touches chrome when defaultIO() is used; we always inject io,
// but keep a stub so accidental references fail loudly rather than silently.
globalThis.chrome = globalThis.chrome || {
  antigem: {
    writeFile: (a) => io.writeFile(a),
    readFile: (a) => io.readFile(a),
    copyFile: (a) => io.copyFile(a),
    stat: (a) => io.stat(a),
  },
};

async function main() {
  let args;
  try {
    args = JSON.parse(rawArgs);
  } catch (e) {
    throw new Error('invalid JSON args: ' + e.message);
  }
  const forge = require(path.resolve(workerPath));
  if (!forge || typeof forge.runTool !== 'function') {
    throw new Error('Blender Forge worker did not export runTool');
  }
  const result = await forge.runTool(tool, args, io);
  process.stdout.write(JSON.stringify(result === undefined ? null : result));
}

main().catch((e) => {
  process.stderr.write(String((e && e.stack) || e));
  process.exit(1);
});
