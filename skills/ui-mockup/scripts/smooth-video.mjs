/**
 * Smooth Playwright video recording helper for `ui-mockup` and `visual-evidence`.
 *
 * Solves the four causes of choppy / flashing Playwright recordings on headless Linux VMs:
 * 1. Never takes element/cropped screenshots while `recordVideo` is active (those cause solid grey `#808080` strobe frames).
 * 2. Never uses Playwright `slowMo` (which throttles `mouse.move` steps and typing into ~1-4 FPS stop-motion).
 * 3. Uses `deviceScaleFactor: 1` for video (avoiding 2x software downscale stalls; keep `deviceScaleFactor: 2` for a separate PNG context).
 * 4. Injects a visible synthetic cursor + click ripple, glides smoothly with ease-in-out cubic steps, trims the white page-load lead-in, and transcodes to constant-30fps H.264 `.mp4`.
 */

import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { tmpdir } from 'node:os';

const CURSOR_INIT_SCRIPT = () => {
  const ensure = () => {
    if (!document.body || document.getElementById('__mockup_cursor__')) return;
    const style = document.createElement('style');
    style.textContent = `
      #__mockup_cursor__ {
        position: fixed;
        top: 0;
        left: 0;
        width: 22px;
        height: 22px;
        margin: -2px 0 0 -2px;
        pointer-events: none;
        z-index: 2147483647;
        transform: translate3d(-100px, -100px, 0);
        transition: opacity 120ms ease;
        filter: drop-shadow(0 2px 3px rgba(0, 0, 0, 0.45));
      }
      #__mockup_ripple__ {
        position: fixed;
        top: 0;
        left: 0;
        width: 26px;
        height: 26px;
        margin: -13px 0 0 -13px;
        border-radius: 50%;
        border: 2px solid rgba(59, 130, 246, 0.9);
        background: rgba(59, 130, 246, 0.22);
        pointer-events: none;
        z-index: 2147483646;
        opacity: 0;
        transform: translate3d(-100px, -100px, 0) scale(0.4);
      }
      #__mockup_ripple__.pulse {
        animation: __mockup_pulse__ 340ms ease-out forwards;
      }
      @keyframes __mockup_pulse__ {
        0% { opacity: 0.95; transform: translate3d(var(--rx), var(--ry), 0) scale(0.45); }
        100% { opacity: 0; transform: translate3d(var(--rx), var(--ry), 0) scale(1.65); }
      }
    `;
    (document.head || document.documentElement).appendChild(style);

    const cursor = document.createElement('div');
    cursor.id = '__mockup_cursor__';
    cursor.innerHTML = `<svg viewBox="0 0 24 24" width="22" height="22" fill="none" xmlns="http://www.w3.org/2000/svg">
      <path d="M4 2.5L19.5 12.2L12.4 13.7L9.3 20.5L4 2.5Z" fill="#ffffff" stroke="#111827" stroke-width="1.6" stroke-linejoin="round"/>
    </svg>`;
    const ripple = document.createElement('div');
    ripple.id = '__mockup_ripple__';
    document.body.appendChild(ripple);
    document.body.appendChild(cursor);

    window.addEventListener('mousemove', (e) => {
      cursor.style.transform = `translate3d(${e.clientX}px, ${e.clientY}px, 0)`;
    }, { passive: true, capture: true });

    window.addEventListener('mousedown', (e) => {
      ripple.style.setProperty('--rx', `${e.clientX}px`);
      ripple.style.setProperty('--ry', `${e.clientY}px`);
      ripple.classList.remove('pulse');
      void ripple.offsetWidth;
      ripple.classList.add('pulse');
    }, { passive: true, capture: true });
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', ensure, { once: true });
  } else {
    ensure();
  }
  const obs = new MutationObserver(() => ensure());
  obs.observe(document.documentElement, { childList: true, subtree: false });
};

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const easeInOutCubic = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);

/**
 * Create a smooth cursor controller bound to a Playwright `page`.
 */
