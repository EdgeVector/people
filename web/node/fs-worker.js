// The file system the node sees. One worker owns it, so every thread of the node shares
// one view. Names and sizes are kept in memory; file contents live in the browser's
// private file system (OPFS) and are read and written in place, or in memory when the
// page asks for that.
//
// A thread asks by posting [reply buffer, operation, arguments...] and then sleeps on the
// reply buffer. Bytes move straight between the file and the node's own memory.
'use strict';

const E = { OK: 0, BADF: 8, EXIST: 20, INVAL: 28, IO: 29, ISDIR: 31, NOENT: 44, NOTDIR: 54, NOTEMPTY: 55, NOTSUP: 58 };
const DIR = 3, FILE = 4;
const IDLE_HANDLES = 48;

let memory, mode, home, grave, graveCount = 0, inoCount = 1;
let root;
const fds = new Map();
let nextFd = 4;
const idle = new Set();
const stats = {};
let sharedOk = true;

const dv = () => new DataView(memory.buffer);
const u8 = (ptr, len) => new Uint8Array(memory.buffer, ptr, len);

function dirNode(name, parent, handle) {
  return { kind: DIR, name, parent, handle, children: new Map(), ino: inoCount++, mtime: Date.now() };
}
function fileNode(name, parent, handle, size, mtime) {
  return { kind: FILE, name, parent, handle, size, mtime, ino: inoCount++, opens: 0, sync: null, mem: null, gone: null };
}

async function walk(node) {
  for await (const [name, handle] of node.handle.entries()) {
    if (handle.kind === 'directory') {
      const child = dirNode(name, node, handle);
      node.children.set(name, child);
      await walk(child);
    } else {
      const file = await handle.getFile();
      node.children.set(name, fileNode(name, node, handle, file.size, file.lastModified));
    }
  }
}

async function init(options) {
  memory = options.memory;
  mode = options.mode;
  if (mode === 'opfs') {
    const top = await navigator.storage.getDirectory();
    home = await top.getDirectoryHandle(options.home, { create: true });
    // Files that were removed while still open wait here. Nothing in it survives a start.
    await top.removeEntry(options.home + '.gone', { recursive: true }).catch(() => {});
    grave = await top.getDirectoryHandle(options.home + '.gone', { create: true });
    root = dirNode('', null, home);
    await walk(root);
  } else {
    root = dirNode('', null, null);
  }
  fds.set(3, { node: root, pos: 0, append: false });
  let files = 0;
  (function count(n) { for (const c of n.children.values()) c.kind === DIR ? count(c) : files++; })(root);
  return files;
}

// ---- file contents -------------------------------------------------------------------

async function ensureOpen(node) {
  if (mode !== 'opfs') { if (!node.mem) node.mem = new Uint8Array(0); return; }
  idle.delete(node);
  if (!node.sync) node.sync = await node.handle.createSyncAccessHandle();
}
function closeStore(node) {
  if (node.sync) { node.sync.close(); node.sync = null; }
  idle.delete(node);
}
function release(node) {
  if (mode !== 'opfs' || !node.sync) return;
  idle.add(node);
  if (idle.size > IDLE_HANDLES) closeStore(idle.values().next().value);
}
function readAt(node, ptr, len, at) {
  if (at >= node.size) return 0;
  len = Math.min(len, node.size - at);
  if (mode !== 'opfs') { u8(ptr, len).set(node.mem.subarray(at, at + len)); return len; }
  if (sharedOk) {
    try { return node.sync.read(u8(ptr, len), { at }); } catch (error) { if (!(error instanceof TypeError)) throw error; sharedOk = false; }
  }
  const copy = new Uint8Array(len);
  const n = node.sync.read(copy, { at });
  u8(ptr, n).set(copy.subarray(0, n));
  return n;
}
function writeAt(node, ptr, len, at) {
  let n = len;
  if (mode !== 'opfs') {
    if (at + len > node.mem.length) {
      const bigger = new Uint8Array(Math.max(at + len, node.mem.length * 2, 4096));
      bigger.set(node.mem.subarray(0, node.size));
      node.mem = bigger;
    }
    node.mem.set(u8(ptr, len), at);
  } else if (sharedOk) {
    try { n = node.sync.write(u8(ptr, len), { at }); } catch (error) { if (!(error instanceof TypeError)) throw error; sharedOk = false; n = node.sync.write(u8(ptr, len).slice(), { at }); }
  } else {
    n = node.sync.write(u8(ptr, len).slice(), { at });
  }
  node.size = Math.max(node.size, at + n);
  node.mtime = Date.now();
  return n;
}
function truncate(node, size) {
  if (mode !== 'opfs') {
    if (size > node.mem.length) { const bigger = new Uint8Array(size); bigger.set(node.mem.subarray(0, node.size)); node.mem = bigger; }
    else node.mem.fill(0, size, node.size);
  } else node.sync.truncate(size);
  node.size = size;
  node.mtime = Date.now();
}

