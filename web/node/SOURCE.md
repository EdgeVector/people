# The browser build of LastDB

`lastdb.wasm` is LastDB's embedded node, `EdgeVector/lastdb` at commit
`66baa7a71b85c025bf6e0cd979a8dabe57dff436`, built for `wasm32-wasip1-threads` from its
`lastdb_wasm` folder. GitHub Actions builds it. LastDB 0.24.9 (`744a5ef6d7e8efd2fe0e0f35f0703036d03964e3`)
ships that Direct Sync build. The scripts beside it start it in a page: `host.mjs`
runs in the page, `worker.js` in each of its threads, and `fs-worker.js`, with
`fs-files.js`, keeps its files. They belong together: replace all of them or none.

SHA-256 of `lastdb.wasm`: `542d0ee3db476f85ae330c70eb0b374f0590318aa2d4068b168eec6d304854b6`
