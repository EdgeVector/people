# The browser build of LastDB

`lastdb.wasm` is LastDB's embedded node, `EdgeVector/lastdb` at commit
`219de637bdf7467424dbf5a065935935d82f1547`, built for `wasm32-wasip1-threads` from its
`lastdb_wasm` folder. GitHub Actions builds it. The scripts beside it start it in a page: `host.mjs`
runs in the page, `worker.js` in each of its threads, and `fs-worker.js`, with
`fs-files.js`, keeps its files. They belong together: replace all of them or none.

SHA-256 of `lastdb.wasm`: `9cedd9496802108d5de792d413f21c0a57a8c8f23c0e18fde41c8ae8a9ce03e6`
