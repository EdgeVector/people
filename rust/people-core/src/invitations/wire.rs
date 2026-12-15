use super::*;
use base64::{
    engine::general_purpose::{URL_SAFE, URL_SAFE_NO_PAD},
    Engine,
};
use rand::{rngs::OsRng, RngCore};
use sha2::{Digest, Sha256};
use std::io::Read;
const PREFIX: &str = "people-invite-v1.";
pub(super) const INVITE: &str = "people-invite-v1";
pub(super) const REQUEST: &str = "people-invite-request-v1";
pub(super) const ACCEPT: &str = "people-invite-accept-v1";
const RESPONSE: &str = "people-invite-response-v1";
const DAY: i64 = 86_400_000;
const MAX_LINK: usize = 24 * 1024;

pub(super) fn link(statement: &str) -> String {
    format!("{PREFIX}{}", URL_SAFE_NO_PAD.encode(statement))
}
pub(super) fn read_statement(a: &Value) -> Result<String> {
    let input: Box<dyn Read> = match a["receipt"].as_str() {
        None | Some("-") => Box::new(std::io::stdin()),
        Some(path) => Box::new(std::fs::File::open(path)?),
    };
    let mut bytes = Vec::new();
    input.take(MAX_LINK as u64 + 1).read_to_end(&mut bytes)?;
    ensure!(
        bytes.len() <= MAX_LINK,
        "invitation link exceeds its size limit"
    );
    let invalid = || anyhow!("enter a People invitation link");
    let text = std::str::from_utf8(&bytes).map_err(|_| invalid())?.trim();
    let decoded: String;
    let text = if text.starts_with('"') {
        decoded = serde_json::from_str(text).map_err(|_| invalid())?;
        &decoded
    } else {
        text
    };
    let body = text.strip_prefix(PREFIX).ok_or_else(invalid)?;
    let mut padded = body.replace('+', "-").replace('/', "_");
    while padded.len() % 4 != 0 {
        padded.push('=');
    }
    let raw = URL_SAFE
        .decode(padded)
        .map_err(|_| anyhow!("invalid People invitation link"))?;
    String::from_utf8(raw).map_err(|_| anyhow!("invalid People invitation link"))
}

