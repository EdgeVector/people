// What the file worker keeps: the tree of names, and the files' contents in the browser's
// private storage. fs-worker.js loads it.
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

// A thread's view of the shared memory can be shorter than what another thread has grown it
// to. grow(0) brings this thread's view up to date before a read or a write.
const held = () => { memory.grow(0); return memory.buffer; };
const dv = () => new DataView(held());
const u8 = (ptr, len) => new Uint8Array(held(), ptr, len);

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

function copyBytes(from, to) {
  if (mode !== 'opfs') to.mem = from.mem.slice(0, from.size);
  else {
    const block = new Uint8Array(1 << 20);
    for (let at = 0; at < from.size;) {
      const n = from.sync.read(block, { at });
      if (n === 0) break;
      to.sync.write(block.subarray(0, n), { at });
      at += n;
    }
    to.sync.flush();
  }
  to.size = from.size;
}

/** Put `node` where `old` is. The page can close at any moment, and then the name has to hold
    either the old file or the new one, never nothing: so the move itself replaces the file. */
async function replaceFile(node, old) {
  const dir = old.parent, name = old.name;
  if (mode === 'opfs' && old.opens > 0) {
    // Someone still reads the old file. They go on with a copy, which goes at their last close.
    const parked = String(graveCount++);
    const copy = { size: 0, sync: await (await grave.getFileHandle(parked, { create: true })).createSyncAccessHandle() };
    copyBytes(old, copy);
    closeStore(old);
    old.sync = copy.sync;
    old.gone = parked;
  } else if (mode === 'opfs') closeStore(old);
  try {
    await moveFile(node, dir, name);
  } catch (error) {
    // A browser that does not replace a file by a move.
    if (mode !== 'opfs' || !(await dir.handle.getFileHandle(name).catch(() => null))) throw error;
    await dir.handle.removeEntry(name);
    await moveFile(node, dir, name);
    if (node.opens > 0) await ensureOpen(node); // the first try closed it
  }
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
