/** Use the same LastDB home for People and the content client. */
export interface PeopleClientOptions {
  dataDir: string;
  /** Installed People command or explicit executable path. Defaults to `people`. */
  peoplePath?: string;
  /** LastDB executable to use when it is outside the caller's PATH. */
  lastdbPath?: string;
}

/** A failed People command or output of the wrong shape. */
export class PeopleError extends Error {
  constructor(code: PeopleError['code'], message: string);
  code: 'command_failed' | 'invalid_response';
}

/**
 * The database row People prints: LastDB's own row, returned as given.
 * Name `id` as `database` on each LastDB read and write item. LastDB limits
 * the app by the schemas it declared, not by database.
 */
export interface PeopleDatabase {
  /** Hex32 database id (64 lowercase hex) for the `database` field of `POST /app/v6/read` and `POST /app/v6/write`. */
  id: string;
  name?: string | null;
  /** Whether a call that names no database reaches this one. */
  default?: boolean;
  /** What this node's key may do in the database now. */
  may?: Record<string, boolean>;
  /** The role this node's grants give it, when a grant does. */
  role?: string;
  state?: string;
  [field: string]: unknown;
}

/** A hand-off consent code for the caller to paste into the recipient's People app. */
export interface PeopleInvitation {
  /** Hex32 database id (64 lowercase hex). */
  databaseId: string;
  /** Tip of the publisher grant chain when the consent code was minted. */
  entryHash: string;
  writerSeq?: number;
  publisher: string;
  /** Opaque `people-consent-v1.` code. LastDB Cloud never sees this. */
  consent: string;
}

/** Provision by a new local name or verify an explicitly selected database. */
export type PeopleSetupRequest = {
  setupName: string;
  requiredVersion?: number;
} & (
  { localName: string; databaseId?: never; finishExisting?: never }
  | { databaseId: string; localName?: never; finishExisting?: true }
);

export interface PeopleDatabaseSetup {
  databaseId: string;
  name: string | null;
  setupName: string;
  version: number;
  /** Verified installed definition IDs keyed by canonical schema name. */
  definitions: Record<string, string>;
}

export interface PeopleAppDatabase {
  databaseId: string;
  name: string | null;
  appId: string;
  appVersion: string;
  /** Canonical names of the app's schemas in this database. */
  schemas: string[];
}

export interface PeopleAppBinding {
  org: string;
  appId: string;
  databaseId: string;
  command: string;
}

/**
 * What the grant gives on the whole database: a signed role, or one of People's names for one
 * (`viewer` is `read`; `commenter` and `album-organizer` are `submit`).
 */
type PeopleGrantRole =
  { role: 'read' | 'submit' | 'write'; preset?: never }
  | { preset: 'viewer' | 'commenter' | 'album-organizer'; role?: never };

export type PeopleSharingChange =
  | ({ operation: 'setCircleBinding'; databaseId: string; circleId: string } & PeopleGrantRole)
  | { operation: 'removeCircleBinding'; databaseId: string; circleId: string }
  | ({ operation: 'setPersonGrant'; databaseId: string; nodeKey: string } & PeopleGrantRole)
  | { operation: 'removePersonGrant'; databaseId: string; nodeKey: string };

export interface PeopleSharingRequest {
  requestId: string;
  /** Display label for the app that proposed the change. */
  appId: string;
  change: PeopleSharingChange;
}

export interface PeopleSharingStatus {
  requestId: string;
  databaseId: string;
  status: 'awaitingApproval' | 'pending' | 'confirmed' | 'needsReview' | 'declined';
  entryHash?: string;
  writerSeq?: number;
  error?: string;
}

