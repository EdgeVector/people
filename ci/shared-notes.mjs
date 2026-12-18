import * as sdk from '@lastdb/app-sdk';
import { execFileSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { mkdtempSync, rmdirSync, unlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { setTimeout as pause } from 'node:timers/promises';

// Use the SDK packaged for the installed LastDB release. Never retry a failed app call as owner.
const appApi6 = sdk.LASTDB_APP_API_VERSION === 6;
const legacy = sdk.LASTDB_APP_API_VERSION === undefined && [52, 55].includes(sdk.LASTDB_SDK_API_VERSION);
if (!appApi6 && !legacy) throw Error('Use the SDK for LastDB 0.23 or 0.24');
const appId = 'devdemo';
const schema = {
  name: 'Note', descriptive_name: 'Note', purpose_statement: 'Share a note.',
  ...(appApi6 ? {
    record_keys: { primary: { kind: 'hash' } },
    fields: { text: { type: 'string', description: 'Note text.' } }
  } : {
    record_keys: { primary: { kind: 'hash' }, alternates: {} },
    schema_type: 'Hash', fields: ['text'], field_types: { text: 'String' },
    field_descriptions: { text: 'Note text.' }
  })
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
  if (appApi6 && process.env.LASTDB_APP !== appId) throw Error('Use dev exec --as-app ' + appId);
  const options = { appId, socketPath: process.env.LASTDB_SOCKET_PATH };
  const db = appApi6 ? sdk.connectApp(options) : await sdk.connect(options);
  if (appApi6) await db.checkVersion();
  const item = { schema: schemaName, key: { hash: 'note' } };
  if (action === 'declare') {
    const request = { database, action: 'declare_schema', app_id: appId, schema };
    return appApi6 ? db.databasesDeclareSchemaAction(request) : db.databases(request);
  }
  if (action === 'read') {
    const [result] = appApi6
      ? (await db.read({ reads: [{ kind: 'key', database, ...item }] })).results
      : await db.read([{ database, ...item }]);
    if (!result.records) throw Error(JSON.stringify(result.error));
    return result.records;
  }
  if (action !== 'write') throw Error('Unknown action');
  const mutation = { ...item, op: 'create', record: { text: 'Hello from the writer' } };
  try {
    return await db.write(appApi6 ? { database, mutations: [mutation] } : [{ database, ...mutation }]);
  } catch (error) {
    if (error.status === 403 && error.message.includes('no permission to write') &&
        (legacy || error.code === 'permission_denied')) return { denied: true };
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
  const launch = appApi6 ? ['exec', '--as-app', appId] : ['exec'];
  const app = (role, ...args) => JSON.parse(dev(...launch, role, '--', process.execPath,
    fileURLToPath(import.meta.url), ...args));
  console.log('Starting local session ' + session);
  try {
    dev('up', '--preset', 'org');
    if (appApi6) installApp(dev);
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
