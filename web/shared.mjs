// What both sides of sharing use: the link, the numbered places for requests, and the notes
// this library keeps in the person's own LastDB.

export const HOUR = 60 * 60 * 1000;
export const DAY = 24 * HOUR;
export const ASK = 'people-ask-v1';
export const ANSWER = 'people-answer-v1';
// Requests go into numbered places, in order. The numbers start again every EPOCH, so the
// next free place is always near the start.
export const EPOCH = 8 * HOUR;
export const MOST = 256;
export const HEX = /^[0-9a-f]{64}$/;
const BOOK = 'lastdb-people';
const MARK = 'lastdb-people-v1.';

/** What went wrong, in `code`: see index.d.ts. */
export class PeopleError extends Error {
  constructor(code, message) {
    super(message);
    this.name = 'PeopleError';
    this.code = code;
  }
}

const text = new TextEncoder();
const hex = (bytes) => Array.from(new Uint8Array(bytes), (b) => b.toString(16).padStart(2, '0')).join('');
const unhex = (value) => Uint8Array.from(value.match(/../g), (pair) => parseInt(pair, 16));
const digest = async (label, secret, epoch, place) =>
  hex(await crypto.subtle.digest('SHA-256', text.encode(`${label}\0${secret}\0${epoch}\0${place}`)));

export const addressOf = (secret, epoch, place) => digest('lastdb-people-ask-v1', secret, epoch, place);
export const voucherOf = (secret, epoch, place) => digest('lastdb-people-voucher-v1', secret, epoch, place);
// The first free place. Places fill in order, so a few looks find it: at 0, 3, 15 and so on up to a
// free one, then halving what is left. A look is a public read, and much cheaper than a refused write.
export async function firstFree(isTaken) {
  let free = 0; // every place before this one is taken
  let end = 0;
  while (end < MOST && await isTaken(end)) {
    free = end + 1;
    end = Math.min(MOST, end * 4 + 3);
  }
  while (free < end) {
    const middle = Math.floor((free + end) / 2);
    if (await isTaken(middle)) free = middle + 1;
    else end = middle;
  }
  return free;
}
export const epochAt = (time) => Math.floor(time / EPOCH);
export const freshSecret = () => hex(crypto.getRandomValues(new Uint8Array(32)));
// Which of two nodes' shared addresses an answer goes to: 48 bits, so it stays a whole number.
export const freshSlot = () => parseInt(hex(crypto.getRandomValues(new Uint8Array(6))), 16) || 1;
export const short = (value, length) => String(value ?? '').trim().slice(0, length);
// A relay of one's own takes requests without vouchers.
export const noVouchers = (error) => /vouchers require the LastDB Cloud/i.test(error.message);

export function writeLink({ owner, database, secret }) {
  const bytes = unhex(owner + database + secret);
  return MARK + btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

/** The parts of a share link, from the link itself or any text that has it, or null. */
export function readLink(value) {
  const found = /lastdb-people-v1\.([A-Za-z0-9_-]{128})(?![A-Za-z0-9_-])/.exec(String(value));
  if (!found) return null;
  const all = hex(Uint8Array.from(atob(found[1].replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0)));
  return { owner: all.slice(0, 64), database: all.slice(64, 128), secret: all.slice(128) };
}

/**
 * One node, the app it serves, and the notes kept for sharing. This library is the only one
 * that writes them, so they are read from the node once and a turn asks the node for none.
 */
export class Desk {
  constructor(node, app) {
    this.node = node;
    this.app = app;
    this.key = '';
    this.notes = new Map();
  }

  async call(request) {
    const reply = await this.node.call(request);
    if (reply.error !== undefined) throw new Error(reply.error);
    return reply.ok;
  }

  async open() {
    this.key = await this.call({ op: 'node_key' });
    const keys = await this.call({ op: 'list', ns: BOOK });
    const bodies = await Promise.all(keys.map((key) => this.call({ op: 'get', ns: BOOK, key })));
    keys.forEach((key, i) => { if (bodies[i]) this.notes.set(key, bodies[i]); });
  }

  async read(key) { return this.notes.has(key) ? JSON.parse(this.notes.get(key)) : null; }

  async write(key, value) {
    const body = JSON.stringify(value);
    await this.call({ op: 'put', ns: BOOK, key, body });
    this.notes.set(key, body);
  }

  async all(start) {
    return [...this.notes].filter(([key]) => key.startsWith(start)).map(([, body]) => JSON.parse(body));
  }

  async holds(database) {
    return (await this.call({ op: 'databases' })).some((held) => held.id === database);
  }
}