/** Durable local progress; operationId equals the supplied requestId. */
export interface PeopleInviteOperation {
  operationId: string;
  inviteId: string;
  databaseId: string;
  publisher: string;
  role: 'read' | 'submit' | 'write';
  recipient?: string;
  grantPublished?: boolean;
  /** Safe stage flags; contains no request, response, key, address or invitation. */
  progress?: { requestUploaded: boolean; recipientBound: boolean; grantRecorded: boolean;
    grantPublished: boolean; responsePrepared: boolean; attached: boolean };
  grantEntryHash?: string;
  expiresAt: number;
  appId: string | null;
  status: 'preparing' | 'open' | 'bound' | 'publishing' | 'complete' | 'waiting'
    | 'downloading' | 'ready' | 'cancelled' | 'expired' | 'failed';
  /** Present only for an unused, ready publisher invitation. Treat as a secret. */
  invitation?: string;
  identityTrust: 'introduced_by_invite';
  /** Only explicit createInvite retry may resume this unused preparation. */
  retryable?: true;
  error?: string;
  /** Closed local diagnostic labels; contains no payload, address, token or provider text. */
  diagnostic?: { phase: string; action: string; httpStatus: number; reason: string;
    code?: 'busy' | 'no_cloud_account' | 'first_snapshot_pending' };
}

export interface PeopleInviteWorker {
  /** Stop the process group owned by this app session. */
  stop(): void;
  readonly running: boolean;
  readonly error: Error | undefined;
}

export type PeopleInvitePreview = Pick<PeopleInviteOperation,
  'inviteId' | 'databaseId' | 'publisher' | 'role' | 'expiresAt' | 'appId' | 'identityTrust'>;

export interface PeopleClient {
  /** Local verification only; does not send a request or consume the invitation. */
  inspectInvite(invitation: string, options?: { appId?: string }): Promise<PeopleInvitePreview>;
  createInvite(databaseId: string, options?: {
    requestId?: string; role?: 'read' | 'submit' | 'write'; appId?: string;
  }): Promise<PeopleInviteOperation>;
  joinInvite(invitation: string, options?: {
    requestId?: string;
    /** Optional available native identifier (1..64 ASCII alnum, '-' or '_'). A later collision attaches by ID without renaming local data. */
    name?: string;
    appId?: string;
  }): Promise<PeopleInviteOperation>;
  getInviteStatus(operationId: string): Promise<PeopleInviteOperation>;
  cancelInvite(operationId: string): Promise<PeopleInviteOperation>;
  /** Run while the owning app/server session is alive. No shared service is installed. */
  startInviteWorker(options?: { intervalMs?: number }): PeopleInviteWorker;
  /** List the owner's reusable circle labels and stable IDs. */
  listCircles(): Promise<{ id: string; name: string }[]>;
  /** Save a declaration for the owner to approve with `people request approve`. Retry with the same UUID and change. */
  requestSharing(request: PeopleSharingRequest): Promise<PeopleSharingStatus>;
  /** Read the outcome using the UUID assigned when the app proposed the change. */
  getSharingStatus(requestId: string): Promise<PeopleSharingStatus>;
  /** Create an empty named whole-database share for an app's own schemas. */
  createSharedDatabase(name: string): Promise<PeopleDatabase>;
  /** Create a named share with an installed app's schemas in place. Safe to repeat. */
  createAppDatabase(name: string, appId: string): Promise<PeopleAppDatabase>;
  /** Create an organization database. Grant writers `write` so they publish directly. */
  createOrgDatabase(name: string): Promise<PeopleDatabase>;
  /** Open a versioned database setup using People's catalog. */
  setupDatabase(request: PeopleSetupRequest): Promise<PeopleDatabaseSetup>;
  attachApp(database: string, appId: string, options?: { org?: string; command?: string }): Promise<PeopleAppBinding>;
  getAppBinding(org: string, appId: string): Promise<PeopleAppBinding>;
  /** Mint a consent code. Grant access with a circle or `grant set` first. contactPath is a file the recipient made with `people contact --out`. Omit it when People already remembers the recipient. */
  inviteReader(database: string, recipient: {
    name: string;
    nodeKey: string;
    contactPath?: string;
  }): Promise<PeopleInvitation>;
  /** Mint a consent code for a verified contact with an existing whole-database grant. */
  sealInvitation(databaseId: string, nodeKey: string): Promise<PeopleInvitation>;
  /** Accept a consent code (or receipt containing `consent`) using the independently verified publisher key. */
  acceptInvitation(invitation: PeopleInvitation | string, publisherKey: string, name?: string): Promise<PeopleDatabase>;
}

/** Share contacts and databases through People. Use `connect` from `@lastdb/app-sdk` for content. */
export function peopleClient(options: PeopleClientOptions): PeopleClient;
