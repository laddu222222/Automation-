#!/usr/bin/env node
const fs = require('fs');
const vm = require('vm');

async function main() {
  const pluginPath = process.argv[2];
  const fn = process.argv[3];
  const payload = JSON.parse(process.argv[4] || '{}');
  const code = fs.readFileSync(pluginPath, 'utf8');
  const sandbox = {
    console,
    setTimeout,
    clearTimeout,
    fetch: globalThis.fetch,
    AbortController,
    AbortSignal,
    Headers,
    Request,
    Response,
    URL,
    URLSearchParams,
    TextEncoder,
    TextDecoder,
    self: globalThis,
    globalThis,
  };
  sandbox.self = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(code, sandbox, { filename: pluginPath });
  const api = sandbox.YTSeoAdvanced || sandbox.self.YTSeoAdvanced || globalThis.YTSeoAdvanced;
  if (!api) throw new Error('YTSeoAdvanced not loaded');
  const target = api[fn];
  if (typeof target !== 'function') throw new Error(`function not found: ${fn}`);
  const result = await target(payload);
  process.stdout.write(JSON.stringify(result));
}

main().catch((e) => {
  process.stderr.write(String(e && e.stack || e));
  process.exit(1);
});
