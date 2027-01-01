// Two-player join and a short game, with mailbox reads counted. Local relay, synthetic data.
// Short waits stand in for the idle minutes: this is a faithful local harness, not LastDB Cloud DEV.
//   node proof.mjs <relay url>
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import playwright from '../sync-check/node_modules/playwright-core/index.js';
const { chromium } = playwright;
import { serve } from '../sync-check/server.mjs';

const relay = process.argv[2];
if (!relay) throw new Error('usage: node proof.mjs <relay url>');

const SHORT = {
  fast: 200, fastFor: 2000, slow: 400, slowFor: 3000, slower: 600, slowerFor: 4000,
  slowest: 800, waitFor: 5000, idle: 2000, hiddenIdle: 3000, older: 500, sweep: 8000,
};
const SCALE = (20 * 60 * 1000) / SHORT.idle; // idle 2 s stands for 20 min
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const must = (value, what) => { if (!value) throw new Error(what); };
const REAL = process.env.REAL_IDLE === '1';

async function until(what, look, limit = 20000) {
  const from = Date.now();
  while (Date.now() - from < limit) {
    const value = await look();
    if (value) return value;
    await sleep(25);
  }
  throw new Error(`waited ${limit / 1000} s: ${what}`);
}

class Person {
  constructor(name, folder, options) {
    this.name = name;
    this.folder = join(folder, name);
    this.options = options;
    this.reads = 0;
  }

  async open() {
    this.server ??= await serve(relay);
    const inner = this.server;
    this.browser = await chromium.launchPersistentContext(this.folder, {
      channel: process.env.BROWSER_CHANNEL || 'chrome', headless: true,
    });
    this.page = this.browser.pages()[0] || await this.browser.newPage();
    this.page.on('pageerror', (error) => console.error(`${this.name}: ${error.message}`));
    this.page.on('request', (request) => {
      if (new URL(request.url()).pathname.startsWith('/m/')) this.reads += 1;
    });
    await this.page.goto(`${inner.url}/scripts/mailbox-check/page.html`);
    await this.page.waitForFunction(() => window.ready);
    await this.page.evaluate((options) => window.app.start(options), this.options);
    return this;
  }

  call(name, ...args) { return this.page.evaluate(([what, given]) => window.app[what](...given), [name, args]); }
  async close() { await this.browser?.close(); }
  async end() { await this.close(); this.server?.close(); }
}

async function pair(folder, ownerOpt, guestOpt) {
  const owner = await new Person('owner', folder, ownerOpt).open();
  const guest = await new Person('guest', folder, guestOpt).open();
  return { owner, guest };
}

async function joinGame(owner, guest, label) {
  const database = await owner.call('create', 'shared-list');
  await owner.call('put', database, { start: 'ready' });
  const link = await owner.call('share', database, {});
  const askedAt = Date.now();
  await guest.call('join', link, 'Guest');
  await until(`${label}: owner sees the request`, async () => (await owner.call('asks')).some((one) => one.name === 'Guest'));
  const sawAsk = Date.now() - askedAt;
  const allowedAt = Date.now();
  await owner.call('allow', 'Guest');
  await until(`${label}: guest joined`, async () => (await guest.call('joining')).state === 'joined');
  const joined = Date.now() - allowedAt;
  await owner.call('put', database, { move: 'owner-1' });
  const moveAt = Date.now();
  await until(`${label}: guest sees the move`, async () => (await guest.call('list', database).catch(() => ({}))).move === 'owner-1');
  const sawMove = Date.now() - moveAt;
  await guest.call('put', database, { move: 'guest-1' });
  const backAt = Date.now();
  await until(`${label}: owner sees the reply`, async () => (await owner.call('list', database).catch(() => ({}))).move === 'guest-1');
  const sawReply = Date.now() - backAt;
  return { sawAsk, joined, sawMove, sawReply };
}

async function idleReads(owner, guest, ms) {
  const before = owner.reads + guest.reads;
  await sleep(ms);
  return owner.reads + guest.reads - before;
}