export function createCursorController(page, startPos = { x: 40, y: 40 }) {
  let curX = startPos.x;
  let curY = startPos.y;

  async function moveTo(targetX, targetY, durationMs = 360) {
    const fps = 50;
    const steps = Math.max(8, Math.round((durationMs / 1000) * fps));
    const stepDelay = durationMs / steps;
    const fromX = curX;
    const fromY = curY;
    for (let i = 1; i <= steps; i++) {
      const k = easeInOutCubic(i / steps);
      const x = fromX + (targetX - fromX) * k;
      const y = fromY + (targetY - fromY) * k;
      await page.mouse.move(x, y);
      await sleep(stepDelay);
    }
    curX = targetX;
    curY = targetY;
  }

  async function centerOf(target) {
    const locator = typeof target === 'string' ? page.locator(target) : target;
    const box = await locator.boundingBox();
    if (!box) throw new Error('smooth-video: target locator has no visible boundingBox');
    return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  }

  async function hover(locator, { durationMs = 360, holdMs = 650 } = {}) {
    const { x, y } = await centerOf(locator);
    await moveTo(x, y, durationMs);
    if (holdMs > 0) await page.waitForTimeout(holdMs);
  }

  async function click(locator, { durationMs = 360, beforeClickMs = 220, afterClickMs = 650 } = {}) {
    const { x, y } = await centerOf(locator);
    await moveTo(x, y, durationMs);
    if (beforeClickMs > 0) await page.waitForTimeout(beforeClickMs);
    await page.mouse.down();
    await sleep(60);
    await page.mouse.up();
    if (afterClickMs > 0) await page.waitForTimeout(afterClickMs);
  }

  async function type(locator, text, { durationMs = 360, charDelayMs = 45, afterTypeMs = 450 } = {}) {
    await click(locator, { durationMs, beforeClickMs: 140, afterClickMs: 120 });
    await page.keyboard.type(text, { delay: charDelayMs });
    if (afterTypeMs > 0) await page.waitForTimeout(afterTypeMs);
  }

  return { moveTo, hover, click, type };
}

/**
 * Record a smooth H.264 `.mp4` walkthrough with zero white-screen intro and zero grey screenshot flashes.
 *
 * IMPORTANT: Do NOT call `locator.screenshot()` inside `scenario`! Capture Retina PNGs in a separate
 * `browser.newContext({ deviceScaleFactor: 2 })` without `recordVideo`.
 */
export async function recordSmoothVideo({
  browser,
  url,
  outFile,
  viewport = { width: 1024, height: 576 },
  waitForSelector = '#storybook-root > *',
  settleMs = 350,
  tailHoldMs = 700,
  startPos = { x: 48, y: 48 },
  ignoreHTTPSErrors = true,
  scenario,
}) {
  const outDir = dirname(outFile);
  mkdirSync(outDir, { recursive: true });
  const rawDir = mkdtempSync(join(tmpdir(), 'ui-mockup-video-'));

  const context = await browser.newContext({
    viewport,
    deviceScaleFactor: 1,
    ignoreHTTPSErrors,
    recordVideo: { dir: rawDir, size: viewport },
  });
  await context.addInitScript(CURSOR_INIT_SCRIPT);

  const pageCreatedAt = Date.now();
  const page = await context.newPage();
  let rawVideoPath = null;
  let trimStartSec = 0;

  try {
    try {
      await page.goto(url, { waitUntil: 'networkidle' });
      if (waitForSelector) {
        await page.waitForSelector(waitForSelector, { timeout: 30000 });
      }
      await page.evaluate(() => (document.fonts ? document.fonts.ready : Promise.resolve()));
      await page.waitForTimeout(settleMs);

      // Trim leading blank/white load frames cleanly (leaving ~0.1s buffer after settled paint).
      trimStartSec = Math.max(0, (Date.now() - pageCreatedAt) / 1000 - 0.1);
      const cursor = createCursorController(page, startPos);
      await page.mouse.move(startPos.x, startPos.y);
      await page.waitForTimeout(250);

      await scenario(page, cursor);

      if (tailHoldMs > 0) await page.waitForTimeout(tailHoldMs);
      rawVideoPath = await page.video()?.path();
    } finally {
      await context.close();
    }

    if (!rawVideoPath || !existsSync(rawVideoPath)) {
      throw new Error('smooth-video: Playwright did not produce a raw video file');
    }

    execFileSync(
      'ffmpeg',
      [
        '-y',
        '-v', 'error',
        '-ss', trimStartSec.toFixed(2),
        '-i', rawVideoPath,
        '-vf', 'fps=30,scale=trunc(iw/2)*2:trunc(ih/2)*2',
        '-c:v', 'libx264',
        '-preset', 'fast',
        '-crf', '20',
        '-pix_fmt', 'yuv420p',
        '-movflags', '+faststart',
        outFile,
      ],
      { stdio: 'inherit' },
    );

    return { outFile, trimStartSec: Number(trimStartSec.toFixed(2)) };
  } finally {
    try { rmSync(rawDir, { recursive: true, force: true }); } catch {}
  }
}
