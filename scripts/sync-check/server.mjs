// The web server of one person in the sharing check. It serves the library, and passes the
// paths of the relay on, so that person can be cut off from the network by themself.
import { createReadStream, statSync } from 'node:fs';
import { createServer, request } from 'node:http';
import { extname, join, normalize } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../..', import.meta.url));
const types = { '.html': 'text/html', '.js': 'text/javascript', '.mjs': 'text/javascript', '.wasm': 'application/wasm' };

export async function serve(relay) {
  const person = { online: true };
  const server = createServer((from, to) => {
    const { pathname } = new URL(from.url, 'http://localhost');
    if (pathname.startsWith('/relay/') || pathname.startsWith('/m/') || pathname.startsWith('/r2-sync/')) {
      if (!person.online) return from.socket.destroy();
      // The Host header stays: a request to a relay is signed for the host it was sent to.
      const on = request(new URL(from.url, relay), { method: from.method, headers: from.headers }, (answer) => {
        to.writeHead(answer.statusCode, answer.headers);
        answer.pipe(to);
      });
      on.on('error', () => to.destroy());
      // Direct Sync keeps a request open to hear of changes. It ends with the page that made it.
      to.on('close', () => on.destroy());
      return from.pipe(on);
    }
    const file = join(root, normalize(pathname));
    const allowed = ['/web/', '/scripts/sync-check/', '/scripts/mailbox-check/'].some((folder) => pathname.startsWith(folder));
    if (!allowed || !statSync(file, { throwIfNoEntry: false })?.isFile()) return to.writeHead(404).end();
    // These two headers let the node's threads share memory. An app has to send them too.
    to.writeHead(200, {
      'Content-Type': types[extname(file)] || 'application/octet-stream',
      'Cross-Origin-Opener-Policy': 'same-origin',
      'Cross-Origin-Embedder-Policy': 'require-corp',
    });
    return createReadStream(file).pipe(to);
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  person.url = `http://127.0.0.1:${server.address().port}`;
  person.close = () => { server.closeAllConnections(); server.close(); };
  return person;
}
