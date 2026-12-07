// The invitation conversation runs inside People's own managed app capability.
import { execFile, spawn } from 'node:child_process';

const STATUSES = new Set(['preparing', 'open', 'bound', 'publishing', 'complete',
  'waiting', 'downloading', 'ready', 'cancelled', 'expired', 'failed']);
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const HEX32 = /^[0-9a-f]{64}$/;

export function invitationClient({ dataDir, lastdbPath }, PeopleError) {
  const executable = lastdbPath ?? 'lastdb';
  const launch = ['--data-dir', dataDir, 'app', 'run', 'people', 'people', '--data-dir', dataDir];
  if (lastdbPath !== undefined) launch.push('--lastdb', lastdbPath);

  function parsed(value) {
    if (!value || !UUID.test(value.operationId) || !HEX32.test(value.inviteId)
      || !HEX32.test(value.databaseId) || !STATUSES.has(value.status)
      || !['read', 'submit', 'write'].includes(value.role)
      || !Number.isSafeInteger(value.expiresAt)
      || (value.invitation !== undefined && (typeof value.invitation !== 'string'
        || !value.invitation.startsWith('people-invite-v1.')))) {
      throw new PeopleError('invalid_response', 'People returned invalid invitation progress');
    }
    return value;
  }

  function preview(value) {
    if (!value || !HEX32.test(value.inviteId) || !HEX32.test(value.databaseId)
      || !HEX32.test(value.publisher) || !Number.isSafeInteger(value.expiresAt)
      || !['read', 'submit', 'write'].includes(value.role)) {
      throw new PeopleError('invalid_response', 'People returned invalid invitation details');
    }
    return value;
  }

  function run(command, args = [], input, parse = parsed) {
    return new Promise((resolve, reject) => {
      const child = execFile(executable, [...launch, '--json', 'invitation', command, ...args],
        { timeout: 180_000, maxBuffer: 1024 * 1024 }, (error, stdout, stderr) => {
          if (error) {
            const detail = stderr.split('\n').find(line => line.startsWith('people: '));
            reject(new PeopleError('command_failed', detail ?? `People invitation ${command} failed`));
            return;
          }
          try { resolve(parse(JSON.parse(stdout))); }
          catch (failure) {
            reject(failure instanceof PeopleError ? failure
              : new PeopleError('invalid_response', 'People returned invalid invitation progress'));
          }
        });
      child.stdin?.on('error', error => {
        if (error.code !== 'EPIPE') reject(new PeopleError('command_failed', 'Could not send invitation input'));
      });
      child.stdin?.end(input === undefined ? undefined : JSON.stringify(input));
    });
  }

  return {
    inspectInvite(invitation, { appId } = {}) {
      return run('inspect', appId === undefined ? [] : [`--app=${appId}`], invitation, preview);
    },
    createInvite(databaseId, { requestId, role = 'submit', appId } = {}) {
      const args = [`--role=${role}`];
      if (requestId !== undefined) args.push(`--request-id=${requestId}`);
      if (appId !== undefined) args.push(`--app=${appId}`);
      return run('create', [...args, '--', databaseId]);
    },
    joinInvite(invitation, { requestId, name, appId } = {}) {
      const args = [];
      if (requestId !== undefined) args.push(`--request-id=${requestId}`);
      if (name !== undefined) args.push(`--name=${name}`);
      if (appId !== undefined) args.push(`--app=${appId}`);
      return run('join', args, invitation);
    },
    getInviteStatus(operationId) { return run('status', ['--', operationId]); },
    cancelInvite(operationId) { return run('cancel', ['--', operationId]); },

    // An app session owns this foreground process group; no launchd job or
    // persistent service is installed. Closing the browser leaves it running;
    // exiting the owning server stops it. A later session resumes the journal.
    startInviteWorker({ intervalMs = 2000 } = {}) {
      const grouped = process.platform !== 'win32';
      const child = spawn(executable, [...launch, 'invitation', 'process', '--watch',
        `--interval-ms=${intervalMs}`], { detached: grouped, stdio: 'ignore' });
      let failure;
      let stopping = false;
      const stop = () => {
        stopping = true;
        process.removeListener('exit', stop);
        if (child.pid && child.exitCode === null && child.signalCode === null) {
          try {
            if (grouped) process.kill(-child.pid, 'SIGTERM');
            else child.kill('SIGTERM');
          } catch (error) { if (error.code !== 'ESRCH') failure = error; }
        }
      };
      child.on('error', () => { failure = new PeopleError('command_failed', 'People invitation worker could not start'); });
      child.on('exit', () => {
        process.removeListener('exit', stop);
        if (!stopping) failure = new PeopleError('command_failed', 'People invitation worker exited; restart the app session to resume');
      });
      process.once('exit', stop);
      return { stop, get error() { return failure; },
        get running() { return child.exitCode === null && child.signalCode === null && !failure; } };
    },
  };
}
