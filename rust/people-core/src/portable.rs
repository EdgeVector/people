//! Local address books for hosts without an app socket. The host owns private
//! storage. No node identity, signing authority or grant is created here.
use crate::{contacts::*, *};
use base64::{
    engine::general_purpose::{STANDARD, URL_SAFE_NO_PAD},
    Engine,
};
use ed25519_dalek::{Signature, VerifyingKey};
use std::collections::BTreeMap;

fn verify(text: &str, trusted: &str) -> Result<()> {
    ensure!(
        is_hex(trusted),
        "Enter the independently verified 64-character node key."
    );
    ensure!(
        text.len() <= 4096 && text.is_ascii(),
        "Invalid People contact."
    );
    let raw = STANDARD.decode(
        text.strip_prefix(PREFIX)
            .context("Expected a signed People contact.")?,
    )?;
    let v: Value = serde_json::from_slice(&raw)?;
    let body = &v["body"];
    let payload = &body["payload"];
    let signer = string(&v, "signer")?;
    validate_contact(&json!({"signer":signer,"payload":payload}), trusted)?;
    // Only ASCII names and hex strings and the integer 1 occur in this
    // closed contract, so sorted compact JSON equals the canonical wire bytes.
    let mut unsigned = json!({"version":1,"signer":trusted,"body":{
        "app":APP_ID,"purpose":PURPOSE,"payload":{"v":1,"node_key":trusted,
        "encryption_key":payload["encryption_key"]}
    }});
    let message = format!("lastdb-app-mailbox-v1\0{}", canonical(&unsigned));
    unsigned["signature"] = v["signature"].clone();
    ensure!(
        canonical(&unsigned).as_bytes() == raw,
        "Invalid People contact format or scope."
    );
    let signature = Signature::from_slice(&URL_SAFE_NO_PAD.decode(string(&v, "signature")?)?)?;
    let key: [u8; 32] = hex::decode(trusted)?
        .try_into()
        .map_err(|_| anyhow!("Invalid key"))?;
    VerifyingKey::from_bytes(&key)?
        .verify_strict(message.as_bytes(), &signature)
        .context("The People contact signature did not verify.")
}

/// Records keyed by Person.person_id. Never expose the private serialization
/// in a share. Only list() and recipients() return public contact fields.
#[derive(Default)]
pub struct AddressBook(BTreeMap<String, Value>);
impl AddressBook {
    pub fn open(bytes: &[u8]) -> Result<Self> {
        let data: Value = serde_json::from_slice(bytes)?;
        ensure!(data["version"] == 1, "Unsupported address book version.");
        let mut book = Self::default();
        for p in array(&data, "people")? {
            let key = string(p, "node_key")?;
            let id = sha(key);
            ensure!(
                p["person_id"] == id && !book.0.contains_key(&id),
                "Invalid person ID."
            );
            checked_name(string(p, "display_name")?)?;
            verify(string(p, "contact_code")?, key)?;
            book.0.insert(id, p.clone());
        }
        Ok(book)
    }
    pub fn private_bytes(&self) -> Result<Vec<u8>> {
        Ok(serde_json::to_vec(
            &json!({"version":1,"people":self.0.values().collect::<Vec<_>>()}),
        )?)
    }
    pub fn remember(&mut self, key: &str, name: &str, card: &str) -> Result<()> {
        let text = card.trim();
        verify(text, key)?;
        let id = sha(key);
        let wanted = fold(checked_name(name)?);
        ensure!(
            !self.0.iter().any(|(other, p)| *other != id
                && fold(p["display_name"].as_str().unwrap_or_default()) == wanted),
            "another saved contact is already named {name}; choose a different name"
        );
        let fields = person_fields(self.0.get(&id), key, name, Some(text))?;
        self.0.insert(id, fields);
        Ok(())
    }
    pub fn remove(&mut self, key: &str) -> Result<()> {
        ensure!(self.0.remove(&sha(key)).is_some(), "Unknown contact.");
        Ok(())
    }
    pub fn list(&self) -> Vec<Value> {
        let mut rows: Vec<_> = self.0.values().map(public).collect();
        rows.sort_by_cached_key(|p| fold(p["name"].as_str().unwrap_or_default()));
        rows
    }
    pub fn recipients(&self, keys: &[String]) -> Result<Vec<Value>> {
        ensure!(!keys.is_empty(), "Choose at least one contact.");
        let selected: std::collections::BTreeSet<_> = keys.iter().map(String::as_str).collect();
        let rows: Vec<_> = self
            .list()
            .into_iter()
            .filter(|p| p["nodeKey"].as_str().is_some_and(|k| selected.contains(k)))
            .collect();
        ensure!(
            rows.len() == keys.len(),
            "Review the selected contacts again."
        );
        Ok(rows)
    }
}
