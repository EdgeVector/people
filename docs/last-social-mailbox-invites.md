# Last Social mailbox invites, version 1

Status: accepted design, 2026-12-08. Decisions below are Software Designer's, 2026-12-08 15:26 PT. This document defines types. It adds no command, no schema, and no cloud change. Milestone M3 implements the flow and runs the checks in [M3 acceptance](#m3-acceptance).

People owns invitations. LastDB stores opaque mailbox objects and signs ordinary grants. A People-only record is not access.

## History

[lastdb#2247](https://github.com/EdgeVector/lastdb/pull/2247) merged as documentation only on 2026-12-05, squash `e0de14e145558b1f3f365a54ee142b09bdb10224`. That design used a daily mailbox address, `SHA-256("lastdb-mailbox-v1" ‖ public key ‖ UTC date)`.

On 2026-12-06 the daily-address idea was superseded by fixed addresses. This spec uses the fixed pairwise slot address in [Contact address](#contact-address). The address has no day in it.

## Link-paste invitations stay as they are

`people-invite-v1` is the link-paste flow. It is not the v1 Last Social path.

People 1.1 still creates a `people-invite-v1.` link, with purposes `people-invite-v1`, `people-invite-request-v1`, and `people-invite-accept-v1`, a 24-hour `LIFETIME_MS`, and addresses from `people-invite-request-v1` and `people-invite-response-v1` (`src/invitation_wire.py`). Those commands, payloads, journals, and CI recipes stay as they are. A pasted link is not rewritten into a contact slot.

## Storage this lifetime is written against

No core or infrastructure retention change. The logical invite life below is fitted to the storage that already exists.

| Fact | What this spec uses |
| --- | --- |
| `m/<address>` is write-once | A different object at the same address is HTTP 409 `already_exists` (`contracts/lastdb_cloud_api/src/mailbox.rs`). Identical sealed bytes may retry. |
| One object per address | An invite, a cancel, or join material uses the next contact slot. The acceptance uses the stable response address. |
| Voucher cap is 24h | `MAX_VOUCHER_LIFETIME_MS` is `24 * 60 * 60 * 1000`. Registration still allows `VOUCHER_CLOCK_SKEW_MS` (5 minutes). |
| `m/` R2 lifecycle is 2 days from the last upload | A slot disappears about 48 hours after its own upload. A later slot does not extend an earlier one, because the key is write-once. |
| Mailbox object cap is 64 KiB | `MAX_MAILBOX_UPLOAD_BYTES`. The v1 budget is tighter; see [Size](#size). |

The voucher hash domain stays `lastdb-invite-voucher-v1`: `SHA-256(utf8(domain) ‖ 0x00 ‖ raw voucher bytes)`, the same construction as `mailbox.voucher_hash`.

## Contact address

The invite address is pairwise. Only the inviter and the invitee can compute it.

```text
addr(n) = SHA-256(
    utf8("lastdb-invite-contact-v1")
    ‖ 0x00
    ‖ X25519(inviter, invitee)
    ‖ u64_be(n)
)
```

`X25519(inviter, invitee)` is the 32-byte shared secret. `u64_be(n)` is `n` as 8 bytes, big-endian. `n` is an unsigned integer and may be 0. The result is 64 lowercase hex characters, the mailbox address. There is no day in the input.

The shared secret comes from both contacts' node keys. Each node key is Ed25519. LastDB converts it to X25519 the same way mailbox `identity` already does: `encryption_key` is the Montgomery form of the Ed25519 verifying key, and the scalar is the one mailbox `open` uses. `X25519(inviter scalar, invitee Montgomery public)` equals `X25519(invitee scalar, inviter Montgomery public)`. An all-zero shared secret is rejected.

People already stores the other party's Ed25519 node key on the contact: `people/Person.node_key`, and the identity half of `contact_code`. `contact_code` is the verified contact text: `people-contact-v1.` followed by the statement the other node signed with mailbox `sign` for the purpose `people.contact.v1`, over `{"v": 1, "node_key", "encryption_key"}`. People makes it with `people contact` and checks it with mailbox `verify` (`src/contact.py`). A contact saved before People 2.0 keeps the older LastDB string; People stores it and does not read it. The node scalar stays in LastDB. People does not receive it.

The contact carries the same `encryption_key` that mailbox `identity` returns: the Montgomery form of the node key. Sealing uses that key. It is not a second, separately derived key.

The body of every object at `addr(n)` stays encrypted to the invitee, using that Montgomery key as `recipient_key`.

### Slot counter and read cursor

The inviter persists one `n` per contact. The first post uses the saved `n`, or 0 when none is saved. After a successful upload the inviter stores that `n` as used and the next post uses `n + 1`. On a write-once 409 for a different object, the inviter increments `n` and retries at the new address. It keeps the exact sealed bytes of the object it is retrying, and it seals again only because the address changed. It does not write a second object at the address that returned 409.

The invitee persists one read cursor per contact. The cursor starts at -1, meaning no slot has been opened. Each pass probes `cursor + 1` through `cursor + 8` inclusive (eight addresses). A missing object inside that window is a gap. The invitee still reads the rest of the window, so a slot deleted by the 2-day lifecycle does not stall a later slot that is still inside the window. When it opens a valid object at slot `k`, the cursor becomes `k`. Several objects in one window are handled in ascending slot order. A present object that fails verification does not move the cursor past it. The next pass reads that slot again.

The eight-slot window covers the retention gap and about seven re-post intervals of offline time. It does not cover a longer gap. The inviter's counter persists across invites, so a contact that is offline while slots `cursor + 1` through `cursor + 8` are posted and then deleted would otherwise probe those same absent addresses forever.

When that window is entirely absent, and this contact's last catch-up was at least 24 hours ago (or it has never run), the same pass probes checkpoints `cursor + 16`, `+32`, `+64`, `+128`, `+256`, `+512`, and `+1024`, in that order, and stops at the first address that exists. If none exist, the cursor stays. An empty window is also the state before the first post, so the cursor is not moved merely because the window was empty. If checkpoint `k` exists, the invitee binary-searches `(cursor, k]` for the lowest present slot `m` (at most 10 fetches), opens `m` and the later present slots through `k` in order, and sets the cursor to the highest slot it opened. A gap wider than 1024 slots waits for the per-recipient notification address.

The steady-state cost is one short poll window per saved contact. A catch-up adds at most those seven checkpoints and the binary search, and only after a full day of an empty window. A later escalation, not in this version, is a per-recipient notification address.

## Three objects

All three are mailbox objects (`kind` `mailbox`). The header is the existing one: `version` 1, `kind` `mailbox`, `address` equal to the address being fetched, and `issued_at_ms` as a canonical decimal string. The caller saves the exact sealed bytes before any upload. Sealing the same plaintext again produces a different object, so a retry uploads the saved bytes.

Payloads are JSON objects. The node signs them; People does not re-sign. Hex fields are 64 lowercase hex characters and are not all zeros. Database ids are Hex32.

### Invite

Purpose `last-social-invite-v1`. The inviter's node key signs it. It is sealed to the invitee's Montgomery encryption key and uploaded to `addr(n)`.

| Field | Contents |
| --- | --- |
| `version` | `1` |
| `inviteId` | 32-byte invite id |
| `databaseId` | Database id |
| `relay` | The single URL from `bootstrap_relay`, the publisher-signed relays entry |
| `role` | `submit` |
| `issuedAt` | Milliseconds, integer |
| `expiresAt` | `issuedAt` plus 7 days, in milliseconds |
| `inviter` | Inviter node key. The signer must equal this field |
| `encryptionKey` | Inviter mailbox encryption key, so the invitee can seal the acceptance |
| `secret` | 32-byte invite secret. The invitee derives the response address from it |
| `slot` | The `n` of this object. `addr(slot)` must equal the address the object was fetched from |
| `voucher` | Raw voucher for the acceptance upload, or omitted when the invitee uploads with a paid account |
| `status` | Omitted or `open` while the invite is live. `cancelled` on a later slot of the same `inviteId` |

`role` in this version is `submit`. `read` and `write` stay on the existing grant and link-paste commands.

`relay` tells the invitee which relay to use before it has the database. After join, relay bootstrap is the signed relays entry, the same rule People already uses. The mailbox copy is not a second authority.

A re-post is a new slot with the same `inviteId`, `secret`, `databaseId`, `relay`, `role`, `issuedAt`, and `expiresAt`. `slot` is the new `n`. A refreshed voucher replaces `voucher` because the previous voucher's 24-hour cap has run out. `expiresAt` does not move.

### Acceptance

Purpose `last-social-accept-v1`. The invitee's node key signs it. It is sealed to the inviter's `encryptionKey`. The invitee writes it to the existing response address.

| Field | Contents |
| --- | --- |
| `version` | `1` |
| `inviteId` | The invite id |
| `invitee` | Invitee node key. The signer must equal this field |

The response address, from the current code (`mailbox.address` and `invitation_wire.new_payload`), is:

```text
SHA-256(utf8("people-invite-response-v1") ‖ 0x00 ‖ hex_decode(invite_secret))
```

`invite_secret` is the raw 32 bytes of the invite's `secret`, not the hex text. The digest is 64 lowercase hex characters. In code that is `hashlib.sha256(b"people-invite-response-v1" + b"\x00" + bytes.fromhex(secret)).hexdigest()`.

The label in the code, `people-invite-response-v1`, is canonical even though it differs from the Dec 6 design doc string `lastdb-invite-resp-v1`. Leave the code label as it is.

The address is stable for the life of the invite. It does not include `n`. The acceptance is the one object at that address. The inviter computes the same address from the secret it chose, fetches it, and opens it.

An accountless invitee uploads with the voucher carried in the newest opened invite whose registration is still inside 24 hours. A slot can remain readable after that voucher has expired. The expired voucher is not upload authorization. The paid inviter registers each voucher with the existing `register_voucher` call: hash domain `lastdb-invite-voucher-v1`, `address` equal to this response address, `ends_at_ms` at most 24 hours ahead. Each re-post registers a fresh voucher for that same address. This spec does not add a voucher API. A paid invitee uses the ordinary paid upload and the invite omits `voucher`.

### Join material

Purpose `last-social-join-v1`. The inviter's node key signs it. It is sealed to the invitee's Montgomery encryption key. The read key is the ordinary `lastdb-read-v1.` link that `share_link` already mints. People defines no new read-key encoding.

| Field | Contents |
| --- | --- |
| `version` | `1` |
| `inviteId` | The invite id |
| `link` | A string that starts with `lastdb-read-v1.` |

The response address already holds the acceptance, and that key is write-once, so join material is the next contact slot after the inviter has opened the acceptance. The inviter then stops invite re-posts. The header address is inside the seal, so a 409 on that slot increments `n`, seals the same payload for the new address, saves those bytes, and uploads them. The invitee sees the object in the same probe window and distinguishes it by purpose.

The grant that follows is an ordinary publisher-signed chain grant through the `databases` extension, with a 7-day period. The mailbox object is not the grant.

## Lifetime

An invite is logically valid for 7 days (`expiresAt - issuedAt` = `7 * 24 * 60 * 60 * 1000`). That matches the Family/Friends grant period. The People default grant length remains `24h`. `people-invite-v1` remains 24 hours. `parse_grant_length` already accepts `7d`; this spec does not change the default.

Each upload is a fresh write-once object at the next slot. The inviter's node re-posts about every 24 hours, under the 2-day deletion window and the 24-hour voucher cap, until the invite is accepted, cancelled, or past 7 days.

A re-post at about 24 hours, and no later than 24 hours, leaves a successor slot in place before the previous slot's 48-hour life ends, and it replaces the voucher before the 24-hour cap. Object retention is not voucher validity: the previous object can still be fetched after its voucher has expired, and the accountless invitee uses the newest invite whose voucher is still inside the cap. The logical end stays on `expiresAt`. After `expiresAt`, or after cancellation, the inviter posts no further invite slot. Cancellation before acceptance uploads one invite object at the next slot with `status` `cancelled` and the same `inviteId`, then stops. An invitee that already opened an earlier slot and then opens that object does not write an acceptance.

Access after acceptance ends by the grant's `until_ms`, the existing rule. There is no revoke.

## Signature domain and app scope

Signed statements use the domain `lastdb-app-mailbox-v1` (`AppStatement::DOMAIN` in lastdb `mailbox_crypto.rs`). The statement body is `app`, `purpose`, and `payload`. `purpose` is at most 80 characters from ASCII letters, digits, `-`, `_`, and `.`.

`app` is the calling app id. These three purposes are sealed and opened on the People socket, so `app` is `people`. `open` returns plaintext only when the sealed envelope's app and the statement's app both equal the caller. A statement signed as `people` does not open on another app's socket.

Last Social uses app id `last-social`. It is a cross-namespace user of People's `social` namespace (`social/Album`, `social/AlbumItem`, `social/Photo`, `social/Comment`). Widening that access requires consent. That consent is schema access. It is not a mailbox capability, and it does not let `last-social` open a People-sealed object or the reverse. This version adds no Last Social manifest and no mailbox grant for `last-social`.

## Size

The cloud cap remains 64 KiB. Each of the three sealed objects is at most 16 KiB, including the header, the ephemeral key, the nonce, the tag, and the app wrapper. The invite and the acceptance are a few hundred bytes of JSON. The join `link` is a `lastdb-read-v1.` string of at most 8 KiB, the existing open-link bound (`MAX_CONSENT` in `src/consent.py`). No photo, contact-file body, or grant chain goes in these objects. A link that cannot fit is a revision of this spec, not a change to the 64 KiB cap.

The link-paste `MAX_LINK_BYTES` of 24 KiB is unchanged. It bounds `people-invite-v1.` links, which are not these mailbox objects.

## Local state

M3 stores the inviter's per-contact slot counter, the invitee's per-contact cursor, and the time of that contact's last catch-up in People private state, beside the existing invitation journal. Existing journal records are not rewritten. A missing counter means `n = 0`. A missing cursor means `-1`. A missing catch-up time means the catch-up has never run.

## M3 acceptance

M3 checks the types on two fresh DEV nodes through `POST /v1/x/mailbox` `seal` and `open`, with no upload. One node seals each object; the other opens it. The opened payload, signer, purpose, and header address must match this spec. App scope must refuse the same object on a different app id.

M3 also checks the empty-window catch-up. Slots `cursor + 1` through `cursor + 8` are absent, a later slot at one checkpoint (`cursor + 16` through `cursor + 1024`) is present, and the invitee opens it and advances the cursor to that slot. When every checkpoint is absent, the cursor stays where it is.

The end-to-end check must include an invite picked up on day 3 after a re-post. The accountless path is part of the check. Object retention and voucher validity are separate:

1. At t = 0 the inviter uploads the invite at slot `n`, with a voucher registered at t = 0.
2. At about t = 24h the inviter re-posts the same logical invite at slot `n + 1`, with a fresh voucher. This is the re-post that keeps the invite available after slot `n` is deleted.
3. At about t = 48h the inviter re-posts again at slot `n + 2`, with a fresh voucher. The voucher from t = 24h expires at about t = 48h, while the object at `n + 1` can remain readable until about t = 72h. The t = 48h voucher is what authorizes an accountless upload on day 3.
4. At t = 60h the invitee's cursor is still below `n`. Slot `n` is past its 48-hour life and is absent. The invitee probes `cursor + 1` through `cursor + 8`, opens the live re-post at `n + 2` (and `n + 1` if it is still present), and writes the acceptance to the response address using the voucher from slot `n + 2`. That voucher was registered at about t = 48h and remains inside the 24-hour cap. The inviter returns join material at the next slot.
5. The check fails if pickup required the t = 0 object, if the acceptance used the voucher from t = 0 or t = 24h, if a day was inside the address, if a second object was written at one address, or if R2 lifecycle or the voucher cap was changed.

## Out of scope for this version

People commands, `shared-albums`, the `people-invite-v1` wire, grant defaults, the mailbox cloud contract, and registry entries stay as they are. No lastdb doc pointer is added with this spec.
