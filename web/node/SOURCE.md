# The browser build of LastDB

`lastdb.wasm` is LastDB's embedded node, `EdgeVector/lastdb` at commit
`3d73e32ef97ba46ce91e04cb3067804efc496ad4`, built for `wasm32-wasip1-threads` from its
`lastdb_wasm` folder. GitHub Actions builds it. The scripts beside it start it in a page: `host.mjs`
runs in the page, `worker.js` in each of its threads, and `fs-worker.js`, with
`fs-files.js`, keeps its files. They belong together: replace all of them or none.

SHA-256 of `lastdb.wasm`: `550dde095127d5834bb7ce4ddc25919ad1146e7c121f438c85ba0db3b00ecf76`