// ---- names ---------------------------------------------------------------------------

/** Walk `path` from `base`. Returns the parent directory, the last name, and the node there if any. */
function resolve(base, path) {
  let at = path.startsWith('/') ? root : base;
  const parts = [];
  for (const part of path.split('/')) {
    if (part === '' || part === '.') continue;
    parts.push(part);
  }
  if (at.kind !== DIR) return { errno: E.NOTDIR };
  let parent = null, name = '';
  for (let i = 0; i < parts.length; i++) {
    const part = parts[i];
    if (at === null) return { errno: E.NOENT };
    if (at.kind !== DIR) return { errno: E.NOTDIR };
    if (part === '..') { at = at.parent || at; parent = null; name = ''; continue; }
    parent = at; name = part;
    at = at.children.get(part) || null;
  }
  if (parent === null) return { errno: 0, parent: at.parent, name: at.name, node: at };
  return { errno: 0, parent, name, node: at };
}

async function removeFile(node) {
  node.parent.children.delete(node.name);
  if (mode !== 'opfs') { if (node.opens === 0) node.mem = null; return; }
  if (node.opens === 0) {
    closeStore(node);
    await node.parent.handle.removeEntry(node.name);
    return;
  }
  // Still open somewhere: park it out of the way and delete it at the last close.
  closeStore(node);
  const parked = String(graveCount++);
  await node.handle.move(grave, parked);
  node.gone = parked;
  node.sync = await node.handle.createSyncAccessHandle();
}

async function moveFile(node, toDir, toName) {
  const wasOpen = !!node.sync && node.opens > 0;
  if (mode === 'opfs') {
    if (node.sync) { node.sync.flush(); closeStore(node); }
    await node.handle.move(toDir.handle, toName);
  }
  node.parent.children.delete(node.name);
  node.parent = toDir; node.name = toName;
  toDir.children.set(toName, node);
  if (wasOpen) node.sync = await node.handle.createSyncAccessHandle();
}

async function moveDir(node, toDir, toName) {
  let fresh = null;
  if (mode === 'opfs') fresh = await toDir.handle.getDirectoryHandle(toName, { create: true });
  const old = { parent: node.parent, name: node.name };
  const target = dirNode(toName, toDir, fresh);
  for (const child of [...node.children.values()]) {
    if (child.kind === DIR) await moveDir(child, target, child.name);
    else await moveFile(child, target, child.name);
  }
  if (mode === 'opfs') await old.parent.handle.removeEntry(old.name);
  old.parent.children.delete(old.name);
  node.parent = toDir; node.name = toName; node.handle = fresh; node.children = target.children;
  for (const child of node.children.values()) child.parent = node;
  toDir.children.set(toName, node);
}

function writeStat(ptr, node) {
  const view = dv();
  u8(ptr, 64).fill(0);
  view.setBigUint64(ptr + 8, BigInt(node.ino), true);
  view.setUint8(ptr + 16, node.kind);
  view.setBigUint64(ptr + 24, 1n, true);
  view.setBigUint64(ptr + 32, BigInt(node.kind === FILE ? node.size : 0), true);
  const time = BigInt(Math.round(node.mtime)) * 1000000n;
  view.setBigUint64(ptr + 40, time, true);
  view.setBigUint64(ptr + 48, time, true);
  view.setBigUint64(ptr + 56, time, true);
}

function eachIovec(iovs, count, each) {
  const view = dv();
  let total = 0;
  for (let i = 0; i < count; i++) {
    const ptr = view.getUint32(iovs + i * 8, true), len = view.getUint32(iovs + i * 8 + 4, true);
    if (len === 0) continue;
    const n = each(ptr, len, total);
    total += n;
    if (n < len) break;
  }
  return total;
}

