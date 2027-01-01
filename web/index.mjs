// Social sharing for a LastDB app: one person shares a database with other people through
// one link, and says yes or no to each person who asks to join.
//
// What travels: the link names the owner's node, the database and a secret. A person who
// asks leaves a sealed request in the relay's mailbox, at an address made from that secret.
// The owner's yes is a grant to that person's node and a sealed answer with the read link.
// Everything this library remembers is in the LastDB of the person it belongs to.
import { Checks } from './checks.mjs';
import { Guest } from './guest.mjs';
import { Owner } from './owner.mjs';
import { Desk, PeopleError, readLink } from './shared.mjs';

export { PeopleError, readLink };

const BUDGET = 5000;

/** Start sharing for one app on one LastDB node. It syncs every `every` ms; with 0, only `sync` does. */
export async function openPeople(node, options) {
  const people = new People(node, options);
  await people.start();
  return people;
}

export class People {
  #desk; #owner; #guest; #every; #checks;
  #line = Promise.resolve(); #timer = 0; #closed = false;
  #told = new Set(); #askers = new Set(); #changers = new Set(); #wakes = new Set();
  // How far this app has heard of the changes of each database.
  #heard = new Map();
  #onVisible = () => this.#visible();
  /** What went wrong in the last sync, or an empty string. The next one tries again. */
  trouble = '';

  constructor(node, { app, every = 2000, adaptiveChecks = false, checkTimes } = {}) {
    if (!/^[a-z0-9][a-z0-9-]{0,40}$/.test(app ?? '')) throw new TypeError('app is lower-case letters, digits and hyphens');
    this.#desk = new Desk(node, app);
    this.#owner = new Owner(this.#desk);
    this.#guest = new Guest(this.#desk);
    this.#every = every;
    this.#checks = adaptiveChecks ? new Checks(checkTimes) : null;
  }

