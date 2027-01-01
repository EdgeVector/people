# The browser build of LastDB

`lastdb.wasm` is LastDB's embedded node, `EdgeVector/lastdb` at commit
`387a66f2db7eccde98928d62e56297103b2e5f1c`, built for `wasm32-wasip1-threads` from its
`lastdb_wasm` folder. GitHub Actions builds it. That commit
is the test merge of EdgeVector/lastdb pull request 2875 and is here for trial only: use a build of
`main` before release. The scripts beside it start it in a page: `host.mjs` runs in the page,
`worker.js` in each of its threads, and `fs-worker.js`, with `fs-files.js`, keeps its files. They
belong together: replace all of them or none.

SHA-256 of `lastdb.wasm`: `a08b598412d8d175c0e6d13a68d1c390cf0359e4a23160ac5e2e75f05986d089`