// ---- operations ----------------------------------------------------------------------
// Each returns an errno, or [errno, result].

const ops = {
  async open(fd, path, oflags, fdflags) {
    const from = fds.get(fd);
    if (!from) return E.BADF;
    const hit = resolve(from.node, path);
    if (hit.errno) return hit.errno;
    const creat = oflags & 1, directory = oflags & 2, excl = oflags & 4, trunc = oflags & 8;
    let node = hit.node;
    if (node) {
      if (creat && excl) return E.EXIST;
      if (node.kind === DIR && trunc) return E.ISDIR;
      if (node.kind === FILE && directory) return E.NOTDIR;
    } else {
      if (!creat) return E.NOENT;
      if (directory) return E.INVAL;
      let handle = null;
      if (mode === 'opfs') handle = await hit.parent.handle.getFileHandle(hit.name, { create: true });
      node = fileNode(hit.name, hit.parent, handle, 0, Date.now());
      hit.parent.children.set(hit.name, node);
      hit.parent.mtime = Date.now();
    }
    if (node.kind === FILE) {
      await ensureOpen(node);
      node.opens++;
      if (trunc && node.size > 0) truncate(node, 0);
    }
    const opened = nextFd++;
    fds.set(opened, { node, pos: 0, append: !!(fdflags & 1) });
    return [0, opened];
  },
  async close(fd) {
    const entry = fds.get(fd);
    if (!entry || fd === 3) return E.BADF;
    fds.delete(fd);
    const node = entry.node;
    if (node.kind !== FILE) return 0;
    if (--node.opens > 0) return 0;
    if (node.gone !== null) {
      closeStore(node);
      await grave.removeEntry(node.gone).catch(() => {});
    } else if (node.parent === null || node.parent.children.get(node.name) !== node) {
      node.mem = null;
    } else release(node);
    return 0;
  },
  fdstat(fd, ptr) {
    const entry = fds.get(fd);
    if (!entry) return E.BADF;
    const view = dv();
    u8(ptr, 24).fill(0);
    view.setUint8(ptr, entry.node.kind);
    view.setUint16(ptr + 2, entry.append ? 1 : 0, true);
    view.setBigUint64(ptr + 8, 0x1fffffffn, true);
    view.setBigUint64(ptr + 16, 0x1fffffffn, true);
    return 0;
  },
  setflags(fd, flags) {
    const entry = fds.get(fd);
    if (!entry) return E.BADF;
    entry.append = !!(flags & 1);
    return 0;
  },
  fstat(fd, ptr) {
    const entry = fds.get(fd);
    if (!entry) return E.BADF;
    writeStat(ptr, entry.node);
    return 0;
  },
  stat(fd, path, ptr) {
    const from = fds.get(fd);
    if (!from) return E.BADF;
    const hit = resolve(from.node, path);
    if (hit.errno) return hit.errno;
    if (!hit.node) return E.NOENT;
    writeStat(ptr, hit.node);
    return 0;
  },
  ftruncate(fd, size) {
    const entry = fds.get(fd);
    if (!entry) return E.BADF;
    if (entry.node.kind !== FILE) return E.ISDIR;
    truncate(entry.node, size);
    return 0;
  },
  pread(fd, iovs, count, offset) {
    const entry = fds.get(fd);
    if (!entry) return E.BADF;
    if (entry.node.kind !== FILE) return E.ISDIR;
    return [0, eachIovec(iovs, count, (ptr, len, done) => readAt(entry.node, ptr, len, offset + done))];
  },
  read(fd, iovs, count) {
    const entry = fds.get(fd);
    if (!entry) return E.BADF;
    if (entry.node.kind !== FILE) return E.ISDIR;
    const n = eachIovec(iovs, count, (ptr, len, done) => readAt(entry.node, ptr, len, entry.pos + done));
    entry.pos += n;
    return [0, n];
  },
  pwrite(fd, iovs, count, offset) {
    const entry = fds.get(fd);
    if (!entry) return E.BADF;
    if (entry.node.kind !== FILE) return E.ISDIR;
    return [0, eachIovec(iovs, count, (ptr, len, done) => writeAt(entry.node, ptr, len, offset + done))];
  },
  write(fd, iovs, count) {
    const entry = fds.get(fd);
    if (!entry) return E.BADF;
    if (entry.node.kind !== FILE) return E.ISDIR;
    if (entry.append) entry.pos = entry.node.size;
    const n = eachIovec(iovs, count, (ptr, len, done) => writeAt(entry.node, ptr, len, entry.pos + done));
    entry.pos += n;
    return [0, n];
  },
  seek(fd, offset, whence) {
    const entry = fds.get(fd);
    if (!entry) return E.BADF;
    const base = whence === 0 ? 0 : whence === 1 ? entry.pos : (entry.node.kind === FILE ? entry.node.size : 0);
    if (base + offset < 0) return E.INVAL;
    entry.pos = base + offset;
    return [0, entry.pos];
  },
  sync(fd) {
    const entry = fds.get(fd);
    if (!entry) return E.BADF;
    if (entry.node.sync) entry.node.sync.flush();
    return 0;
  },
  readdir(fd, buf, len, cookie) {
    const entry = fds.get(fd);
    if (!entry) return E.BADF;
    if (entry.node.kind !== DIR) return E.NOTDIR;
    const view = dv(), encoder = new TextEncoder();
    const list = [['.', entry.node], ['..', entry.node.parent || entry.node], ...entry.node.children];
    let used = 0;
    for (let i = cookie; i < list.length && used < len; i++) {
      const name = encoder.encode(list[i][0]);
      const record = new Uint8Array(24 + name.length), fields = new DataView(record.buffer);
      fields.setBigUint64(0, BigInt(i + 1), true);
      fields.setBigUint64(8, BigInt(list[i][1].ino), true);
      fields.setUint32(16, name.length, true);
      fields.setUint8(20, list[i][1].kind);
      record.set(name, 24);
      const fit = Math.min(record.length, len - used);
      u8(buf + used, fit).set(record.subarray(0, fit));
      used += fit;
    }
    return [0, used];
  },
  async mkdir(fd, path) {
    const from = fds.get(fd);
    if (!from) return E.BADF;
    const hit = resolve(from.node, path);
    if (hit.errno) return hit.errno;
    if (hit.node) return E.EXIST;
    let handle = null;
    if (mode === 'opfs') handle = await hit.parent.handle.getDirectoryHandle(hit.name, { create: true });
    hit.parent.children.set(hit.name, dirNode(hit.name, hit.parent, handle));
    hit.parent.mtime = Date.now();
    return 0;
  },
  async rmdir(fd, path) {
    const from = fds.get(fd);
    if (!from) return E.BADF;
    const hit = resolve(from.node, path);
    if (hit.errno) return hit.errno;
    if (!hit.node) return E.NOENT;
    if (hit.node.kind !== DIR) return E.NOTDIR;
    if (hit.node.children.size) return E.NOTEMPTY;
    if (hit.node === root) return E.INVAL;
    if (mode === 'opfs') await hit.parent.handle.removeEntry(hit.name);
    hit.parent.children.delete(hit.name);
    hit.node.parent = null;
    return 0;
  },
  async unlink(fd, path) {
    const from = fds.get(fd);
    if (!from) return E.BADF;
    const hit = resolve(from.node, path);
    if (hit.errno) return hit.errno;
    if (!hit.node) return E.NOENT;
    if (hit.node.kind === DIR) return E.ISDIR;
    await removeFile(hit.node);
    return 0;
  },
  async rename(fd, path, toFd, toPath) {
    const from = fds.get(fd), to = fds.get(toFd);
    if (!from || !to) return E.BADF;
    const src = resolve(from.node, path), dst = resolve(to.node, toPath);
    if (src.errno || dst.errno) return src.errno || dst.errno;
    if (!src.node) return E.NOENT;
    if (!dst.parent) return E.INVAL;
    if (dst.node === src.node) return 0;
    if (dst.node) {
      if (dst.node.kind === DIR) {
        if (src.node.kind !== DIR) return E.ISDIR;
        if (dst.node.children.size) return E.NOTEMPTY;
        if (mode === 'opfs') await dst.parent.handle.removeEntry(dst.name);
        dst.parent.children.delete(dst.name);
      } else {
        if (src.node.kind === DIR) return E.NOTDIR;
        await removeFile(dst.node);
      }
    }
    if (src.node.kind === DIR) await moveDir(src.node, dst.parent, dst.name);
    else await moveFile(src.node, dst.parent, dst.name);
    return 0;
  },
  // There are no hard links here. The new name gets its own copy of the bytes, which is
  // the same thing for a file that is never changed again.
  async link(fd, path, toFd, toPath) {
    const from = fds.get(fd), to = fds.get(toFd);
    if (!from || !to) return E.BADF;
    const src = resolve(from.node, path), dst = resolve(to.node, toPath);
    if (src.errno || dst.errno) return src.errno || dst.errno;
    if (!src.node) return E.NOENT;
    if (src.node.kind !== FILE) return E.NOTSUP;
    if (dst.node) return E.EXIST;
    let handle = null;
    if (mode === 'opfs') handle = await dst.parent.handle.getFileHandle(dst.name, { create: true });
    const copy = fileNode(dst.name, dst.parent, handle, 0, Date.now());
    dst.parent.children.set(dst.name, copy);
    await ensureOpen(src.node);
    await ensureOpen(copy);
    if (mode !== 'opfs') { copy.mem = src.node.mem.slice(0, src.node.size); copy.size = src.node.size; }
    else {
      const block = new Uint8Array(1 << 20);
      for (let at = 0; at < src.node.size;) {
        const n = src.node.sync.read(block, { at });
        if (n === 0) break;
        copy.sync.write(block.subarray(0, n), { at });
        at += n;
      }
      copy.size = src.node.size;
      copy.sync.flush();
      if (src.node.opens === 0) release(src.node);
      release(copy);
    }
    return 0;
  },
  readlink(fd, path) {
    const from = fds.get(fd);
    if (!from) return E.BADF;
    const hit = resolve(from.node, path);
    if (hit.errno) return hit.errno;
    return hit.node ? E.INVAL : E.NOENT;
  },
};

