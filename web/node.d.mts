import type { LastDBNode } from './index.mjs';

/**
 * Start the LastDB of this web page, or make a new one the first time. One tab of a site runs
 * it at a time. The page has to be cross-origin isolated.
 */
export function openLastDB(options?: {
  /** The name of its folder in the browser's storage. */
  name?: string;
  /** LastDB Cloud, unless you name a relay of your own. */
  relay?: string;
  env?: Record<string, string>;
  /** Where this library's `node/` folder is served, when a bundler moved it. */
  base?: string;
}): Promise<LastDBNode & { close(): Promise<void> }>;
