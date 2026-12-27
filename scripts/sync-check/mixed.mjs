// A web page and a Swift app share with each other: each makes a database, and each joins the
// other's through its link. Both have to end with the same records.
//   node mixed.mjs <relay url> <the Swift program> <scratch folder>
import { spawn } from 'node:child_process';
import { mkdirSync } from 'node:fs';
import { createInterface } from 'node:readline';
import { Person } from './person.mjs';

const [relay, program, scratch] = process.argv.slice(2);
const both = JSON.stringify({ app: 'from the app', web: 'from the page' });
mkdirSync(scratch, { recursive: true });
const late = setTimeout(() => { console.error('the web page and the app did not agree within 60 s'); process.exit(1); }, 60000);
const until = async (look) => { while (!(await look())) await new Promise((resolve) => setTimeout(resolve, 50)); };

const from = Date.now();
const web = await new Person('web', scratch, relay).open();
const mine = await web.create('from-the-page');
await web.put(mine, { web: 'from the page' });
const phone = spawn(program, [relay, scratch, await web.share(mine, {})], { stdio: ['pipe', 'pipe', 'inherit'] });
phone.on('exit', (code) => { if (code !== 0) { console.error('the app stopped'); process.exit(1); } });
let link = '', agreed = false;
createInterface({ input: phone.stdout }).on('line', (line) => {
  if (line.startsWith('link ')) link = line.slice(5);
  if (line === 'agreed') agreed = true;
});
await until(async () => (await web.asks()).some((one) => one.name === 'phone'));
await web.allow('phone');
await until(() => link);
await web.join(link, 'web');
await until(async () => (await web.joining()).state === 'joined');
const theirs = (await web.joining()).database;
await web.put(theirs, { web: 'from the page' });
for (const database of [mine, theirs]) await until(async () => JSON.stringify(await web.list(database).catch(() => null)) === both);
await until(() => agreed);
phone.stdin.end('\n');
await web.end();
clearTimeout(late);
console.log(`ok  a web page and an app joined each other and agree: ${Date.now() - from} ms`);
