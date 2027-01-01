// The owner's side: one link, the requests that come in on it, and the answers.
import {
  ANSWER, ASK, DAY, EPOCH, HEX, MOST, PeopleError,
  addressOf, epochAt, freshSecret, noVouchers, short, voucherOf, writeLink,
} from './shared.mjs';

// A person who asks may have no paid account, so the owner pays for each place with a voucher.
// LastDB Cloud takes a voucher for a day at most. FREE places are kept ready for this epoch and
// the two after it, so a link works for at least 16 hours after the owner's app last ran, and
// that many people can ask in an epoch while it is closed.
const AHEAD = 2;
const FREE = 16;
// Each voucher is a request to the relay. A new link waits for the FIRST places only, and a turn
// pays for a FEW, so the rest do not hold up the person who shares or the requests that come in.
const FIRST = 4;
const FEW = 4;
// The mailbox keeps an object for two days.
const KEPT = 2 * DAY;
const SWEEP = 10 * 60 * 1000;
// Access ends by itself this long after the owner's app last renewed it.
const ACCESS = 7 * DAY;
const RENEW = 3650 * DAY;
const noteOf = (database, key) => `person:${database}:${key}`;

export class Owner {
  constructor(desk) {
    this.desk = desk;
    this.sweptAt = 0;
  }

  async share(database, { page = '', role = 'write', accessMs = ACCESS, newLink = false } = {}) {
    const { desk } = this;
    if (role !== 'write' && role !== 'read') throw new TypeError('role is write or read');
    const held = await desk.read(`share:${database}`);
    const share = held && !newLink ? held : { v: 1, app: desk.app, database, secret: freshSecret(), taken: {}, paid: {} };
    Object.assign(share, { role, accessMs, on: true });
    try {
      await desk.call({ op: 'grants', database });
      await desk.call({ op: 'share_link', database });
    } catch (error) {
      throw new PeopleError('not_owner', `this database cannot be shared from here: ${error.message}`);
    }
    await this.prepare(share, { free: FIRST });
    await desk.write(`share:${database}`, share);
    const code = writeLink({ owner: desk.key, database, secret: share.secret });
    if (!page) return code;
    const url = new URL(page);
    url.hash = `join=${code}`;
    return url.href;
  }

  async stop(database) {
    const share = await this.desk.read(`share:${database}`);
    if (share) await this.desk.write(`share:${database}`, { ...share, on: false });
  }

  async people(database) {
    const { desk } = this;
    const found = (await desk.all('person:')).filter((p) => !database || p.database === database);
    const grants = new Map();
    for (const id of new Set(database ? [database] : found.map((p) => p.database))) {
      const listed = await desk.call({ op: 'grants', database: id }).catch(() => null);
      for (const member of listed ? listed.members : []) grants.set(noteOf(id, member.signer), { id, ...member });
    }
    const rows = found.map((person) => {
      const grant = grants.get(noteOf(person.database, person.key));
      grants.delete(noteOf(person.database, person.key));
      return {
        key: person.key, database: person.database, app: person.app, name: person.name, note: person.note,
        state: { allowing: 'allowed', declining: 'declined' }[person.state] || person.state,
        role: grant ? grant.role : null, until: grant ? grant.until_ms : 0, askedAt: person.askedAt,
      };
    });
    // Someone who was given access some other way than through a link.
    for (const grant of grants.values()) {
      if (grant.signer === desk.key) continue;
      rows.push({
        key: grant.signer, database: grant.id, app: desk.app, name: '', note: '',
        state: 'allowed', role: grant.role, until: grant.until_ms, askedAt: 0,
      });
    }
    return rows.sort((a, b) => b.askedAt - a.askedAt);
  }

  async asking() {
    return (await this.desk.all('person:')).filter((p) => p.state === 'asking' && p.app === this.desk.app);
  }

  // The answer is saved first, so one that cannot be sent now goes with a later turn.
  async decide(database, key, state, role) {
    const person = await this.desk.read(noteOf(database, key));
    if (!person) throw new PeopleError('no_request', 'this person did not ask to join');
    const next = { ...person, state, role: role || person.role };
    await this.desk.write(noteOf(database, key), next);
    return next;
  }

  async remove(database, key) {
    const { desk } = this;
    const ended = await desk.call({ op: 'remove_member', database, grantee: key });
    const person = await desk.read(noteOf(database, key))
      || { v: 1, app: desk.app, database, key, name: '', note: '', askedAt: 0 };
    await desk.write(noteOf(database, key), { ...person, state: 'removed' });
    return { until: ended.until_ms };
  }

