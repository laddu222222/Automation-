import puppeteer from 'puppeteer-core';

const WS_URL = 'ws://127.0.0.1:9222/49ab921e74907700e8f8b7818fe5a04e/devtools/browser';
const FLOW_URL = 'https://flow.google.com/';

// Add your prompts here
const PROMPTS = [
  'A funny 5-second video of a clumsy golden retriever wearing sunglasses trying to catch a floating soap bubble and slipping comically on a grassy lawn, bright sunny day',
];

async function main() {
  console.log('Connecting to AntiGem browser...');
  const browser = await puppeteer.connect({ browserWSEndpoint: WS_URL });

  const pages = await browser.pages();
  let page = pages.find((p) => p.url().includes('flow.google.com'));

  if (!page) {
    console.log('Opening flow.google.com...');
    page = await browser.newPage();
    await page.goto(FLOW_URL, { waitUntil: 'domcontentloaded' });
  } else {
    console.log('Found existing flow.google.com tab.');
    await page.bringToFront();
  }

  console.log('Current URL:', page.url());
  console.log('Ready! Make sure you are signed in and on the project/prompt screen.');

  for (let i = 0; i < PROMPTS.length; i++) {
    const prompt = PROMPTS[i];
    console.log(`\n[${i + 1}/${PROMPTS.length}] Queuing prompt: "${prompt}"`);

    const inputSelector = 'textarea, [contenteditable="true"]';
    await page.waitForSelector(inputSelector, { visible: true, timeout: 15000 });
    await page.click(inputSelector);
    await page.type(inputSelector, prompt);

    const submitSelector = 'button[type="submit"], button';
    await page.waitForSelector(submitSelector, { visible: true, timeout: 10000 });
    await page.evaluate(() => {
      const buttons = Array.from(document.querySelectorAll('button'));
      const btn = buttons.find((b) =>
        /generate|create|submit/i.test(b.textContent || '') || b.type === 'submit'
      );
      if (btn) btn.click();
    });

    console.log('Submitted! Waiting 5s before next prompt...');
    await new Promise((r) => setTimeout(r, 5000));
  }

  console.log('\nAll prompts queued. Disconnecting script (browser stays open).');
  await browser.disconnect();
}

main().catch((err) => {
  console.error('Error:', err.message);
  process.exit(1);
});
