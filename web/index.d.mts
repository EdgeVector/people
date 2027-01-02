/** A LastDB node: `openLastDB` gives one, and anything with the same `call` works. */
export interface LastDBNode {
  call(request: { op: string; [field: string]: unknown }): Promise<{ ok?: any; error?: string }>;
}

export type Role = 'read' | 'write';

/** A person who asks to join. */
export interface Ask {
  database: string;
  /** The person's node key. It is theirs alone. */
  key: string;
  /** What the person typed. Nobody checked it. */
  name: string;
  note: string;
  askedAt: number;
  allow(options?: { role?: Role }): Promise<void>;
  decline(): Promise<void>;
}

/** One person on the owner's list. */
export interface Person {
  key: string;
  database: string;
  app: string;
  name: string;
  note: string;
  state: 'asking' | 'allowed' | 'declined' | 'removed';
  /** What they may do now, or null when they have no access. */
  role: string | null;
  /** When their access ends unless this app renews it, in milliseconds since 1970. */
  until: number;
  askedAt: number;
}

export interface ShareOptions {
  /** The address of your app. The link then opens it, with the code after the `#`. */
  page?: string;
  /** What people get when you allow them. Default `write`. */
  role?: Role;
  /**
   * How long access lasts without renewal, in milliseconds. Default 7 days. The owner's app
   * renews it while it runs. A removed person keeps access for this long at most.
   */
  accessMs?: number;
  /** Make a new link. Requests on the old one are not seen any more. */
  newLink?: boolean;
}

export interface JoinOptions {
  /** Shown to the owner, up to 40 characters. */
  name?: string;
  /** Shown to the owner, up to 160 characters. */
  note?: string;
  /** `asking` until the request is sent, then `waiting` until the owner answers. */
  onState?: (state: 'asking' | 'waiting') => void;
}

/**
 * `needs_plan`: the owner needs a LastDB Cloud plan to share. `declined`: the owner said no.
 * `not_owner`: this node did not make the database. `stopped`: `close` or `stopWaiting` was
 * called.
 */
export class PeopleError extends Error {
  code: 'needs_plan' | 'declined' | 'bad_link' | 'not_owner' | 'no_request' | 'stopped' | string;
}

/** How the sync of one database ended. */
export interface DatabaseSync {
  id: string;
  outcome: 'ok' | 'offline' | 'no_access' | 'payment_required' | 'link_outdated' | 'failed';
  /** Why the outcome is not `ok`, for a log. Decide by `outcome`. */
  reason: string | null;
  /** Entries of this device that the cloud does not have yet. */
  unsent: number;
  /** The time ran out before the work did. */
  more: boolean;
}

export interface Synced {
  databases: DatabaseSync[];
  /** When another sync is worth its cost, in milliseconds. A hint. */
  nextInMs: number;
  /** The first thing that went wrong, for a log, or an empty string. */
  trouble: string;
  /** With `adaptiveChecks`, requests of this person that still have no answer. */
  waiting?: { database: string; link: string; name: string; state: string }[];
  /** With `adaptiveChecks`, when the next mailbox read is due, in milliseconds. */
  nextCheckMs?: number;
}

/** What a `sync` does with the mailbox when `adaptiveChecks` is on. Default `auto`. */
export type MailboxCheck = 'auto' | 'none' | 'normal' | 'sweep';

export class People {
  private constructor();
  /** This person's node key. */
  readonly key: string;
  /** What went wrong in the last sync, or an empty string. The next one tries again. */
  trouble: string;

  /** The share link of a database this node made. It is the same link each time. */
  share(database: string, options?: ShareOptions): Promise<string>;
  /** Take no more requests. People who are in stay in. `share` turns it on again. */
  stopSharing(database: string): Promise<void>;
  /** Hear of each person who asks, and of those who asked while the app was closed. */
  onAsk(listener: (ask: Ask) => void): () => void;
  allow(database: string, key: string, options?: { role?: Role }): Promise<void>;
  decline(database: string, key: string): Promise<void>;
  /** The owner's list, kept in the owner's LastDB. Leave out `database` for all of them. */
  people(database?: string): Promise<Person[]>;
  /** Take a person's access away. `until` is when it ends. */
  remove(database: string, key: string): Promise<{ until: number }>;

  /**
   * Ask to join. Resolves when the owner allowed it and this node has the database. Rejects
   * with code `declined` when the owner said no. After a restart call it again with the same
   * link: it carries on, and does not ask twice.
   */
  join(link: string, options?: JoinOptions): Promise<{ database: string; role: string }>;
  /** Requests of this person with no answer yet. */
  waiting(): Promise<{ database: string; link: string; name: string; state: string }[]>;
  stopWaiting(database: string): Promise<void>;

  /** Hear which databases may have new records. */
  onChange(listener: (databases: string[]) => void): () => void;
  /**
   * Sync every database, and send and answer requests. The library also does it by itself unless
   * `every` is 0. A database that has more to do goes on for up to `budgetMs`, by default 5000. Being offline
   * does not reject: the result says how each database ended.
   */
  sync(options?: { budgetMs?: number; mailbox?: MailboxCheck }): Promise<Synced>;
  /** Read the mailbox now. With `adaptiveChecks` off, this is the same as `sync`. */
  wake(): Promise<Synced>;
  /** Stop the background work. The node stays open. */
  close(): Promise<void>;
}

/**
 * Start sharing for one app. `app` is your app's id, the same for everyone. `every` is the
 * time between two syncs in milliseconds, by default 2000. With 0, nothing syncs until you call
 * `sync`, so your app chooses when, and `join` resolves after a `sync` that brought the answer.
 */
export function openPeople(node: LastDBNode, options: {
  app: string;
  every?: number;
  /** Off by default. When on, mailbox reads are frequent only while a reply is expected. */
  adaptiveChecks?: boolean;
  /** Shorter waits for a proof. Leave this out in an app. */
  checkTimes?: Record<string, number>;
}): Promise<People>;

/** The parts of a share link, found in any text that has one, or null. */
export function readLink(text: string): { owner: string; database: string; secret: string } | null;
