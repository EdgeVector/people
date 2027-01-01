# The browser build of LastDB

`lastdb.wasm` is LastDB's embedded node, `EdgeVector/lastdb` at commit
`05b522f951f31377b1ebc6ae7e03bd5a5958dc9b`, built for `wasm32-wasip1-threads` from its
`lastdb_wasm` folder. GitHub Actions builds it (`Browser build`).
The scripts beside it start it in a page: `host.mjs` runs in the page,
`worker.js` in each of its threads, and `fs-worker.js`, with `fs-files.js`, keeps its files. They
belong together: replace all of them or none.

SHA-256 of `lastdb.wasm`: `53ceb517847a40540e4853d12a435654b0eb015741a7b5d198a8fbb36c2faf87`
