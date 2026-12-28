// One thread of the node. The page starts one of these as the node's first thread, and one
// more each time the node asks for a thread. All of them share one memory.
//
// This file supplies what the module imports: the WASI calls (files go to the file-system
// worker; clock, random bytes and sleeping are answered here), the call that starts a
// thread, and the four network calls.
'use strict';

const BROWSER_HEADERS = new Set(['user-agent', 'content-length', 'host', 'connection', 'accept-encoding', 'origin', 'referer', 'cookie', 'date', 'te', 'trailer', 'transfer-encoding', 'upgrade', 'via', 'keep-alive', 'expect']);

let memory, exportsOf, fsPort, clockBase, env, counters, label, trace;
const reply = new SharedArrayBuffer(64);
const replyFlags = new Int32Array(reply), replyValues = new Float64Array(reply, 8, 2);
const nap = new Int32Array(new SharedArrayBuffer(4));
const decoder = new TextDecoder(), encoder = new TextEncoder();
const lineBuffers = { 1: '', 2: '' };

// A thread's view of the shared memory can be shorter than what another thread has grown it
// to. grow(0) brings this thread's view up to date before a read or a write.
const held = () => { memory.grow(0); return memory.buffer; };
const dv = () => new DataView(held());
const bytes = (ptr, len) => new Uint8Array(held(), ptr, len);
const text = (ptr, len) => decoder.decode(bytes(ptr, len).slice());
const big = (value) => Number(value);

/** Ask the file-system worker and sleep until it answers. Returns the errno. */
function fs(op, ...args) {
  Atomics.store(replyFlags, 0, 0);
  fsPort.postMessage([reply, op, ...args]);
  // Looks again after each wake: the wake-up of the last answer can come after this thread has
  // read that answer and asked the next thing, and then there is no answer to this one yet.
  while (Atomics.load(replyFlags, 0) === 0) Atomics.wait(replyFlags, 0, 0);
  return Atomics.load(replyFlags, 1);
}
function fsValue(out, op, ...args) {
  const errno = fs(op, ...args);
  if (errno === 0) dv().setUint32(out, replyValues[0], true);
  return errno;
}
function fsValue64(out, op, ...args) {
  const errno = fs(op, ...args);
  if (errno === 0) dv().setBigUint64(out, BigInt(replyValues[0]), true);
  return errno;
}

function say(fd, chunk) {
  lineBuffers[fd] += chunk;
  let cut;
  while ((cut = lineBuffers[fd].indexOf('\n')) >= 0) {
    const line = lineBuffers[fd].slice(0, cut);
    lineBuffers[fd] = lineBuffers[fd].slice(cut + 1);
    self.postMessage({ log: (fd === 2 ? 'stderr ' : 'stdout ') + label + ': ' + line });
  }
}

const now = () => (performance.timeOrigin - clockBase) + performance.now();
const environ = () => Object.entries(env).map(([key, value]) => encoder.encode(key + '=' + value + '\0'));

