// A LastDB node inside this web page. Its key and records are in the browser's private
// storage for this site, and nothing has to be installed.
import { startNode } from './node/host.mjs';

const CLOUD = 'https://api.lastdb.com';

/** Start the LastDB of this page, or make a new one the first time. */
export async function openLastDB({ name = 'lastdb', relay = CLOUD, env, base = new URL('./node/', import.meta.url).href } = {}) {
  const release = await onlyTab(`lastdb-node:${name}`);
  const cloud = relay === CLOUD || !!env?.LASTDB_DEV_ENVIRONMENTS_JSON;
  const local = cloud ? {} : {
    LASTDB_ENV: 'dev', LASTDB_TELEMETRY: 'off',
    LASTDB_DEV_LOCAL_RELAY: '1', LASTDB_RELAY_URL: relay,
  };
  let host;
  try {
    host = await startNode({ wasmUrl: `${base}lastdb.wasm`, base, home: name, env: { ...local, ...env } });
    const opened = await host.call({ op: 'open', dir: '/home', relay });
    if (opened.error !== undefined) throw new Error(opened.error);
  } catch (error) {
    if (host) host.stop();
    release();
    throw error;
  }

  // LastDB Cloud has to know this node's key before it takes anything from it. That needs a
  // network, and the records on this device do not, so it is done with the first sync.
  let known = !cloud;
  async function call(request) {
    if (!known && request.op === 'sync') {
      const joined = await host.call({ op: 'connect_cloud' });
      if (joined.error !== undefined) return joined;
      known = true;
    }
    return host.call(request);
  }

  // Safari keeps a page it leaves, with the node's files open, and the next page could not
  // open them. So the node stops with the page, and a page that comes back starts again.
  const stop = () => {
    host.stop();
    release();
  };
  addEventListener('pagehide', stop);
  addEventListener('pageshow', (event) => { if (event.persisted) location.reload(); });

  return {
    call,
    async close() {
      removeEventListener('pagehide', stop);
      await host.call({ op: 'close' });
      stop();
    },
  };
}

// The node's files can be open in one place at a time.
function onlyTab(name) {
  return new Promise((resolve, reject) => {
    navigator.locks.request(name, { ifAvailable: true }, (held) => {
      if (!held) {
        reject(new Error('LastDB is already running in another tab of this site'));
        return null;
      }
      return new Promise((done) => resolve(done));
    }).catch(reject);
  });
}
