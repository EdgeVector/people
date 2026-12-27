# The browser build of LastDB

`lastdb.wasm` is LastDB's embedded node, `EdgeVector/lastdb` at commit
`a1a76a2ce289c42c76bbf9d32f6ba77b84213c9b`, built for `wasm32-wasip1-threads` with the changes
a browser needs. GitHub Actions builds it. The scripts beside it start it in a page: `host.mjs`
runs in the page, `worker.js` in each of its threads, and `fs-worker.js`, with
`fs-files.js`, keeps its files. They belong together: replace all of them or none.

SHA-256 of `lastdb.wasm`: `cbf79d192783c966dd032acfc5738284e436e5e0152d794b8818e204e497cfb5`
