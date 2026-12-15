use super::*;
use base64::{engine::general_purpose::STANDARD, Engine};

impl Service<'_> {
    fn call(&self, action: &'static str, body: Value) -> Result<Value> {
        self.action.set(action);
        self.node.mailbox(action, body)
    }
    pub(super) fn identity(&self) -> Result<&Value> {
        if let Some(identity) = self.identity.get() {
            return Ok(identity);
        }
        let reply = self.call("identity", json!({}))?;
        for field in ["node_key", "encryption_key", "device_id"] {
            checked_hex(&reply, field)?;
        }
        ensure!(
            matches!(reply["environment"].as_str(), Some("dev" | "prod")),
            "mailbox returned an invalid environment"
        );
        Ok(self.identity.get_or_init(|| reply))
    }
    pub(super) fn sign(&self, purpose: &str, payload: &Value) -> Result<String> {
        let reply = self.call("sign", json!({"purpose":purpose,"payload":payload}))?;
        Ok(reply["statement"]
            .as_str()
            .filter(|s| !s.is_empty())
            .context("mailbox returned an invalid signed statement")?
            .to_owned())
    }
    pub(super) fn verify(&self, purpose: &str, statement: &str) -> Result<(String, Value)> {
        let mut reply = self.call("verify", json!({"purpose":purpose,"statement":statement}))?;
        let signer = checked_hex(&reply, "signer")?.to_owned();
        ensure!(
            reply["payload"].is_object(),
            "mailbox returned an invalid verified statement"
        );
        Ok((signer, reply["payload"].take()))
    }
    pub(super) fn seal(
        &self,
        purpose: &str,
        payload: &Value,
        recipient: &Value,
        target: &Value,
    ) -> Result<Value> {
        let issued = now_ms();
        let plaintext = STANDARD.encode(self.sign(purpose, payload)?);
        let mut reply = self.call(
            "seal",
            json!({
                "header": {
                    "version": 1, "kind": "mailbox", "address": target,
                    "issued_at_ms": issued.to_string()
                },
                "recipient_key": recipient, "plaintext": plaintext
            }),
        )?;
        ensure!(
            reply["object"].as_str().is_some_and(|s| !s.is_empty()),
            "mailbox returned an invalid sealed message"
        );
        Ok(reply["object"].take())
    }
    pub(super) fn open(&self, purpose: &str, obj: &str, target: &Value) -> Result<(String, Value)> {
        let reply = self.call("open", json!({"object":obj}))?;
        ensure!(
            reply["header"]["kind"] == "mailbox" && reply["header"]["address"] == *target,
            "mailbox message names a different address"
        );
        let statement = STANDARD
            .decode(string(&reply, "plaintext")?)
            .ok()
            .and_then(|b| String::from_utf8(b).ok())
            .context("invalid mailbox message")?;
        self.verify(purpose, &statement)
    }
    pub(super) fn fetch(&self, i: &Value, key: &str) -> Result<Option<String>> {
        let reply = self.call(
            "fetch",
            json!({"kind":"mailbox","address":i[key],"environment":i["environment"]}),
        )?;
        if reply["object"].is_null() {
            return Ok(None);
        }
        Ok(Some(
            reply["object"]
                .as_str()
                .filter(|s| !s.is_empty())
                .context("mailbox returned an invalid object")?
                .to_owned(),
        ))
    }
    pub(super) fn upload(&self, s: &Value, key: &str) -> Result<()> {
        let mut body = json!({"object":s[key],"environment":s["invite"]["environment"]});
        if key == "requestObject" {
            body["voucher"] = s["invite"]["voucher"].clone()
        }
        self.call("upload", body)?;
        Ok(())
    }
    pub(super) fn register(&self, i: &Value) -> Result<()> {
        let hash = address("lastdb-invite-voucher-v1", checked_hex(i, "voucher")?)?;
        self.call(
            "register_voucher",
            json!({
                "voucher_hash": hash, "address": i["requestAddress"],
                "ends_at_ms": i["expiresAt"], "environment": i["environment"]
            }),
        )?;
        Ok(())
    }
}