const folder = mkdtempSync(join(tmpdir(), 'people-mailbox-check-'));
const report = { harness: 'local reference relay via lastdb dev; not LastDB Cloud DEV', scale: SCALE, short: SHORT };
try {
  // Flag off: today's timing, then a join and a game.
  {
    const { owner, guest } = await pair(join(folder, 'off'), { every: 2000 }, { every: 2000 });
    const times = await joinGame(owner, guest, 'flag off');
    const idle = await idleReads(owner, guest, 12000);
    report.flagOff = { ...times, idleReadsIn12s: idle, idleReadsPerHour: Math.round(idle * (3600 / 12)) };
    await owner.end(); await guest.end();
  }

  // Flag on, real waits: join stays fast.
  {
    const { owner, guest } = await pair(join(folder, 'on'), { every: 2000, adaptiveChecks: true }, { every: 2000, adaptiveChecks: true });
    report.flagOn = await joinGame(owner, guest, 'flag on');
    await owner.end(); await guest.end();
  }

  // Mixed: owner flagged, guest not, then the other way.
  {
    const { owner, guest } = await pair(join(folder, 'mix-a'), { every: 2000, adaptiveChecks: true }, { every: 2000 });
    report.mixedOwnerOn = await joinGame(owner, guest, 'owner on, guest off');
    await owner.end(); await guest.end();
  }
  {
    const { owner, guest } = await pair(join(folder, 'mix-b'), { every: 2000 }, { every: 2000, adaptiveChecks: true });
    report.mixedGuestOn = await joinGame(owner, guest, 'owner off, guest on');
    await owner.end(); await guest.end();
  }

  // Short waits: idle, a late request, wake on tab-visible.
  {
    const opt = { every: 2000, adaptiveChecks: true, checkTimes: SHORT };
    const { owner, guest } = await pair(join(folder, 'idle'), opt, opt);
    const database = await owner.call('create', 'idle-list');
    const link = await owner.call('share', database, {});
    await sleep(SHORT.waitFor + 500); // the share's wait ends, both go idle
    const idleWindow = 12000; // stands for two hours, so one two-hour sweep can land
    const idle = await idleReads(owner, guest, idleWindow);
    const hours = (idleWindow * SCALE) / 3600000;
    report.idleOn = {
      idleReadsInWindow: idle, windowMs: idleWindow, standsForHours: Number(hours.toFixed(3)),
      idleReadsPerHour: Number((idle / hours).toFixed(2)),
    };

    await sleep(2500); // stands for 5 idle minutes
    const lateAt = Date.now();
    await guest.call('join', link, 'Late');
    await until('owner sees the late request', async () => (await owner.call('asks')).some((one) => one.name === 'Late'), 15000);
    report.lateAskMs = Date.now() - lateAt;
    await owner.call('allow', 'Late');
    await until('late guest joined', async () => (await guest.call('joining')).state === 'joined');

    await owner.call('hide');
    await guest.call('hide');
    must(await owner.page.evaluate(() => document.visibilityState) === 'hidden', 'the owner tab did not hide');
    await sleep(SHORT.waitFor + 500);
    const hiddenBefore = owner.reads;
    await sleep(SHORT.hiddenIdle * 2);
    report.hiddenIdleReads = owner.reads - hiddenBefore;
    report.hiddenIdleWindowMs = SHORT.hiddenIdle * 2;
    const hiddenLink = await owner.call('share', database, { newLink: true });
    await owner.call('hide');
    const waker = await new Person('waker', join(folder, 'idle'), opt).open();
    await waker.call('join', hiddenLink, 'Wake');
    await until('waker sent the request', async () => (await waker.call('joining')).state === 'waiting');
    await sleep(400);
    const wakeAt = Date.now();
    await owner.call('show');
    await owner.call('wake');
    await until('owner sees the request after the tab is visible', async () => (await owner.call('asks')).some((one) => one.name === 'Wake'));
    report.wakeMs = Date.now() - wakeAt;
    await waker.end();
    await owner.end(); await guest.end();
  }

  // Real waits: share, leave the owner idle for 5 minutes, then the guest asks.
  if (REAL) {
    const opt = { every: 2000, adaptiveChecks: true };
    const { owner, guest } = await pair(join(folder, 'real'), opt, opt);
    const database = await owner.call('create', 'real-list');
    const link = await owner.call('share', database, {});
    await sleep(5 * 60 * 1000);
    const lateAt = Date.now();
    await guest.call('join', link, 'Five');
    await until('owner sees the request after 5 idle minutes', async () => (await owner.call('asks')).some((one) => one.name === 'Five'), 150000);
    report.realLateAskMs = Date.now() - lateAt;
    await owner.end(); await guest.end();
  }
} finally {
  rmSync(folder, { recursive: true, force: true });
}

console.log(JSON.stringify(report, null, 2));
