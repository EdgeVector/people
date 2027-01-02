// The live check of the web library: an owner and other people, each with a LastDB node of
// their own in a real browser, share one database. After every step all of them have to hold
// exactly the same records. It uses the library and nothing else.
//   node check.mjs <relay url> [rounds] [rounds at once]
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { Person } from './person.mjs';

const [relay, rounds = '1', atOnce = '1'] = process.argv.slice(2);
const LIMIT = 30000;
/* Ben's access lasts this long and is renewed at half of it, so a round sees both. */
const SHORT = 12000;
const times = {};
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

function must(value, what) {
  if (!value) throw new Error(what);
}

async function until(what, look, limit = LIMIT) {
  const from = Date.now();
  let last;
  while (Date.now() - from < limit) {
    last = await look();
    if (last) return last;
    await sleep(25);
  }
  throw new Error(`waited ${limit / 1000} s: ${what}`);
}

async function round(number, folder) {
  const said = (step, ms) => {
    (times[step] ??= []).push(ms);
    console.log(`${number}  ${step}: ${ms} ms`);
  };
  const owner = await new Person('owner', folder, relay).open();
  const ana = await new Person('Ana', folder, relay).open();
  const ben = await new Person('Ben', folder, relay).open();
  const cara = new Person('Cara', folder, relay);
  const everyone = [owner, ana, ben, cara];
  try {
    const database = await owner.create('shared-list');
    const wanted = Object.fromEntries(Array.from({ length: 20 }, (_, i) => [`first-${i}`, `made before sharing ${i}`]));
    await owner.put(database, wanted);

    /** Everybody named holds exactly what was written, with nothing extra. */
    const agree = async (step, who, from = Date.now()) => {
      const want = Object.fromEntries(Object.entries(wanted).sort());
      let held;
      await until(step, async () => {
        held = await Promise.all(who.map((person) => person.list(database).catch(() => null)));
        return held.every((rows) => same(rows, want));
      }).catch(async (error) => {
        for (const [i, person] of who.entries()) {
          const rows = held[i] || {};
          const off = [...new Set([...Object.keys(rows), ...Object.keys(want)])].filter((key) => rows[key] !== want[key]);
          console.error(`${number}  ${person.name}: ${off.length} records differ (${off.slice(0, 5)}) ${await person.trouble()}`);
        }
        throw error;
      });
      said(step, Date.now() - from);
    };
    const write = async (person, entries) => {
      await person.put(database, entries);
      Object.assign(wanted, entries);
    };
    const drop = async (person, key) => {
      await person.drop(database, key);
      delete wanted[key];
    };
    const asked = (name) => until(`the owner sees ${name}`, async () => (await owner.asks()).some((one) => one.name === name));
    const joined = (person) => until(`${person.name} is in`, async () => (await person.joining()).database);

    // One link, two people at the same moment.
    const link = await owner.share(database, { accessMs: SHORT, page: 'https://app.example/list' });
    must(link === await owner.share(database, { accessMs: SHORT, page: 'https://app.example/list' }), 'the link changed');
    let from = Date.now();
    await Promise.all([ana.join(link, 'Ana'), ben.join(link, 'Ben')]);
    await Promise.all([asked('Ana'), asked('Ben')]);
    said('two people ask, the owner sees both', Date.now() - from);
    must(!(await ana.holds(database)) && !(await ben.holds(database)), 'someone holds the database before the owner said yes');
    must((await ana.joining()).state === 'waiting', 'Ana is not waiting');
    from = Date.now();
    await owner.allow('Ana');
    await joined(ana);
    must(!(await ben.holds(database)), 'Ben holds the database after a yes to Ana');
    await agree('a yes, and the records are there', [owner, ana], from);
    await owner.allow('Ben');
    await joined(ben);
    await agree('a second yes', [owner, ana, ben]);

    // Everyone writes, changes and deletes, also what someone else wrote.
    await write(owner, { 'by-owner': 'one' });
    await agree('the owner writes', [owner, ana, ben]);
    await write(ana, { 'by-ana': 'one' });
    await agree('a guest writes', [owner, ana, ben]);
    await write(ben, { 'by-owner': 'changed by Ben', 'first-0': 'changed by Ben' });
    await agree('a guest changes the owner’s records', [owner, ana, ben]);
    await write(owner, { 'by-ana': 'changed by the owner' });
    await agree('the owner changes a guest’s record', [owner, ana, ben]);
    await drop(ana, 'first-1');
    await drop(owner, 'by-ana');
    await agree('a guest and the owner delete', [owner, ana, ben]);

    // All at once: records of their own, and one record that all three write.
    const many = (name) => Object.fromEntries(Array.from({ length: 20 }, (_, i) => [`${name}-${i}`, `${name} ${number}`]));
    await Promise.all([write(owner, many('owner')), write(ana, many('ana')), write(ben, many('ben'))]);
    await agree('three write 20 each at once', [owner, ana, ben]);
    from = Date.now();
    await Promise.all([owner, ana, ben].map((person) => person.put(database, { fought: `by ${person.name}` })));
    await until('all agree on the record all three wrote', async () => {
      const held = await Promise.all([owner, ana, ben].map(async (person) => (await person.list(database)).fought));
      wanted.fought = held[0];
      return held.every((value) => value === held[0]) && !(await settling(database, [owner, ana, ben]));
    });
    await agree('three write the same record at once', [owner, ana, ben], from);

    // Ben's app is closed while the others go on.
    await ben.close();
    await write(owner, { 'while-ben-away': 'one', 'owner-0': 'changed while Ben was away' });
    await write(ana, { 'while-ben-away-2': 'two' });
    await drop(owner, 'owner-1');
    await agree('two go on without the third', [owner, ana]);
    from = Date.now();
    await ben.open();
    await agree('someone who was closed opens and catches up', [owner, ana, ben], from);

    // Ana writes with no network, while the others write too.
    ana.online(false);
    await write(ana, { 'on-a-train': 'one', 'owner-2': 'changed on a train' });
    await drop(ana, 'owner-3');
    await write(ben, { 'meanwhile': 'by Ben' });
    await sleep(1500);
    from = Date.now();
    ana.online(true);
    await agree('someone who wrote with no network is back', [owner, ana, ben], from);

    // Cara asks while the owner's app is closed, closes hers too, and is told no.
    await owner.close();
    await cara.open();
    await cara.join(link, 'Cara');
    await until('Cara’s request is sent', async () => (await cara.joining()).state === 'waiting');
    await write(ana, { 'owner-away': 'by Ana' });
    await cara.close();
    from = Date.now();
    await owner.open();
    await asked('Cara');
    await agree('the owner opens again: the request and the changes are there', [owner, ana, ben], from);
    await owner.decline('Cara');
    await cara.open();
    await cara.join(link, 'Cara');
    await until('Cara hears no', async () => (await cara.joining()).state === 'declined');
    must(!(await cara.holds(database)), 'Cara holds the database after a no');
    must((await cara.list(database).catch(() => ({}))) && !Object.keys(await cara.list(database).catch(() => ({}))).length, 'Cara has records after a no');

    // Ben is removed. Their access ends, and what happens after that does not reach them.
    const row = (await owner.people(database)).find((one) => one.name === 'Ben');
    must(row.state === 'allowed' && row.role === 'write' && row.until > Date.now(), 'Ben is not on the owner’s list');
    const { until: end } = await owner.remove(database, row.key);
    must(end - Date.now() <= SHORT, 'a removed person keeps access for too long');
    await sleep(Math.max(0, end - Date.now()) + 1500);
    const kept = await ben.list(database);
    await write(owner, { 'after-ben': 'by the owner' });
    await write(ana, { 'after-ben-2': 'by Ana' });
    await agree('two go on after one is removed', [owner, ana]);
    await ben.put(database, { 'from-outside': 'Ben' }).catch(() => {});
    await sleep(3000);
    must(!('from-outside' in await owner.list(database)) && !('from-outside' in await ana.list(database)), 'a removed person can still write');
    const seen = await ben.list(database).catch(() => kept);
    must(!('after-ben' in seen) && !('after-ben-2' in seen), 'a removed person still gets records');
    must((await owner.people(database)).find((one) => one.name === 'Ben').state === 'removed', 'Ben is not marked as removed');
    must((await owner.people(database)).find((one) => one.name === 'Ana').state === 'allowed', 'Ana lost her place');
    console.log(`${number}  a removed person gets nothing new and cannot write`);

    // Ben asks again on the same link, and the owner lets them back in.
    await ben.join(link, 'Ben');
    await asked('Ben');
    await owner.allow('Ben');
    await joined(ben);
    await agree('a removed person asks again and is let in', [owner, ana, ben]);
  } finally {
    await Promise.all(everyone.map((person) => person.end().catch(() => {})));
  }
}

