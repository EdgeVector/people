// Social sharing for a LastDB app: one person shares a database with other people through
// one link, and says yes or no to each person who asks to join.
//
// What travels: the link names the owner's node, the database and a secret. A person who
// asks leaves a sealed request in the relay's mailbox, at an address made from that secret.
// The owner's yes is a grant to that person's node and a sealed answer with the read link.
// Everything this library remembers is in the LastDB of the person it belongs to.
import { Guest } from './guest.mjs';
import { Owner } from './owner.mjs';
import { Desk, PeopleError, readLink } from './shared.mjs';

export { PeopleError, readLink };

/** Start sharing for one app on one LastDB node. It syncs and answers until `close()`. */
export async function openPeople(node, options) {
  const people = new People(node, options);
  await people.start();
  return people;
}

export class People {
  #desk; #owner; #guest; #every;
  #line = Promise.resolve(); #timer = 0; #closed = false;
  #told = new Set(); #askers = new Set(); #changers = new Set(); #wakes = new Set();
  /** The last thing that went wrong in the background, or an empty string. */
  trouble = '';

  constructor(node, { app, every = 2000 } = {}) {
    if (!/^[a-z0-9][a-z0-9-]{0,40}$/.test(app ?? '')) throw new TypeError('app is lower-case letters, digits and hyphens');
    this.#desk = new Desk(node, app);
    this.#owner = new Owner(this.#desk);
    this.#guest = new Guest(this.#desk);
    this.#every = every;
  }

  async start() {
    this.#desk.key = await this.#desk.call({ op: 'node_key' });
    this.#next(0);
  }

  get key() { return this.#desk.key; }

  // ---------------- the owner ----------------

  share(database, options) { return this.#alone(() => this.#owner.share(database, options)); }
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

  sync() { return this.#alone(() => this.#turn()); }

  close() {
    this.#closed = true;
    clearTimeout(this.#timer);
    this.#wake();
    return this.#line;
  }

  #next(ms) {
    clearTimeout(this.#timer);
    if (this.#closed || !this.#every) return;
    this.#timer = setTimeout(async () => {
      try {
        await this.sync();
        this.trouble = '';
      } catch (error) {
        this.trouble = String(error.message);
      }
      this.#next(globalThis.document?.hidden ? Math.max(this.#every, 30000) : this.#every);
    }, ms);
  }

  async #turn() {
    let failed = null;
    let wrote = false;
    const changed = new Set();
    // A database that does not sync (access to it ended, say) does not hold up the requests.
    const sync = async () => {
      try {
        for (const id of await this.#sync()) changed.add(id);
      } catch (error) {
        failed = error;
      }
    };
    await sync();
    // One thing that cannot be done now does not hold up the others.
    const attempt = async (work) => {
      try {
        wrote = await work() || wrote;
        return true;
      } catch (error) {
        failed = error;
        return false;
      }
    };
    await this.#owner.turn(attempt);
    await this.#guest.turn(attempt);
    if (wrote) await sync();
    await this.#tell();
    if (changed.size) for (const fn of this.#changers) this.#safely(fn, [...changed]);
    this.#wake();
    if (failed) throw failed;
  }

  // The quick kind of sync passes over what did not change for up to five minutes, renewals of
  // access too. That is too long for access that is itself that short.
  async #sync() {
    if (!(await this.#owner.brisk())) return this.#desk.call({ op: 'sync_changed' });
    await this.#desk.call({ op: 'sync' });
    return (await this.#desk.call({ op: 'databases' })).map((held) => held.id);
  }

  async #decide(database, key, state, role) {
    await this.#alone(async () => {
      const person = await this.#owner.decide(database, key, state, role);
      try {
        await this.#owner.answer(person);
        await this.#desk.call({ op: 'sync' });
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
