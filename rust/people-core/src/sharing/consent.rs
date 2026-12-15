use super::no_account;
use crate::*;
use base64::{
    engine::general_purpose::{URL_SAFE, URL_SAFE_NO_PAD},
    Engine,
};
use std::{
    fs::{File, OpenOptions, Permissions},
    io::{self, Read, Write},
    os::unix::fs::{OpenOptionsExt, PermissionsExt},
    time::{Duration, Instant},
};

const PREFIX: &str = "people-consent-v1.";
const OPEN: &str = "lastdb-read-v1.";
const LIMIT: usize = 8192;
const INVALID: &str = "expected a People consent code";
const INVALID_LINK: &str = "expected an open read link";
const TOO_LONG: &str = "consent code exceeds its size limit";

fn read_code(stream: impl Read) -> Result<String> {
    let mut bytes = vec![];
    stream.take((LIMIT + 1) as u64).read_to_end(&mut bytes)?;
    ensure!(bytes.len() <= LIMIT, "{TOO_LONG}");
    let text = std::str::from_utf8(&bytes)?.trim();
    if text.starts_with(PREFIX) {
        return Ok(text.into());
    }
    let value: Value = serde_json::from_str(text).map_err(|_| anyhow!(INVALID))?;
    if let Some(code) = value.as_str().filter(|s| s.starts_with(PREFIX)) {
        return Ok(code.into());
    }
    Ok(value["consent"].as_str().context(INVALID)?.to_owned())
}

fn decode(code: &str, prefix: &str, message: &'static str) -> Result<Value> {
    ensure!(code.len() <= LIMIT, "{message}");
    let body = code
        .strip_prefix(prefix)
        .filter(|s| !s.is_empty())
        .context(message)?;
    let raw = URL_SAFE_NO_PAD
        .decode(body)
        .or_else(|_| URL_SAFE.decode(body))
        .map_err(|_| anyhow!(message))?;
    serde_json::from_slice(&raw).map_err(|_| anyhow!(message))
}

fn decode_consent(code: &str) -> Result<Value> {
    let v = decode(code, PREFIX, INVALID)?;
    ensure!(
        v["v"] == 1
            && v["databaseId"].is_string()
            && v["publisher"].is_string()
            && v["entryHash"].as_str().is_some_and(|s| !s.is_empty())
            && v["open"].as_str().is_some_and(|s| s.starts_with(OPEN))
            && v.get("writerSeq")
                .map_or(true, |n| n.is_i64() || n.is_u64()),
        "{INVALID}"
    );
    Ok(v)
}

fn link_identity(link: &str) -> Result<Value> {
    let v = decode(link, OPEN, INVALID_LINK)?;
    ensure!(
        v["version"] == 1
            && v["publisher"].as_str().is_some_and(|s| !s.is_empty())
            && v["database"].as_str().is_some_and(|s| !s.is_empty()),
        "{INVALID_LINK}"
    );
    Ok(v)
}

impl Node {
    pub fn consent_command(&self, cmd: &str, a: &Value) -> Result<Value> {
        match cmd {
            "invite" => self.legacy_invite(a),
            "db accept" => {
                let code = match a["receipt"].as_str() {
                    None | Some("-") => read_code(io::stdin().lock())?,
                    Some(path) => read_code(File::open(path)?)?,
                };
                let publisher = string(a, "publisher")?;
                ensure!(is_hex(publisher), "enter the verified LastDB node key");
                ensure!(!code.is_empty(), "enter the People consent code");
                let name = a["name"]
                    .as_str()
                    .filter(|s| !s.is_empty())
                    .map(checked_name)
                    .transpose()?;
                self.accept_consent(&code, publisher, name)
            }
            _ => bail!("unknown consent command: {cmd}"),
        }
    }