/** Is anyone still about to change their mind on the record all three wrote? */
async function settling(database, who) {
  const before = await Promise.all(who.map((person) => person.list(database)));
  await sleep(600);
  return !same(before, await Promise.all(who.map((person) => person.list(database))));
}

/* Each round has people and a database of its own, so rounds can run side by side. */
async function one(number) {
  const folder = mkdtempSync(join(tmpdir(), 'people-sync-check-'));
  try {
    await round(number, folder);
  } finally {
    rmSync(folder, { recursive: true, force: true });
  }
}
/** Flag-on pass through the same page: request, yes, join, and both sides write. No idle wait. */
async function adaptivePass() {
  const folder = mkdtempSync(join(tmpdir(), 'people-sync-check-adaptive-'));
  const times = { fast: 200, idle: 2000, hiddenIdle: 3000 };
  const owner = await new Person('owner', folder, relay, { adaptiveChecks: true, checkTimes: times }).open();
  const guest = await new Person('guest', folder, relay, { adaptiveChecks: true, checkTimes: times }).open();
  try {
    const database = await owner.create('adaptive-list');
    await owner.put(database, { start: 'ready' });
    const link = await owner.share(database, {});
    const from = Date.now();
    await guest.join(link, 'Guest');
    await until('adaptive: the owner sees the request', async () => (await owner.asks()).some((one) => one.name === 'Guest'));
    console.log(`adaptive checks: request in ${Date.now() - from} ms`);
    await owner.allow('Guest');
    await until('adaptive: the guest joined', async () => (await guest.joining()).database);
    console.log(`adaptive checks: join in ${Date.now() - from} ms`);
    await owner.put(database, { 'from-owner': 'one' });
    await until('adaptive: the guest sees the owner’s move', async () => (await guest.list(database))['from-owner'] === 'one');
    await guest.put(database, { 'from-guest': 'two' });
    await until('adaptive: the owner sees the guest’s move', async () => (await owner.list(database))['from-guest'] === 'two');
    console.log(`adaptive checks: both moves in ${Date.now() - from} ms`);
  } finally {
    await owner.end().catch(() => {});
    await guest.end().catch(() => {});
    rmSync(folder, { recursive: true, force: true });
  }
}

const ends = [];
for (let next = 1; next <= Number(rounds); next += Number(atOnce)) {
  const group = Array.from({ length: Math.min(Number(atOnce), Number(rounds) - next + 1) }, (_, i) => one(next + i));
  ends.push(...await Promise.allSettled(group));
}
ends.push(...await Promise.allSettled([adaptivePass()]));
const failed = ends.flatMap((end, i) => (end.status === 'rejected' ? [`round ${i + 1}: ${end.reason.stack}`] : []));
if (failed.length) {
  console.error(failed.join('\n'));
  process.exit(1);
}
console.log('\nstep: median ms, longest ms');
for (const [step, all] of Object.entries(times)) {
  const sorted = all.toSorted((a, b) => a - b);
  console.log(`${step}: ${sorted[Math.floor(sorted.length / 2)]}, ${sorted.at(-1)}`);
}
