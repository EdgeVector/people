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
      || (value.retryable !== undefined && value.retryable !== true)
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

  function failureMessage(stderr, command) {
    // Do not reflect provider details or opaque invite material into copied UI diagnostics.
    if (stderr.includes('requires a paid account') || stderr.includes('requires a connected paid account')) {
      return 'The publisher needs a paid LastDB cloud account before creating invitations.';
    }
    if (stderr.includes('this node has no cloud account')) {
      return 'Connect the publisher to LastDB cloud before creating an invitation.';
    }
    if (stderr.includes('mailbox app extension') || stderr.includes('extensions this node does not have')
      || stderr.includes("invalid choice: 'invitation'")) {
      return 'Upgrade LastDB and People together to use encrypted invitations.';
    }
    if (stderr.includes('invitation has expired')) return 'This invitation has expired. Ask for a new link.';
    if (stderr.includes('belongs to another app')) return 'This invitation belongs to another app.';
    if (stderr.includes('already bound')) return 'This invitation is already accepted; use normal membership removal.';
    if (stderr.includes('schemas in this database')) return 'Canvas preparation is incomplete. Retry the same operation.';
    if (stderr.includes('local database name')) return 'Use a local database identifier with 1 to 64 letters, numbers, hyphens or underscores; it cannot be personal or a UUID.';
    return command === 'inspect' || command === 'join'
      ? 'People could not verify this invitation. Check the link and installed app permissions.'
      : `People invitation ${command} could not complete. Check People and retry this operation.`;
  }

  function run(command, args = [], input, parse = parsed) {
    return new Promise((resolve, reject) => {
      const child = execFile(executable, [...launch, '--json', 'invitation', command, ...args],
        { timeout: 180_000, maxBuffer: 1024 * 1024 }, (error, stdout, stderr) => {
          if (error) {
            reject(new PeopleError('command_failed', failureMessage(stderr, command)));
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
        '--exit-on-stdin-close', `--interval-ms=${intervalMs}`],
        { detached: grouped, stdio: ['pipe', 'ignore', 'ignore'] });
      // EOF, including after an abrupt parent exit, ends the child watcher.
      child.stdin?.on('error', () => {});
      let failure;
      let stopping = false;
      const stop = () => {
        stopping = true;
        process.removeListener('exit', stop);
        child.stdin?.destroy();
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
