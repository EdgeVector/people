import { spawnSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

import { peopleClient } from '../client/index.mjs';

const [action, peoplePath, , dataDir, , lastdbPath] = process.argv.slice(2);
const people = peopleClient({ dataDir, peoplePath, lastdbPath });
const input = JSON.parse(readFileSync(0, 'utf8'));

// The owner socket of the home, as the LastDB build under test names it. `lastdb status`
// prints the path whether or not the node runs, and exits 1 when it is stopped.
function resolveSocketPath(home) {
  const result = spawnSync(lastdbPath, ['--data-dir', home, 'status', '--json', '--timeout', '5'], {
    encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 30000,
  });
  const socket = JSON.parse(result.stdout || 'null')?.socket;
  if (typeof socket !== 'string' || socket === '') throw new Error('lastdb status named no socket');
  return socket;
}

// Content calls use the generated LastDbClient from the LastDB SDK 7.8 line. The
// app API compatibility check is exactly API 6. CI builds the
// package from the LastDB release under test. Requests and replies are the contract types.
async function connect(options) {
  const sdk = await import(pathToFileURL(join(process.env.LASTDB_APP_SDK, 'dist', 'index.js')).href);
  return sdk.connect(options);
}

try {
  let result;
  switch (action) {
    case 'create':
    case 'create-shared':
      result = await people.createSharedDatabase(input.name);
      break;
    case 'setup':
      result = await people.setupDatabase(input);
      break;
    case 'circles':
      result = await people.listCircles();
      break;
    case 'request-sharing':
      result = await people.requestSharing(input);
      break;
    case 'sharing-status':
      result = await people.getSharingStatus(input.requestId);
      break;
    case 'invite':
      result = await people.inviteReader(input.database, input.recipient);
      break;
    case 'seal':
      result = await people.sealInvitation(input.database, input.nodeKey);
      break;
    case 'accept':
      result = await people.acceptInvitation(input.receipt, input.publisher, input.name);
      break;
    case 'create-invite':
      result = await people.createInvite(input.database, input.options);
      break;
    case 'inspect-invite':
      result = await people.inspectInvite(input.invitation, input.options);
      break;
    case 'join-invite':
      result = await people.joinInvite(input.invitation, input.options);
      break;
    case 'invite-status':
      result = await people.getInviteStatus(input.operationId);
      break;
    case 'cancel-invite':
      result = await people.cancelInvite(input.operationId);
      break;
    case 'read': {
      const root = await connect({ appId: input.appId ?? 'people-dev-sdk', socketPath: resolveSocketPath(dataDir) });
      const { results: [page] } = await root.read({ reads: [{
        kind: 'key', database: input.database,
        schema: input.schema,
        key: { hash: input.key },
      }] });
      // A read item answers a ReadRecordsPage or its own ErrorEnvelope.
      if (page?.kind !== 'records' || page.records.length !== 1) {
        throw new Error('read failed');
      }
      const row = page.records[0];
      result = { fields: row.record, revision: row.revision, key: row.key };
      break;
    }
    case 'list-databases': {
      const root = await connect({ appId: 'people-dev-sdk', socketPath: resolveSocketPath(dataDir) });
      result = (await root.databasesListAction({ action: 'list' })).databases;
      break;
    }
    case 'write': {
      // The app writes one record with the one write call and the node answers applied or
      // pending. A member that may neither write nor propose is refused; any other failure
      // stays a failure.
      const root = await connect({ appId: 'people-dev-sdk', socketPath: resolveSocketPath(dataDir) });
      try {
        // WriteResult (200, applied) or WritePending (202, pending).
        const { database, ...mutation } = input.item;
        result = await root.write({ database, mutations: [mutation] });
      } catch (error) {
        // An AppApiError carries the contract Error: HTTP 403, code permission_denied.
        if (!error || error.status !== 403 || error.code !== 'permission_denied') throw error;
        result = { refused: error.code };
      }
      break;
    }
    case 'write-status': {
      const root = await connect({ appId: 'people-dev-sdk', socketPath: resolveSocketPath(dataDir) });
      // One DatabasesStatusReply ({ mutation_id, status }) per id.
      result = await Promise.all(input.ids.map((id) => root.databasesWriteStatusAction({
        action: 'write_status', database: input.database, mutation_id: id,
      })));
      break;
    }
    default:
      throw new Error('Unknown SDK operation');
  }
  process.stdout.write(JSON.stringify(result));
} catch (error) {
  const detail = error && typeof error.message === 'string' ? error.message : 'sdk operation failed';
  process.stderr.write(`${detail}\n`);
  process.exitCode = 1;
}