  /** One turn. `attempt` runs a piece of work and says whether it went well.
   * `plan` is set when adaptive checks are on: then this turn reads only what the plan names. */
  async turn(attempt, plan) {
    const { desk } = this;
    let well = true;
    if (!plan?.sendOnly) {
      const sweep = plan ? plan.sweep : Date.now() - this.sweptAt > SWEEP;
      for (const share of await desk.all('share:')) {
        if (share.on && share.app === desk.app) well = await attempt(() => this.collect(share, sweep, plan)) && well;
      }
      if (sweep && well) this.sweptAt = Date.now();
    }
    for (const person of await desk.all('person:')) {
      const decided = person.state === 'allowing' || person.state === 'declining';
      if (decided && person.app === desk.app) well = await attempt(() => this.answer(person)) && well;
    }
    return well;
  }

  // Pay for the places the next requests will use.
  async prepare(share, { free = FREE, few = Infinity } = {}) {
    const from = epochAt(Date.now());
    const keep = (counts, first) => Object.fromEntries(Object.entries(counts).filter(([epoch]) => Number(epoch) >= first));
    share.taken = keep(share.taken, epochAt(Date.now() - KEPT));
    share.paid = keep(share.paid, from);
    for (let epoch = from; epoch <= from + AHEAD; epoch++) {
      const want = Math.min(MOST, (share.taken[epoch] || 0) + free);
      for (let place = share.paid[epoch] || 0; place < want; place++) {
        if (few-- <= 0) return;
        try {
          await this.desk.call({
            op: 'mailbox_register_voucher', address: await addressOf(share.secret, epoch, place),
            voucher: await voucherOf(share.secret, epoch, place), ends_at_ms: Date.now() + DAY - 60000,
          });
        } catch (error) {
          if (noVouchers(error)) return;
          if (/paid|payment/i.test(error.message)) throw new PeopleError('needs_plan', 'sharing needs a LastDB Cloud plan');
          throw error;
        }
        share.paid[epoch] = place + 1;
      }
    }
  }

  // Take in the requests that arrived.
  async collect(share, sweep, plan) {
    const now = epochAt(Date.now());
    const first = sweep ? epochAt(Date.now() - KEPT) : (plan && !plan.previous ? now : now - 1);
    const last = sweep ? now + 1 : now;
    const before = JSON.stringify(share);
    let came = false;
    try {
      for (let epoch = first; epoch <= last; epoch++) {
        for (let place = share.taken[epoch] || 0; place < MOST; place++) {
          const object = await this.desk.call({ op: 'mailbox_get', address: await addressOf(share.secret, epoch, place) });
          if (!object) break;
          await this.take(share, object);
          share.taken[epoch] = place + 1;
          came = true;
        }
      }
      // The owner sees who asked first. The next turn pays for more places.
      if (!came) await this.prepare(share, { few: FEW });
    } finally {
      if (JSON.stringify(share) !== before) await this.desk.write(`share:${share.database}`, share);
    }
    return false;
  }

  async take(share, object) {
    const { desk } = this;
    let opened;
    try {
      opened = await desk.call({ op: 'mailbox_open', app: desk.app, object });
    } catch {
      return; // not a request sealed for this owner
    }
    const { signer, purpose, payload } = opened;
    if (purpose !== ASK || !HEX.test(signer) || signer === desk.key) return;
    if (payload?.database !== share.database || !Number.isSafeInteger(payload.slot)) return;
    const known = await desk.read(noteOf(share.database, signer));
    if (known && known.slot === payload.slot) return;
    // A person the owner let in before, and who lost the answer, does not wait for the owner again.
    const inside = known && (known.state === 'allowed' || known.state === 'allowing');
    await desk.write(noteOf(share.database, signer), {
      v: 1, app: desk.app, database: share.database, key: signer,
      role: inside ? known.role : share.role, accessMs: share.accessMs,
      name: short(payload.name, 40), note: short(payload.note, 160), askedAt: Date.now(),
      slot: payload.slot, state: inside ? 'allowing' : 'asking',
    });
  }

  async answer(person) {
    const { desk } = this;
    const { database, key, slot, role } = person;
    const ok = person.state === 'allowing';
    const payload = { v: 1, database, ok };
    if (ok) {
      await desk.call({ op: 'grant_renewing', database, grantee: key, role, period_ms: person.accessMs, renew_until_ms: Date.now() + RENEW });
      Object.assign(payload, { role, link: await desk.call({ op: 'share_link', database }) });
    }
    const address = await desk.call({ op: 'contact_address', contact: key, slot });
    const object = await desk.call({ op: 'mailbox_seal', app: desk.app, purpose: ANSWER, payload, recipient: key, address });
    try {
      await desk.call({ op: 'mailbox_put', object });
    } catch (error) {
      if (!/already_exists/.test(error.message)) throw error; // an earlier try got this far
    }
    await desk.write(noteOf(database, key), { ...person, state: ok ? 'allowed' : 'declined' });
    return true;
  }
}
