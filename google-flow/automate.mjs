import fs from 'node:fs';
import path from 'node:path';
import puppeteer from 'puppeteer-core';

const WS_URL = 'ws://127.0.0.1:9222/1a672c93745acebd85e9aee31e865a2d/devtools/browser';
const FLOW_URL = 'https://flow.google.com/';
const MANIFEST_PATH = path.resolve('../output/scene_manifest.json');
const IMPORT_DIR = path.resolve('../raw_flow_videos/android_import');

function loadScenesFromManifest() {
  if (fs.existsSync(MANIFEST_PATH)) {
    const manifest = JSON.parse(fs.readFileSync(MANIFEST_PATH, 'utf-8'));
    const scenes = (manifest.scenes || []).sort((a, b) => a.scene_order - b.scene_order);
    if (scenes.length > 0) {
      console.log(`Loaded ${scenes.length} scene(s) from ${MANIFEST_PATH}`);
      return scenes;
    }
  }
  console.log('No scene_manifest.json found; using default sample prompt.');
  return [
    {
      scene_id: 'scene_001',
      expected_filename: 'scene_001.mp4',
      visual_prompt:
        'A cinematic dark psychology scene, moody lighting, slow dolly-in on a silhouette standing in rain',
    },
  ];
}

async function getVideoUrls(page) {
  return page.evaluate(() =>
    Array.from(document.querySelectorAll('video'))
      .map((v) => v.src || v.currentSrc)
      .filter((u) => u && u.startsWith('http'))
  );
}

async function downloadFile(url, destPath) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`Download failed (${res.status}): ${url}`);
  const buf = Buffer.from(await res.arrayBuffer());
  fs.mkdirSync(path.dirname(destPath), { recursive: true });
  fs.writeFileSync(destPath, buf);
  console.log(`Saved ${destPath} (${(buf.length / (1024 * 1024)).toFixed(2)} MB)`);
}

async function waitForNewVideo(page, knownUrls, timeoutMs = 180000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const current = await getVideoUrls(page);
    const fresh = current.find((u) => !knownUrls.has(u));
    if (fresh) return fresh;
    await new Promise((r) => setTimeout(r, 5000));
  }
  return null;
}

async function main() {
  const scenes = loadScenesFromManifest();
  fs.mkdirSync(IMPORT_DIR, { recursive: true });

  console.log('Connecting to AntiGem browser...');
  const browser = await puppeteer.connect({ browserWSEndpoint: WS_URL });

  const pages = await browser.pages();
  let page =
    pages.find((p) => p.url().includes('flow.google.com/project/')) ||
    pages.find((p) => p.url().includes('flow.google.com'));

  if (!page) {
    console.log('Opening flow.google.com...');
    page = await browser.newPage();
    await page.goto(FLOW_URL, { waitUntil: 'domcontentloaded' });
  } else {
    console.log('Found existing flow.google.com tab.');
    await page.bringToFront();
  }

  console.log('Current URL:', page.url());
  const knownUrls = new Set(await getVideoUrls(page));

  for (let i = 0; i < scenes.length; i++) {
    const scene = scenes[i];
    const prompt = scene.visual_prompt;
    const outPath = path.join(IMPORT_DIR, scene.expected_filename || `scene_${String(i + 1).padStart(3, '0')}.mp4`);

    console.log(`\n[${i + 1}/${scenes.length}] (${scene.scene_id} -> ${path.basename(outPath)})`);
    console.log(`Prompt: "${prompt}"`);

    const inputSelector = 'textarea, [contenteditable="true"]';
    await page.waitForSelector(inputSelector, { visible: true, timeout: 15000 });
    await page.click(inputSelector);
    await page.type(inputSelector, prompt);

    await page.evaluate(() => {
      const buttons = Array.from(document.querySelectorAll('button'));
      const btn = buttons.find(
        (b) => /generate|create|submit/i.test(b.textContent || '') || b.type === 'submit'
      );
      if (btn) btn.click();
    });

    console.log('Submitted! Waiting for video generation (up to 180s)...');
    const newVideoUrl = await waitForNewVideo(page, knownUrls, 180000);
    if (newVideoUrl) {
      knownUrls.add(newVideoUrl);
      await downloadFile(newVideoUrl, outPath);
    } else {
      console.warn(`Timed out waiting for ${path.basename(outPath)}.`);
    }
  }

  console.log(`\nDone! Clips saved in ${IMPORT_DIR}`);
  await browser.disconnect();
}

main().catch((err) => {
  console.error('Error:', err.message);
  process.exit(1);
});