pub(super) fn checked_hex<'a>(v: &'a Value, key: &str) -> Result<&'a str> {
    v[key]
        .as_str()
        .filter(|s| is_hex(s) && s.bytes().any(|b| b != b'0'))
        .with_context(|| format!("invalid {key}"))
}
pub(super) fn checked_app(app: &Value) -> Result<()> {
    if app.is_null() {
        return Ok(());
    }
    ensure!(
        app.as_str().is_some_and(|s| (1..=64).contains(&s.len())
            && s.as_bytes()[0].is_ascii_alphanumeric()
            && s.bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"_.-".contains(&b))),
        "invalid invitation app identifier"
    );
    Ok(())
}
pub(super) fn checked_local_name(name: &str) -> Result<()> {
    ensure!(
        (1..=64).contains(&name.len())
            && !name.eq_ignore_ascii_case("personal")
            && name
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b)),
        "a local database name needs 1 to 64 letters, numbers, hyphens or underscores"
    );
    ensure!(
        Uuid::parse_str(&name.replace('-', "")).is_err(),
        "a local database name cannot be a UUID"
    );
    Ok(())
}
pub(super) fn address(domain: &str, secret: &str) -> Result<String> {
    Ok(hex::encode(
        Sha256::new()
            .chain_update(domain)
            .chain_update([0u8])
            .chain_update(hex::decode(secret)?)
            .finalize(),
    ))
}
fn random_hex() -> Result<String> {
    let mut bytes = [0; 32];
    OsRng
        .try_fill_bytes(&mut bytes)
        .map_err(|_| anyhow!("invitation randomness unavailable"))?;
    Ok(hex::encode(bytes))
}
pub(super) fn payload(identity: &Value, database: &str, role: &str, app: &Value) -> Result<Value> {
    let issued = now_ms();
    let secret = random_hex()?;
    Ok(json!({
        "version": 1, "inviteId": random_hex()?, "publisher": identity["node_key"],
        "encryptionKey": identity["encryption_key"], "deviceId": identity["device_id"],
        "environment": identity["environment"], "databaseId": database, "role": role,
        "appId": app, "issuedAt": issued, "expiresAt": issued + DAY,
        "secret": secret, "voucher": random_hex()?,
        "requestAddress": address(REQUEST, &secret)?,
        "responseAddress": address(RESPONSE, &secret)?
    }))
}
pub(super) fn expired(i: &Value) -> Result<bool> {
    Ok(now_ms()
        >= i["expiresAt"]
            .as_i64()
            .context("invalid invitation lifetime")?)
}
pub(super) fn period(i: &Value) -> Result<i64> {
    let invalid = || anyhow!("invalid invitation lifetime");
    let start = i["issuedAt"]
        .as_i64()
        .filter(|n| *n > 0)
        .ok_or_else(invalid)?;
    let end = i["expiresAt"]
        .as_i64()
        .filter(|n| *n > start)
        .ok_or_else(invalid)?;
    ensure!(end - start <= DAY, "invalid invitation lifetime");
    Ok(end - start)
}
pub(super) fn check_invite(signer: &str, i: &Value) -> Result<()> {
    ensure!(
        i["version"] == 1 && i["publisher"] == signer,
        "invitation publisher differs from its signature"
    );
    for k in [
        "inviteId",
        "publisher",
        "encryptionKey",
        "deviceId",
        "databaseId",
        "secret",
        "voucher",
        "requestAddress",
        "responseAddress",
    ] {
        checked_hex(i, k)?;
    }
    ensure!(
        matches!(string(i, "role")?, "read" | "submit" | "write")
            && matches!(string(i, "environment")?, "dev" | "prod"),
        "invalid invitation role or environment"
    );
    checked_app(&i["appId"])?;
    period(i)?;
    for (key, domain) in [("requestAddress", REQUEST), ("responseAddress", RESPONSE)] {
        ensure!(
            i[key] == address(domain, string(i, "secret")?)?,
            "invitation address differs from its secret"
        );
    }
    Ok(())
}
pub(super) fn check_binding(s: &Value, p: &Value) -> Result<()> {
    ensure!(
        p["version"] == 1
            && p["inviteId"] == s["invite"]["inviteId"]
            && p["inviteHash"] == sha(string(s, "statement")?),
        "mailbox response names a different invitation"
    );
    Ok(())
}
pub(super) fn check_request(s: &Value, signer: &str, p: &Value) -> Result<()> {
    check_binding(s, p)?;
    ensure!(
        p["nodeKey"] == signer,
        "join identity differs from its signature"
    );
    checked_hex(p, "encryptionKey")?;
    let token = checked_hex(p, "secret")?;
    let secret = checked_hex(&s["invite"], "secret")?;
    let mismatch = token
        .bytes()
        .zip(secret.bytes())
        .fold(0u8, |diff, (a, b)| diff | (a ^ b));
    ensure!(
        std::hint::black_box(mismatch) == 0,
        "join request has no invitation permission"
    );
    ensure!(
        p["requestId"].as_str().is_some_and(|r| !r.is_empty()),
        "join request identity is missing"
    );
    Ok(())
}
pub(super) fn retryable(s: &Value) -> bool {
    s["kind"] == "owner"
        && s["status"] == "failed"
        && s["failure"]["stage"] == "preparing"
        && matches!(
            s["failure"]["reason"].as_str(),
            Some("eligibility" | "transport")
        )
        && ["claim", "grantParameters", "grantAck", "responseObject"]
            .iter()
            .all(|k| s.get(*k).is_none())
}
pub(super) fn summary(i: &Value) -> Value {
    json!({
        "inviteId": i["inviteId"], "databaseId": i["databaseId"], "publisher": i["publisher"],
        "role": i["role"], "expiresAt": i["expiresAt"], "appId": i["appId"],
        "identityTrust": "introduced_by_invite"
    })
}
pub(super) fn public(s: &Value, id: &str) -> Result<Value> {
    let i = &s["invite"];
    let mut out = summary(i);
    out["operationId"] = json!(id);
    out["status"] = s["status"].clone();
    out["progress"] = json!({
        "requestUploaded": s["requestUploaded"] == true,
        "recipientBound": s.get("claim").is_some(),
        "grantRecorded": s.get("grantAck").is_some(),
        "grantPublished": s["publicationConfirmed"] == true,
        "responsePrepared": s.get("responseObject").is_some(),
        "attached": s["attached"] == true
    });
    if expired(i)?
        && (!matches!(string(s, "status")?, "complete" | "cancelled" | "failed") || retryable(s))
    {
        out["status"] = json!("expired")
    }
    if out["status"] == "failed" && retryable(s) {
        out["retryable"] = json!(true)
    }
    if s["kind"] == "owner" && out["status"] == "open" {
        out["invitation"] = s["invitation"].clone()
    }
    if s["recipient"].is_string() {
        out["recipient"] = s["recipient"].clone()
    }
    if s["publicationConfirmed"] == true {
        out["grantPublished"] = json!(true);
        out["grantEntryHash"] = s["grantAck"]["entryHash"].clone()
    }
    if s["error"].is_string() {
        out["error"] = s["error"].clone();
        if s["diagnostic"].is_object() {
            out["diagnostic"] = s["diagnostic"].clone()
        }
    }
    Ok(out)
}
