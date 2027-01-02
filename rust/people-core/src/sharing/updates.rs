use super::{no_account, valid_role};
use crate::*;

const RENEW_FOR_MS: i64 = 365 * 86_400_000;

fn pending_request(record: Option<&Value>) -> Result<Option<&str>> {
    Ok(record
        .map(|row| string(&row["fields"], "request"))
        .transpose()?
        .filter(|s| !s.is_empty()))
}

fn receipt(id: &str, ack: &Value, action: &str) -> Result<Value> {
    ensure!(
        ack["database"] == id
            && ack["until_ms"].is_i64()
            && ack["entry_id"].as_str().is_some_and(|s| !s.is_empty())
            && ack["seq"].is_u64(),
        "LastDB returned a mismatched {action} acknowledgement"
    );
    Ok(json!({"databaseId":id,"entryHash":ack["entry_id"],"writerSeq":ack["seq"]}))
}

impl Node {
    pub(crate) fn sign_grant(&self, id: &str, key: &str, role: &str) -> Result<Value> {
        ensure!(valid_role(role), "choose read, submit, or write");
        let renew = now_ms() + RENEW_FOR_MS;
        let ack = self.chain_call(
            "grant",
            json!({"database":id,"grantee":key,"role":role,
            "period_ms":self.grant_ms,"renew_until_ms":renew}),
        )?;
        ensure!(
            ack["role"] == role
                && ack["period_ms"] == self.grant_ms
                && ack["renew_until_ms"] == renew,
            "LastDB returned a mismatched grant acknowledgement"
        );
        let mut row = receipt(id, &ack, "grant")?;
        row["role"] = json!(role);
        row["untilMs"] = ack["until_ms"].clone();
        Ok(row)
    }

    pub(crate) fn stop_renewal(&self, id: &str, key: &str) -> Result<Value> {
        let ack = self.chain_call("remove_member", json!({"database":id,"grantee":key}))?;
        ensure!(
            ack["renew_until_ms"].is_i64(),
            "LastDB returned a mismatched remove_member acknowledgement"
        );
        let mut row = receipt(id, &ack, "remove_member")?;
        row["untilMs"] = ack["until_ms"].clone();
        row["renewUntilMs"] = ack["renew_until_ms"].clone();
        Ok(row)
    }

    pub fn apply_ops(&self, id: &str, ops: &Value, policy: &Value) -> Result<Value> {
        let previous = self.get(SHARING_UPDATE_SCHEMA, json!(id))?;
        ensure!(
            pending_request(previous.as_ref())?.is_none(),
            "finish the pending sharing change first"
        );
        let current = self.configuration(id)?;
        let request = json!({"requestId":uuid::Uuid::new_v4().to_string(),"ops":ops,
            "expectedEntryHash":current["entryHash"],"circles":policy});
        let revision = self.put(
            SHARING_UPDATE_SCHEMA,
            json!(id),
            json!({"request":request.to_string()}),
            previous.as_ref(),
        )?;
        self.finish_update(id, &json!({"revision":revision}), &request)?
            .context("sharing changed while you edited it; review the current grants")
    }

    pub fn pending_edit(&self, id: &str) -> Result<Value> {
        let saved = self.get(SHARING_UPDATE_SCHEMA, json!(id))?;
        let Some(encoded) = pending_request(saved.as_ref())? else {
            return Ok(Value::Null);
        };
        let request: Value = serde_json::from_str(encoded)?;
        Ok(json!({"ops":array(&request,"ops")?,"expectedEntryHash":request["expectedEntryHash"]}))
    }

    pub fn resume_pending(&self, id: &str) -> Result<()> {
        if let Some(saved) = self.get(SHARING_UPDATE_SCHEMA, json!(id))? {
            if let Some(encoded) = pending_request(Some(&saved))? {
                self.finish_update(id, &saved, &serde_json::from_str(encoded)?)?;
            }
        }
        Ok(())
    }

    fn clear_update(&self, id: &str, saved: &Value) -> Result<()> {
        match self.put(
            SHARING_UPDATE_SCHEMA,
            json!(id),
            json!({"request":""}),
            Some(saved),
        ) {
            Err(e) if status(&e) != Some(409) => Err(e),
            _ => Ok(()),
        }
    }

    fn finish_update(&self, id: &str, saved: &Value, request: &Value) -> Result<Option<Value>> {
        let result = match self.sign_update(id, request) {
            Ok(receipt) => receipt,
            Err(e) if status(&e) == Some(409) && !no_account(&e) => None,
            Err(e) => {
                if matches!(status(&e), Some(400 | 403 | 404)) {
                    self.clear_update(id, saved)?;
                }
                return Err(e);
            }
        };
        // A moved chain invalidates the plan. Never record its policy as confirmed.
        if result.is_some() {
            if let Some(policy) = request.get("circles") {
                self.store_policy(id, policy)?;
            }
        }
        self.clear_update(id, saved)?;
        Ok(result)
    }

    fn sign_update(&self, id: &str, request: &Value) -> Result<Option<Value>> {
        if request["expectedEntryHash"] != self.configuration(id)?["entryHash"] {
            return Ok(None);
        }
        // Each operation appends to the same publisher chain in order.
        let mut last = None;
        for op in array(request, "ops")? {
            last = Some(match string(op, "op")? {
                "grant" => self.sign_grant(id, string(op, "nodeKey")?, string(op, "role")?)?,
                "remove" => self.stop_renewal(id, string(op, "nodeKey")?)?,
                _ => bail!("unknown sharing operation"),
            });
        }
        Ok(last)
    }
}