const wasi = {
  clock_time_get(id, precision, out) {
    const ms = id === 0 ? performance.timeOrigin + performance.now() : now();
    dv().setBigUint64(out, BigInt(Math.round(ms * 1000)) * 1000n, true);
    return 0;
  },
  environ_sizes_get(countOut, sizeOut) {
    const list = environ();
    dv().setUint32(countOut, list.length, true);
    dv().setUint32(sizeOut, list.reduce((sum, item) => sum + item.length, 0), true);
    return 0;
  },
  environ_get(pointers, buffer) {
    for (const item of environ()) {
      dv().setUint32(pointers, buffer, true);
      bytes(buffer, item.length).set(item);
      pointers += 4; buffer += item.length;
    }
    return 0;
  },
  fd_close: (fd) => fs('close', fd),
  fd_fdstat_get(fd, out) {
    if (fd > 2) return fs('fdstat', fd, out);
    bytes(out, 24).fill(0);
    dv().setUint8(out, 2);
    dv().setBigUint64(out + 8, 0x1fffffffn, true);
    return 0;
  },
  fd_filestat_get(fd, out) {
    if (fd > 2) return fs('fstat', fd, out);
    bytes(out, 64).fill(0);
    dv().setUint8(out + 16, 2);
    return 0;
  },
  fd_fdstat_set_flags: (fd, flags) => fs('setflags', fd, flags),
  fd_filestat_set_size: (fd, size) => fs('ftruncate', fd, big(size)),
  fd_pread: (fd, iovs, count, offset, out) => fsValue(out, 'pread', fd, iovs, count, big(offset)),
  fd_pwrite: (fd, iovs, count, offset, out) => fsValue(out, 'pwrite', fd, iovs, count, big(offset)),
  fd_prestat_get(fd, out) {
    if (fd !== 3) return 8;
    dv().setUint8(out, 0);
    dv().setUint32(out + 4, 1, true);
    return 0;
  },
  fd_prestat_dir_name(fd, out, len) {
    if (fd !== 3) return 8;
    if (len >= 1) bytes(out, 1)[0] = 47;
    return 0;
  },
  fd_read(fd, iovs, count, out) {
    if (fd > 2) return fsValue(out, 'read', fd, iovs, count);
    dv().setUint32(out, 0, true);
    return 0;
  },
  fd_readdir: (fd, buffer, len, cookie, out) => fsValue(out, 'readdir', fd, buffer, len, big(cookie)),
  fd_seek: (fd, offset, whence, out) => fsValue64(out, 'seek', fd, big(offset), whence),
  fd_sync: (fd) => (fd > 2 ? fs('sync', fd) : 0),
  fd_write(fd, iovs, count, out) {
    if (fd > 2) return fsValue(out, 'write', fd, iovs, count);
    let total = 0;
    for (let i = 0; i < count; i++) {
      const ptr = dv().getUint32(iovs + i * 8, true), len = dv().getUint32(iovs + i * 8 + 4, true);
      say(fd === 2 ? 2 : 1, text(ptr, len));
      total += len;
    }
    dv().setUint32(out, total, true);
    return 0;
  },
  path_create_directory: (fd, path, len) => fs('mkdir', fd, text(path, len)),
  path_filestat_get: (fd, flags, path, len, out) => fs('stat', fd, text(path, len), out),
  path_link: (fd, flags, path, len, toFd, toPath, toLen) => fs('link', fd, text(path, len), toFd, text(toPath, toLen)),
  path_open: (fd, dirflags, path, len, oflags, rights, inheriting, fdflags, out) =>
    fsValue(out, 'open', fd, text(path, len), oflags, fdflags),
  path_readlink: (fd, path, len) => fs('readlink', fd, text(path, len)),
  path_remove_directory: (fd, path, len) => fs('rmdir', fd, text(path, len)),
  path_rename: (fd, path, len, toFd, toPath, toLen) => fs('rename', fd, text(path, len), toFd, text(toPath, toLen)),
  path_unlink_file: (fd, path, len) => fs('unlink', fd, text(path, len)),
  // Only sleeping is supported: every request is a timer, and the shortest one ends the call.
  poll_oneoff(requests, events, count, out) {
    Atomics.add(counters, 1, 1);
    let wait = Infinity;
    for (let i = 0; i < count; i++) {
      const at = requests + i * 48;
      if (dv().getUint8(at + 8) !== 0) continue;
      let ms = Number(dv().getBigUint64(at + 24, true)) / 1e6;
      if (dv().getUint16(at + 40, true) & 1) {
        const clock = dv().getUint32(at + 16, true);
        ms -= clock === 0 ? performance.timeOrigin + performance.now() : now();
      }
      wait = Math.min(wait, Math.max(0, ms));
    }
    if (trace) {
      const frames = (new Error().stack || '').split('\n').slice(2, 14).map((line) => line.trim().replace(/^at /, '').replace(/ \(.*$/, ''));
      self.postMessage({ log: 'sleep ' + label + ' ' + wait.toFixed(1) + ' ms: ' + frames.join(' < ') });
    }
    if (wait > 0 && wait !== Infinity) Atomics.wait(nap, 0, 0, wait);
    for (let i = 0; i < count; i++) {
      const at = requests + i * 48, to = events + i * 32;
      bytes(to, 32).fill(0);
      dv().setBigUint64(to, dv().getBigUint64(at, true), true);
      const kind = dv().getUint8(at + 8);
      dv().setUint16(to + 8, kind === 0 ? 0 : 58, true);
      dv().setUint8(to + 10, kind);
    }
    dv().setUint32(out, count, true);
    return 0;
  },
  proc_exit(code) { throw new Error('the node asked to exit with code ' + code); },
  random_get(out, len) {
    for (let done = 0; done < len;) {
      const part = new Uint8Array(Math.min(65536, len - done));
      crypto.getRandomValues(part);
      bytes(out + done, part.length).set(part);
      done += part.length;
    }
    return 0;
  },
  sched_yield: () => 0,
};

// A thread is a worker the page starts. The page is never blocked, so the new thread comes
// up while the caller carries on. Thread ids come from a counter every worker shares.
const threads = {
  'thread-spawn'(arg) {
    const tid = Atomics.add(counters, 0, 1) + 1;
    self.postMessage({ spawn: { tid, arg } });
    return tid;
  },
};

// Network: the whole request runs here and the answer is kept until the node has read it.
const answers = new Map();
let nextAnswer = 1;
const network = {
  http_open(head, headLen, body, bodyLen) {
    const request = JSON.parse(text(head, headLen));
    const xhr = new XMLHttpRequest();
    try {
      xhr.open(request.method, request.url, false);
      xhr.responseType = 'arraybuffer';
      // The node's limit for the whole request. A worker may set one on a request it waits for.
      if (request.timeout_ms) xhr.timeout = request.timeout_ms;
      const refused = [];
      for (const [name, value] of request.headers) {
        // The browser sets these itself, and logs an error when a page tries to.
        if (BROWSER_HEADERS.has(name.toLowerCase())) continue;
        try { xhr.setRequestHeader(name, value); } catch (error) { refused.push(name); }
      }
      if (trace) self.postMessage({ log: 'request ' + request.method + ' ' + request.url + ' headers: ' + request.headers.map(([name, value]) => name + '(' + value.length + ')').join(', ') + (refused.length ? '; the browser refused: ' + refused.join(', ') : '') });
      const started = performance.now();
      xhr.send(bodyLen ? bytes(body, bodyLen).slice() : null);
      self.postMessage({ net: { method: request.method, url: request.url, status: xhr.status, ms: performance.now() - started, sent: bodyLen, got: xhr.response ? xhr.response.byteLength : 0 } });
    } catch (error) {
      self.postMessage({ net: { method: request.method, url: request.url, status: 0, error: String(error) } });
      return error.name === 'TimeoutError' ? -2 : -1;
    }
    if (xhr.status === 0) return -1;
    if (trace && xhr.status >= 400) self.postMessage({ log: 'answer ' + xhr.status + ': ' + decoder.decode(new Uint8Array(xhr.response || new ArrayBuffer(0)).slice(0, 300)) });
    const headers = xhr.getAllResponseHeaders().trim().split(/\r?\n/).filter(Boolean).map((line) => {
      const cut = line.indexOf(':');
      return [line.slice(0, cut).trim(), line.slice(cut + 1).trim()];
    });
    const id = nextAnswer++;
    answers.set(id, {
      head: encoder.encode(JSON.stringify({ status: xhr.status, url: xhr.responseURL || request.url, headers })),
      body: new Uint8Array(xhr.response || new ArrayBuffer(0)),
      at: 0,
    });
    return id;
  },
  http_head(id, out, cap) {
    const answer = answers.get(id);
    if (!answer) return -3;
    if (answer.head.length <= cap) bytes(out, answer.head.length).set(answer.head);
    return answer.head.length;
  },
  http_read(id, out, cap) {
    const answer = answers.get(id);
    if (!answer) return -3;
    const n = Math.min(cap, answer.body.length - answer.at);
    bytes(out, n).set(answer.body.subarray(answer.at, answer.at + n));
    answer.at += n;
    return n;
  },
  http_close(id) { answers.delete(id); },
};

function call(request) {
  const input = encoder.encode(JSON.stringify(request));
  const ptr = exportsOf.tab_alloc(input.length);
  bytes(ptr, input.length).set(input);
  const out = exportsOf.tab_call(ptr, input.length);
  const len = dv().getUint32(out, true);
  const answer = JSON.parse(text(out + 4, len));
  exportsOf.tab_free(out, len + 4);
  exportsOf.tab_free(ptr, input.length);
  return answer;
}

self.onmessage = (event) => {
  const message = event.data;
  if (message.start) {
    const start = message.start;
    ({ memory, clockBase, env, counters, trace } = start);
    fsPort = start.fsPort;
    label = start.tid ? 'thread ' + start.tid : 'first thread';
    try {
      const imports = { env: { memory }, wasi_snapshot_preview1: wasi, wasi: threads, lastdb_host: network };
      // A call this page does not implement answers "not supported" and says so once.
      for (const wanted of WebAssembly.Module.imports(start.module)) {
        if (wanted.kind !== 'function' || (imports[wanted.module] || {})[wanted.name]) continue;
        let told = false;
        (imports[wanted.module] = imports[wanted.module] || {})[wanted.name] = () => {
          if (!told) { told = true; self.postMessage({ log: 'not implemented: ' + wanted.module + '.' + wanted.name }); }
          return 52;
        };
      }
      const instance = new WebAssembly.Instance(start.module, imports);
      exportsOf = instance.exports;
      if (start.tid) {
        exportsOf.wasi_thread_start(start.tid, start.arg);
        self.postMessage({ ended: start.tid });
        self.close();
      } else {
        exportsOf._initialize();
        self.postMessage({ ready: true });
      }
    } catch (error) {
      self.postMessage({ failed: label + ': ' + (error && error.stack || error) });
    }
  } else if (message.call) {
    const started = performance.now();
    try {
      const answer = call(message.call);
      self.postMessage({ answer, id: message.id, ms: performance.now() - started });
    } catch (error) {
      self.postMessage({ answer: { error: 'the node stopped: ' + (error && error.stack || error) }, id: message.id, ms: performance.now() - started });
    }
  }
};