    fn legacy_invite(&self, a: &Value) -> Result<Value> {
        let db = self.sharing_owner(string(a, "database")?)?;
        let id = string(&db, "id")?;
        let key = if a["open"] == true {
            ensure!(
                a["person"].is_null() && a["contact"].is_null() && a["name"].is_null(),
                "use --open alone to mint a Deliver consent code"
            );
            None
        } else {
            let person = a["person"]
                .as_str()
                .context("name the person to invite, or pass --open for Deliver")?;
            let key = if let Some(path) = a["contact"].as_str() {
                let name = a["name"].as_str().context("give --name with --contact")?;
                string(&self.remember_file(person, name, path)?, "nodeKey")?.to_owned()
            } else {
                self.resolve_people(&[person.to_owned()], true)?
                    .into_iter()
                    .next()
                    .context("missing person")?
            };
            ensure!(
                !self.contacts(std::slice::from_ref(&key))?[key.as_str()].is_null(),
                "save this person's verified contact first"
            );
            Some(key)
        };
        let config = self.configuration(id)?;
        if let Some(key) = key {
            ensure!(
                array(&config, "members")?
                    .iter()
                    .any(|m| m["nodeKey"] == key && m["state"] == "active"),
                "grant access with a circle or `people grant set` before inviting"
            );
        }
        ensure!(
            config["entryHash"].as_str().is_some_and(|s| !s.is_empty()),
            "grant chain tip is missing; retry after the grant is confirmed"
        );
        let mut receipt = self.mint_consent(id, &config)?;
        if let Some(path) = a["out"].as_str() {
            let mut file = OpenOptions::new()
                .write(true)
                .create(true)
                .truncate(true)
                .mode(0o600)
                .open(path)?;
            file.set_permissions(Permissions::from_mode(0o600))?;
            file.write_all(string(&receipt, "consent")?.as_bytes())?;
            receipt.as_object_mut().unwrap().remove("consent");
            receipt["out"] = json!(path);
        }
        Ok(receipt)
    }

    fn mint_consent(&self, id: &str, tip: &Value) -> Result<Value> {
        let reply = self.chain_call("share_link", json!({"database":id}))?;
        let link = reply["link"]
            .as_str()
            .filter(|s| s.starts_with(OPEN))
            .context("LastDB returned a mismatched open link")?;
        ensure!(
            reply["database_id"] == id,
            "LastDB returned a mismatched open link"
        );
        let identity = link_identity(link)?;
        ensure!(
            identity["database"] == id,
            "LastDB returned a mismatched open link"
        );
        let mut payload = json!({"v":1,"databaseId":id,"publisher":identity["publisher"],
            "entryHash":tip["entryHash"],"open":link});
        if let Some(seq) = tip.get("writerSeq") {
            payload["writerSeq"] = seq.clone()
        }
        let code = format!(
            "{PREFIX}{}",
            URL_SAFE_NO_PAD.encode(crate::circles::encoded(&payload))
        );
        ensure!(code.len() <= LIMIT, "{TOO_LONG}");
        Ok(
            json!({"databaseId":id,"entryHash":tip["entryHash"],"writerSeq":tip["writerSeq"],
            "publisher":identity["publisher"],"consent":code}),
        )
    }

    fn accept_consent(&self, code: &str, publisher: &str, name: Option<&str>) -> Result<Value> {
        let payload = decode_consent(code)?;
        let id = string(&payload, "databaseId")?;
        let link = string(&payload, "open")?;
        // The wrapper is unsigned. Bind the link itself before registering it.
        let identity = link_identity(link)?;
        ensure!(
            identity["publisher"] == publisher,
            "open link publisher differs from the trusted publisher"
        );
        ensure!(
            identity["database"] == id,
            "open link database differs from the consent code"
        );
        let reply = self.chain_call("accept", json!({"link":link,"name":name}))?;
        let db = database_row(reply["database"].clone());
        ensure!(db["id"] == id, "LastDB accepted a different database");
        ensure!(
            db["publisher"] == publisher,
            "accepted database publisher differs from the trusted publisher"
        );
        self.bootstrap_when_open(id)?;
        Ok(db)
    }

    fn bootstrap_when_open(&self, id: &str) -> Result<()> {
        let deadline = Instant::now() + Duration::from_secs(20);
        loop {
            match self.chain_call("bootstrap_relay", json!({"database":id})) {
                Ok(reply) => {
                    ensure!(
                        reply["database_id"] == id
                            && reply["url"].as_str().is_some_and(|s| !s.is_empty()),
                        "LastDB did not bootstrap a relay URL from the signed relays entry"
                    );
                    return Ok(());
                }
                Err(e) if no_account(&e) => return Ok(()),
                Err(e) if status(&e) == Some(404) => {
                    if api_error(&e)
                        .is_some_and(|api| api.error.message.contains("no signed relays entry"))
                    {
                        return Ok(());
                    }
                    if Instant::now() >= deadline {
                        return Err(e);
                    }
                    std::thread::sleep(Duration::from_secs(1));
                }
                Err(e) => return Err(e),
            }
        }
    }
}