// One request at a time, in arrival order, so two threads never see half a change.
let chain = Promise.resolve();
function serve(message) {
  const [reply, op, ...args] = message;
  const flags = new Int32Array(reply), values = new Float64Array(reply, 8, 2);
  chain = chain.then(async () => {
    const started = performance.now();
    let errno = E.IO;
    try {
      const out = await ops[op](...args);
      if (Array.isArray(out)) { errno = out[0]; values[0] = out[1]; } else errno = out;
    } catch (error) {
      console.error('file system: ' + op + ' ' + JSON.stringify(args.filter((a) => typeof a === 'string')) + ' failed: ' + error);
      self.postMessage({ log: 'file system: ' + op + ' failed: ' + error });
    }
    const row = stats[op] || (stats[op] = [0, 0, 0]);
    row[0]++; row[1] += performance.now() - started; if (errno) row[2]++;
    Atomics.store(flags, 1, errno);
    Atomics.store(flags, 0, 1);
    Atomics.notify(flags, 0);
  });
}

self.onmessage = async (event) => {
  const message = event.data;
  if (message.init) {
    try {
      const started = performance.now();
      const files = await init(message.init);
      self.postMessage({ ready: true, files, ms: performance.now() - started });
    } catch (error) {
      self.postMessage({ ready: false, error: String(error) });
    }
  } else if (message.port) {
    message.port.onmessage = (inner) => serve(inner.data);
  } else if (message.stats) {
    let files = 0, bytes = 0;
    (function count(n) { for (const c of n.children.values()) { if (c.kind === DIR) count(c); else { files++; bytes += c.size; } } })(root);
    self.postMessage({ stats: JSON.parse(JSON.stringify(stats)), id: message.id, files, bytes, openFds: fds.size, sharedOk });
    if (message.reset) for (const key of Object.keys(stats)) delete stats[key];
  } else if (message.tree) {
    const lines = [];
    (function list(n, prefix) { for (const c of n.children.values()) { if (c.kind === DIR) { lines.push(prefix + c.name + '/'); list(c, prefix + c.name + '/'); } else lines.push(prefix + c.name + ' ' + c.size); } })(root, '/');
    self.postMessage({ tree: lines, id: message.id });
  }
};
