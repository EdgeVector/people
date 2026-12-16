# Rust People CLI

The registry builds `dist/people` with `bash scripts/registry-prepare.sh`.
Use `lastdb dev check` with an app API 6 release to prepare and probe the app on
a fresh local node. During development, run the CLI on the app socket.

```sh
lastdb dev up
lastdb dev install owner .
lastdb dev exec --as-app people owner -- ./dist/people person list
lastdb dev down
```

The CLI parses options in `people-core/src/cli.rs`. Library callers can use
`Node::execute` or call the operations directly. The SDK connects to a local
LastDB socket. The desktop launcher supplies the app identity, socket and
private data directory. Embedding on iOS still needs a suitable transport.

The root manifest owns the ten schema declarations. The Python reference
command remains available as `./src/people` on the same development socket.
Both implementations use the same records, revision checks and journal files.
Only one invitation worker should run per home.

Enable the `portable` feature for `people_core::portable::AddressBook`.
Pass the independently confirmed node key and signed card to `remember`.
Store `private_bytes()` atomically in protected app storage and reload with
`open`. The book verifies each signature again on load. Use `list` for the
picker and `recipients` to resolve selected keys. Neither method grants access.
The desktop CLI continues to verify through the node's mailbox extension.
