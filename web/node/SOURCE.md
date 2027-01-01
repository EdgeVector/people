# The browser build of LastDB

`lastdb.wasm` is LastDB's embedded node, `EdgeVector/lastdb` at commit
`24497f0ebb93f565fb177e48ef8649ed090b3fe5`, built for `wasm32-wasip1-threads` from its
`lastdb_wasm` folder. GitHub Actions builds it (`Browser build`).
The scripts beside it start it in a page: `host.mjs` runs in the page,
`worker.js` in each of its threads, and `fs-worker.js`, with `fs-files.js`, keeps its files. They
belong together: replace all of them or none.

SHA-256 of `lastdb.wasm`: `ceffeccb1128ce94a3368fe50ab8fc1d3cd79bfb94c8519dcd3932b74b77a11a`
