import { join } from 'node:path';
import { chromium } from 'playwright-core';
import { serve } from './server.mjs';

/** One person: a browser profile, a web server of their own, and their app. */
export class Person {
  constructor(name, folder, relay, options = {}) {
    this.relay = relay;
    this.name = name;
    this.folder = join(folder, name);
    this.options = options;
    for (const call of ['create', 'share', 'asks', 'allow', 'decline', 'remove', 'people', 'key', 'join', 'joining', 'holds', 'put', 'drop', 'list', 'trouble']) {
      this[call] = (...given) => this.page.evaluate(([what, args]) => window.app[what](...args), [call, given]);
    }
  }

  async open() {
    this.server ??= await serve(this.relay);
    this.browser = await chromium.launchPersistentContext(this.folder, { channel: process.env.BROWSER_CHANNEL || 'chrome', headless: true });
    this.page = this.browser.pages()[0] || await this.browser.newPage();
    this.page.on('console', (line) => { if (line.text().startsWith('file system')) console.error(`${this.name}: ${line.text()}`); });
    this.page.on('pageerror', (error) => console.error(`${this.name}: ${error.message}`));
    await this.page.goto(`${this.server.url}/scripts/sync-check/page.html`);
    await this.page.waitForFunction(() => window.ready);
    await this.page.evaluate((options) => window.app.start(options), this.options);
    return this;
  }

  online(on) { this.server.online = on; }
  /** The app is closed as a person closes it: the browser goes away with no goodbye. */
  async close() { await this.browser?.close(); }
  async end() {
    await this.close();
    this.server?.close();
  }
}
