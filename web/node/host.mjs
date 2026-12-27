// The page's side of the node. It downloads and compiles the module once, makes the shared
// memory, and starts the workers: one for files, one for the node's first thread, and one
// for every thread the node asks for. The page itself never blocks.

/** The memory size the module asks for, read from its import section. */
function memoryLimits(buffer) {
  const data = new Uint8Array(buffer);
  let at = 8;
  const leb = () => { let value = 0, shift = 0, byte; do { byte = data[at++]; value += (byte & 0x7f) * 2 ** shift; shift += 7; } while (byte & 0x80); return value; };
  const skipName = () => { const len = leb(); at += len; };
  while (at < data.length) {
    const id = data[at++], size = leb(), end = at + size;
    if (id === 2) {
      for (let count = leb(); count > 0; count--) {
        skipName(); skipName();
        const kind = data[at++];
        if (kind === 0) leb();
        else if (kind === 1) { at++; const flags = leb(); leb(); if (flags & 1) leb(); }
        else if (kind === 2) { const flags = leb(), initial = leb(); return { initial, maximum: flags & 1 ? leb() : 65536 }; }
        else if (kind === 3) at += 2;
      }
    }
    at = end;
  }
  throw new Error('the module imports no memory');
}

export async function startNode(options) {
  const { wasmUrl = 'lastdb.wasm', base = '', home = 'lastdb-home', files = 'opfs', env = {}, trace = false, onLog = () => {} } = options || {};
  if (!self.crossOriginIsolated) throw new Error('this page is not cross-origin isolated, so it cannot share memory between threads');
  const timings = {};
  let mark = performance.now();
  const response = await fetch(wasmUrl);
  const buffer = await response.arrayBuffer();
  timings.downloadMs = performance.now() - mark; timings.moduleBytes = buffer.byteLength;
  mark = performance.now();
  const module = await WebAssembly.compile(buffer);
  timings.compileMs = performance.now() - mark;
  const limits = memoryLimits(buffer);
  const memory = new WebAssembly.Memory({ initial: limits.initial, maximum: limits.maximum, shared: true });
  const counters = new Int32Array(new SharedArrayBuffer(16));
  const clockBase = performance.timeOrigin;
  const net = [], threads = new Map();
  let threadsStarted = 0, failed = null;

  mark = performance.now();
  const fsWorker = new Worker(base + 'fs-worker.js');
  const fsWaiting = new Map();
  let fsAsk = 1;
  const fsReady = new Promise((resolve, reject) => {
    fsWorker.onerror = (event) => { fsWorker.terminate(); reject(new Error(`fs-worker.js did not start: ${event.message || 'it could not be loaded'}`)); };
    fsWorker.onmessage = (event) => {
      const message = event.data;
      if ('ready' in message) message.ready ? resolve(message) : reject(new Error(message.error));
      else if (message.log) onLog(message.log);
      else if (message.id && fsWaiting.has(message.id)) { fsWaiting.get(message.id)(message); fsWaiting.delete(message.id); }
    };
  });
  fsWorker.postMessage({ init: { memory, home, mode: files } });
  const fsInfo = await fsReady;
  timings.filesMs = performance.now() - mark; timings.filesFound = fsInfo.files;
  const askFs = (message) => new Promise((resolve) => { const id = fsAsk++; fsWaiting.set(id, resolve); fsWorker.postMessage({ ...message, id }); });

  const waiting = new Map();
  let nextCall = 1;
  // A node that failed answers nothing more, so everyone who waits for it hears that.
  let startFailed = () => {};
  function fail(reason) {
    failed = reason;
    onLog('FAILED ' + reason);
    startFailed(new Error(reason));
    for (const done of waiting.values()) done({ answer: { error: reason }, ms: 0 });
    waiting.clear();
  }
  function stop() { if (first) first.terminate(); for (const worker of threads.values()) worker.terminate(); fsWorker.terminate(); }
  function startWorker(extra, onReady) {
    const worker = new Worker(base + 'worker.js');
    const channel = new MessageChannel();
    fsWorker.postMessage({ port: channel.port2 }, [channel.port2]);
    worker.onmessage = (event) => {
      const message = event.data;
      if (message.spawn) {
        threadsStarted++;
        threads.set(message.spawn.tid, startWorker(message.spawn));
      } else if (message.ended) threads.delete(message.ended);
      else if (message.log) onLog(message.log);
      else if (message.net) { net.push(message.net); if (net.length > 300) net.shift(); }
      else if (message.failed) fail(message.failed);
      else if (message.ready) onReady();
      else if ('answer' in message) { const done = waiting.get(message.id); waiting.delete(message.id); if (done) done(message); }
    };
    worker.onerror = (event) => fail(`worker.js stopped: ${event.message || 'it could not be loaded'}`);
    worker.postMessage({ start: { module, memory, counters, clockBase, env, trace, fsPort: channel.port1, ...extra } }, [channel.port1]);
    return worker;
  }

  mark = performance.now();
  let first;
  try {
    await new Promise((resolve, reject) => { startFailed = reject; first = startWorker({}, resolve); });
  } catch (error) {
    stop();
    throw error;
  }
  // From here a failure of the file worker is a failure of the node.
  fsWorker.onerror = (event) => fail(`fs-worker.js stopped: ${event.message}`);
  timings.startMs = performance.now() - mark;

  return {
    timings,
    /** Send one request to the node. Resolves with { ok | error, ms }. */
    call(request) {
      if (failed) return Promise.resolve({ error: failed, ms: 0 });
      return new Promise((resolve) => {
        const id = nextCall++;
        waiting.set(id, (message) => resolve({ ...message.answer, ms: message.ms }));
        first.postMessage({ call: request, id });
      });
    },
    fileStats: (reset) => askFs({ stats: true, reset: !!reset }),
    fileTree: async () => (await askFs({ tree: true })).tree,
    state: () => ({ liveThreads: threads.size, threadsStarted, memoryMB: memory.buffer.byteLength / 1048576, sleeps: Atomics.load(counters, 1), net: net.slice(), failed }),
    stop,
  };
}

/** Delete a home from the browser's private file system. No node may be running on it. */
export async function wipeHome(home = 'lastdb-home') {
  const top = await navigator.storage.getDirectory();
  await top.removeEntry(home, { recursive: true }).catch(() => {});
  await top.removeEntry(home + '.gone', { recursive: true }).catch(() => {});
}
