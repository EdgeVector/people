// app-ci-rules-ok: ci/stable-org.sh installs the SHA-256 verified SDK tarball for the signed stable node.
import * as sdk from '@lastdb/app-sdk';
import { execFileSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { mkdtempSync, rmdirSync, unlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { setTimeout as pause } from 'node:timers/promises';

// Use the SDK packaged for the installed LastDB release. Never retry a failed app call as owner.
if (sdk.LASTDB_APP_API_VERSION !== 6) throw Error('The People journey requires App API 6');
const appId = 'devdemo';
const schema = {
  name: 'Note', descriptive_name: 'Note', purpose_statement: 'Share a note.',
  record_keys: { primary: { kind: 'hash' } },
  fields: { text: { type: 'string', description: 'Note text.' } }
};
const schemaName = `${appId}/${schema.name}`;

// Register the same app grant on every node. The org determines who can write.
function installApp(dev) {
  const directory = mkdtempSync(join(tmpdir(), 'shared-notes-'));
  const manifest = join(directory, 'lastdb-app.json');
  writeFileSync(manifest, JSON.stringify({
    app_id: appId, version: '0.1.0', app_api_version: sdk.LASTDB_APP_API_VERSION,
    metadata: { display_name: 'Shared notes', description: 'Share a note.' },
    schemas: [schema],
    access: { read: [schemaName], write: [schemaName], extensions: ['databases'] },
    install: { probe: [{ argv: ['node', '--version'] }], links: [] }
  }));
  try {
    for (const role of ['owner', 'writer', 'reader']) {
      const installed = JSON.parse(dev('install', role, directory));
      if (installed.app !== appId || !installed.schemas.includes(schemaName)) {
        throw Error(`Failed to install ${schemaName} on ${role}`);
      }
    }
  } finally {
    unlinkSync(manifest);
    rmdirSync(directory);
  }
}

// Each dev exec supplies a different local socket and the same org database ID.
async function participant(action) {
  const database = process.env.LASTDB_DEV_DATABASE_ID;
  if (!database || !process.env.LASTDB_SOCKET_PATH) throw Error('Use a dev org session');
  if (process.env.LASTDB_APP !== appId) throw Error('Use dev exec --as-app ' + appId);
  const options = { appId, socketPath: process.env.LASTDB_SOCKET_PATH };
  const db = sdk.connectApp(options);
  await db.checkVersion();
  const item = { schema: schemaName, key: { hash: 'note' } };
  if (action === 'declare') {
    const request = { database, action: 'declare_schema', app_id: appId, schema };
    return db.databasesDeclareSchemaAction(request);
  }
  if (action === 'read') {
    const [result] = (await db.read({ reads: [{ kind: 'key', database, ...item }] })).results;
    if (!result.records) throw Error(JSON.stringify(result.error));
    return result.records;
  }
  if (action !== 'write') throw Error('Unknown action');
  const mutation = { ...item, op: 'create', record: { text: 'Hello from the writer' } };
  try {
    return await db.write({ database, mutations: [mutation] });
  } catch (error) {
    if (error.status === 403 && error.message.includes('no permission to write') &&
        error.code === 'permission_denied') return { denied: true };
    throw error;
  }
}

async function waitFor(description, ready) {
  const deadline = Date.now() + 120_000;
  let cause;
  do {
    try { if (ready()) return; } catch (error) { cause = error; }
    await pause(1000);
  } while (Date.now() < deadline);
  throw Error('Timed out waiting for ' + description, { cause });
}

async function walkthrough() {
  const session = 'notes-' + randomUUID().slice(0, 8);
  const dev = (...args) => execFileSync('lastdb', ['dev', '--session', session, ...args], {
    encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe']
  });
  const app = (role, ...args) => JSON.parse(dev('exec', '--as-app', appId, role, '--', process.execPath,
    fileURLToPath(import.meta.url), ...args));
  console.log('Starting local session ' + session);
  try {
    dev('up', '--preset', 'org');
    installApp(dev);
    app('owner', 'declare');
    await waitFor('the schema', () =>
      app('writer', 'read').length === 0 && app('reader', 'read').length === 0);
    if (!app('reader', 'write').denied) throw Error('Reader write was not refused');
    console.log('Reader write refused.');
    dev('stop', 'owner');
    // Org writers hold write: the note commits on the writer's own stream.
    const applied = app('writer', 'write');
    if (applied.status !== 'applied') throw Error('Expected a direct write: ' + JSON.stringify(applied));
    const note = record => record[0]?.record.text === 'Hello from the writer';
    await waitFor('the reader while the owner is offline', () => note(app('reader', 'read')));
    console.log('Writer applied the note while the owner is offline. Reader folded it.');
    dev('start', 'owner');
    await waitFor('the owner to read the record', () => note(app('owner', 'read')));
    console.log('Owner read the note after restart.');
  } finally {
    dev('down');
  }
}

if (process.argv[2]) console.log(JSON.stringify(await participant(...process.argv.slice(2))));
else await walkthrough();
