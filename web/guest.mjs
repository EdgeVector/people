// The side of the person who joins: one request, sent until it is answered.
import {
  ANSWER, ASK, HOUR, MOST, PeopleError,
  addressOf, epochAt, firstFree, freshSlot, noVouchers, short, voucherOf, writeLink,
} from './shared.mjs';

// The mailbox drops a request after two days, so one with no answer goes again before that.
const ASK_AGAIN = 36 * HOUR;
const EAGER = 10 * 60 * 1000;
const noteOf = (database) => `join:${database}`;
const open = (join) => !!join && (join.state === 'asking' || join.state === 'waiting');

export class Guest {
  constructor(desk) {
    this.desk = desk;
  }

  // The role this node has now, when it is what the owner gave: a database that everyone may
  // read still has a role after a person's own access ended.
  async standing(database) {
    if (!(await this.desk.holds(database))) return null;
    const role = await this.desk.call({ op: 'database_role', database }).catch(() => null);
    if (!role || role === 'write') return role;
    const join = await this.desk.read(noteOf(database));
    return join?.state === 'joined' && join.role === role ? role : null;
  }

  async begin(parts, name, note) {
    if (await this.standing(parts.database)) return;
    const now = await this.desk.read(noteOf(parts.database));
    // A no that came while the app was closed is told once, before the person can ask again.
    if (now?.secret === parts.secret && (open(now) || (now.state === 'declined' && !now.told))) return;
    await this.desk.write(noteOf(parts.database), {
      v: 1, app: this.desk.app, ...parts, name: short(name, 40), note: short(note, 160), state: 'asking', slots: [],
    });
  }

  async told(database) {
    const join = await this.desk.read(noteOf(database));
    if (join?.state === 'declined') await this.desk.write(noteOf(database), { ...join, told: true });
  }

  async state(database) { return (await this.desk.read(noteOf(database)))?.state || 'stopped'; }

  async waiting() {
    return (await this.desk.all('join:')).filter((join) => open(join) && join.app === this.desk.app)
      .map((join) => ({ database: join.database, link: writeLink(join), name: join.name, state: join.state }));
  }

  /** When the oldest waiting join of this app was sent, or 0 if none is waiting. */
  async pendingSince() {
    const joins = (await this.desk.all('join:')).filter((join) => open(join) && join.app === this.desk.app);
    if (!joins.length) return 0;
    return Math.min(...joins.map((join) => join.sentAt || Date.now()));
  }

  async stop(database) {
    const join = await this.desk.read(noteOf(database));
    if (open(join)) await this.desk.write(noteOf(database), { ...join, state: 'stopped' });
  }

  async turn(attempt, plan) {
    let well = true;
    for (const join of await this.desk.all('join:')) {
      if (join.app !== this.desk.app) continue;
      // hear() returns false when the answer is not there yet: that is a finished look, not a failed one.
      if (join.state === 'asking') well = await attempt(() => this.ask(join)) && well;
      if (join.state === 'waiting') well = await attempt(async () => { await this.hear(join, plan); }) && well;
    }
    return well;
  }

  // Leave the request in the first free place.
  async ask(join) {
    if (join.notBefore > Date.now()) return false;
    const { desk } = this;
    const save = (part) => desk.write(noteOf(join.database), Object.assign(join, part));
    const epoch = epochAt(Date.now());
    const isTaken = async (place) => !!(await desk.call({ op: 'mailbox_get', address: await addressOf(join.secret, epoch, place) }));
    // Someone else can take the place in between: then the next one is tried.
    for (let place = join.epoch === epoch ? join.place : await firstFree(isTaken); place < MOST; place++) {
      const address = await addressOf(join.secret, epoch, place);
      if (!join.sealed || join.epoch !== epoch || join.place !== place) {
        const slot = freshSlot();
        const payload = { v: 1, database: join.database, name: join.name, note: join.note, slot };
        const sealed = await desk.call({ op: 'mailbox_seal', app: desk.app, purpose: ASK, payload, recipient: join.owner, address });
        // Saved before it is sent, so a try that was cut off sends the same request, not a second one.
        await save({ epoch, place, sealed, slot });
      }
      try {
        await this.send(join.sealed, await voucherOf(join.secret, epoch, place));
      } catch (error) {
        const there = await desk.call({ op: 'mailbox_get', address });
        if (there && there !== join.sealed) continue; // someone else asked here: the next place
        if (!there) {
          if (!/voucher|paid|payment/i.test(error.message)) throw error;
          // The owner's app has not run for a day, so no place is ready: ask again later.
          await save({ notBefore: Date.now() + 30000 });
          return false;
        }
      }
      // The owner may still answer the request before this one.
      await save({ state: 'waiting', sentAt: Date.now(), sealed: '', slots: [...join.slots, join.slot].slice(-3) });
      return false;
    }
    await save({ notBefore: Date.now() + 60000 });
    return false;
  }

  async send(object, voucher) {
    try {
      await this.desk.call({ op: 'mailbox_put_with_voucher', object, voucher });
    } catch (error) {
      if (!noVouchers(error)) throw error;
      await this.desk.call({ op: 'mailbox_put', object });
    }
  }

  // Look for the owner's answer. True when this node now has the database.
  async hear(join, plan) {
    const { desk } = this;
    const waited = Date.now() - join.sentAt;
    // Adaptive checks already decide how often this runs, so the old 30 s pause stays off.
    if (!plan && waited > EAGER && Date.now() - (join.lookedAt || 0) < 30000) return false;
    let answer = null;
    const slots = plan && !plan.older ? join.slots.slice(-1) : join.slots;
    for (const slot of slots) {
      const address = await desk.call({ op: 'contact_address', contact: join.owner, slot });
      const object = await desk.call({ op: 'mailbox_get', address });
      if (!object) continue;
      const opened = await desk.call({ op: 'mailbox_open', app: desk.app, object });
      if (opened.signer !== join.owner || opened.purpose !== ANSWER || opened.payload?.database !== join.database) {
        throw new Error('an answer did not come from the owner');
      }
      answer = opened.payload;
      if (answer.ok) break;
    }
    if (!answer) {
      if (waited > EAGER) {
        await desk.write(noteOf(join.database), { ...join, lookedAt: Date.now(), state: waited > ASK_AGAIN ? 'asking' : 'waiting' });
      }
      return false;
    }
    if (answer.ok && !(await desk.holds(join.database))) {
      const added = await desk.call({ op: 'accept_link', link: answer.link, name: `shared-${join.database.slice(0, 12)}` });
      if (added.id !== join.database) throw new PeopleError('bad_link', 'the answer was for another database');
    }
    const { v, app, owner, database, secret, name } = join;
    await desk.write(noteOf(database), {
      v, app, owner, database, secret, name, role: answer.role, state: answer.ok ? 'joined' : 'declined',
    });
    return answer.ok;
  }
}