  async start() {
    await this.#desk.open();
    if (this.#checks && globalThis.document) document.addEventListener('visibilitychange', this.#onVisible);
    // A join that is still waiting after a reload keeps looking often, as it did before the page closed.
    if (this.#checks && (await this.#guest.waiting()).length) this.#checks.expect();
    this.#next(0);
  }

  get key() { return this.#desk.key; }

  // ---------------- the owner ----------------

  share(database, options) {
    return this.#alone(async () => {
      const link = await this.#owner.share(database, options);
      this.#expect();
      return link;
    });
  }
  stopSharing(database) { return this.#alone(() => this.#owner.stop(database)); }
  people(database) { return this.#owner.people(database); }

  onAsk(fn) {
    this.#askers.add(fn);
    this.#told.clear();
    this.#alone(() => this.#tell()).catch((error) => { this.trouble = String(error.message); });
    return () => this.#askers.delete(fn);
  }

  allow(database, key, { role } = {}) { return this.#decide(database, key, 'allowing', role); }
  decline(database, key) { return this.#decide(database, key, 'declining'); }

  async remove(database, key) {
    const ended = await this.#alone(() => this.#owner.remove(database, key));
    this.#next(0);
    return ended;
  }

  // ---------------- the person who joins ----------------

  async join(link, { name = '', note = '', onState = () => {} } = {}) {
    const parts = readLink(link);
    if (!parts) throw new PeopleError('bad_link', 'this is not a share link, or part of it is missing');
    const { database } = parts;
    if (parts.owner === this.key) return { database, role: 'owner' };
    await this.#alone(() => this.#guest.begin(parts, name, note));
    this.#expect();
    this.#next(0);
    for (let said = ''; ;) {
      if (this.#closed) throw new PeopleError('stopped', 'sharing was closed');
      const woken = new Promise((resolve) => this.#wakes.add(resolve));
      const role = await this.#guest.standing(database);
      if (role) return { database, role };
      const state = await this.#guest.state(database);
      if (state === 'declined') {
        await this.#alone(() => this.#guest.told(database));
        throw new PeopleError('declined', 'the owner said no');
      }
      if (state === 'stopped') throw new PeopleError('stopped', 'this request was taken back');
      if (state !== said) onState(said = state);
      await woken;
    }
  }

  waiting() { return this.#guest.waiting(); }

  async stopWaiting(database) {
    await this.#alone(() => this.#guest.stop(database));
    this.#wake();
  }

  // ---------------- both ----------------

  onChange(fn) {
    this.#changers.add(fn);
    return () => this.#changers.delete(fn);
  }

  /**
   * Sync every database, for `budgetMs` at most while there is more to do, and send and answer
   * requests. Being offline does not reject: the result says how each database ended.
   * With adaptive checks, `mailbox` is `auto` (the default), `none`, `normal` or `sweep`.
   */
  sync({ budgetMs = BUDGET, mailbox } = {}) { return this.#alone(() => this.#turn(budgetMs, mailbox)); }

  /** Read the mailbox now. With adaptive checks off, this is the same as `sync`. */
  wake() {
    this.#checks?.seen();
    this.#next(0);
    return this.sync({ mailbox: this.#checks ? 'normal' : undefined });
  }

  close() {
    this.#closed = true;
    clearTimeout(this.#timer);
    if (this.#checks && globalThis.document) document.removeEventListener('visibilitychange', this.#onVisible);
    this.#wake();
    return this.#line;
  }

  #next(ms) {
    clearTimeout(this.#timer);
    if (this.#closed || !this.#every) return;
    this.#timer = setTimeout(async () => {
      await this.sync().catch((error) => { this.trouble = String(error.message); });
      this.#next(this.#wait());
    }, ms);
  }

  #wait() {
    const hidden = globalThis.document?.hidden;
    const sync = hidden ? Math.max(this.#every, 30000) : this.#every;
    if (!this.#checks) return sync;
    return Math.min(sync, this.#checks.wait());
  }

  #expect() {
    this.#checks?.expect();
    this.#next(0);
  }

  #visible() {
    if (!this.#checks) return;
    this.#checks.hidden = document.visibilityState === 'hidden';
    if (this.#checks.hidden) return;
    this.#checks.seen();
    this.#next(0);
  }

  async #turn(budgetMs, mailbox) {
    let trouble = '';
    let wrote = false;
    let report = { databases: [], next_in_ms: BUDGET };
    // One thing that cannot be done now does not hold up the others.
    const attempt = async (work) => {
      try {
        wrote = await work() || wrote;
        return true;
      } catch (error) {
        trouble = String(error.message);
        return false;
      }
    };
    const sync = (budget) => attempt(async () => {
      report = await this.#desk.call({ op: 'sync', budget_ms: budget });
      return false;
    });
    await sync(budgetMs);
    const plan = this.#mail(mailbox);
    if (plan) {
      const before = (await this.#owner.asking()).length + (await this.#guest.waiting()).length;
      let mailOk = true;
      const mark = async (work) => {
        try {
          await work();
          return true;
        } catch (error) {
          trouble = String(error.message);
          mailOk = false;
          return false;
        }
      };
      if (await this.#owner.turn(mark, this.#checks ? plan : undefined) === false) mailOk = false;
      if (await this.#guest.turn(mark, this.#checks ? plan : undefined) === false) mailOk = false;
      // A failed read stays due, so a blip on page open does not wait out the idle interval.
      if (mailOk) this.#checks?.did(plan);
      else this.#checks?.seen();
      const after = (await this.#owner.asking()).length + (await this.#guest.waiting()).length;
      // A request that arrived is work for the owner, not a reason to keep looking every second.
      // An answer that arrived ends that guest's wait. Other waits keep the fast window.
      if (before > 0 && after === 0) this.#checks?.rest();
      if (after > before) this.#checks?.seen();
    } else {
      // Answers already decided still go out, even when this turn does not read the mailbox.
      await attempt(() => this.#owner.turn(attempt, { sweep: false, previous: false, sendOnly: true }));
    }
    if (wrote) await sync(0);
    let changed = [];
    await attempt(async () => { changed = await this.#news(); });
    await attempt(() => this.#tell());
    if (changed.length) for (const fn of this.#changers) this.#safely(fn, changed);
    // A database whose account has to pay is the owner's to settle. It is in the result.
    const held = report.databases.find((one) => one.outcome !== 'ok' && one.outcome !== 'payment_required');
    this.trouble = trouble || (held ? held.reason || held.outcome : '');
    this.#wake();
    const result = { databases: report.databases, nextInMs: report.next_in_ms, trouble: this.trouble };
    if (this.#checks) {
      result.waiting = await this.#guest.waiting();
      result.nextCheckMs = this.#checks.wait();
    }
    return result;
  }

  #mail(mailbox) {
    if (!this.#checks) return { sweep: Date.now() - this.#owner.sweptAt > 10 * 60 * 1000, previous: true, older: true };
    if (mailbox === 'none') return null;
    if (mailbox === 'sweep') {
      this.#checks.seen();
      return { ...this.#checks.plan(), sweep: true, previous: true, older: true };
    }
    if (mailbox === 'normal') this.#checks.seen();
    if (mailbox !== 'normal' && mailbox !== 'sweep' && !this.#checks.due()) return null;
    return this.#checks.plan();
  }

  // The databases with records this app has not heard of.
  async #news() {
    const found = [];
    for (const { id } of await this.#desk.call({ op: 'databases' })) {
      const before = this.#heard.get(id);
      const page = await this.#desk.call({ op: 'changes', database: id, after: before?.through ?? 0 }).catch(() => null);
      if (!page) continue;
      this.#heard.set(id, { id: page.id, through: page.head });
      if (before?.id !== page.id || page.gap || page.changes.length) found.push(id);
    }
    return found;
  }

  async #decide(database, key, state, role) {
    await this.#alone(async () => {
      const person = await this.#owner.decide(database, key, state, role);
      try {
        await this.#owner.answer(person);
        await this.#desk.call({ op: 'sync', budget_ms: 0 });
      } catch (error) {
        this.trouble = String(error.message); // the next turn sends it
      }
    });
    this.#next(0);
  }

  async #tell() {
    if (!this.#askers.size) return;
    for (const { database, key, name, note, askedAt, slot } of await this.#owner.asking()) {
      const id = `${database}:${key}:${slot}`;
      if (this.#told.has(id)) continue;
      this.#told.add(id);
      const ask = {
        database, key, name, note, askedAt,
        allow: (options) => this.allow(database, key, options),
        decline: () => this.decline(database, key),
      };
      for (const fn of this.#askers) this.#safely(fn, ask);
    }
  }

  // One thing at a time, so two never change the same note.
  #alone(work) {
    const done = this.#line.then(work);
    this.#line = done.catch(() => {});
    return done;
  }

  #safely(fn, value) {
    try {
      Promise.resolve(fn(value)).catch((error) => console.error(error));
    } catch (error) {
      console.error(error);
    }
  }

  #wake() {
    const wakes = [...this.#wakes];
    this.#wakes.clear();
    for (const wake of wakes) wake();
  }
}
