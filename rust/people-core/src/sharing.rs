//! Only LastDB's signed grant history determines access.
use crate::*;
mod consent;
mod updates;

fn no_account(error: &anyhow::Error) -> bool {
    api_error(error).is_some_and(|e| e.status == 409 && e.code().as_str() == "no_cloud_account")
}

fn valid_role(role: &str) -> bool {
    matches!(role, "read" | "submit" | "write")
}

impl Node {
    pub fn create_database(&self, name: &str, request_id: Option<&str>) -> Result<Value> {
        let reply = self.db("create", json!({"name":name,"request_id":request_id}))?;
        Ok(database_row(reply["database"].clone()))
    }

    fn sharing_owner(&self, selector: &str) -> Result<Value> {
        let rows = self.database_rows()?;
        selected_from(&rows, selector)
            .ok()
            .filter(can_manage)
            .with_context(|| {
                format!("{selector} needs an owned database with a supported sharing format")
            })
    }

    fn chain_call(&self, action: &str, body: Value) -> Result<Value> {
        const FIRST_SNAPSHOT: &str =
            "this database must publish its first snapshot before signing authority entries";
        self.db(action, body).map_err(|err| {
            let Some(api) = api_error(&err).filter(|api| api.status == 503) else {
                return err;
            };
            let msg = api.error.message.as_str();
            match (api.code().as_str(), msg) {
                ("share_configuration_unconfirmed", _) | (_, "signed grant was not confirmed") => err,
                ("busy", FIRST_SNAPSHOT) => anyhow!(
                    "the database must publish its first snapshot before signing authority entries; run the same command again"
                ),
                _ => anyhow!("{}; run the same command again", msg.trim_end_matches('.')),
            }
        })
    }

    fn history(&self, id: &str, action: &str) -> Result<Value> {
        let reply = self.chain_call(action, json!({"database":id}))?;
        ensure!(
            reply["database"] == id,
            "LastDB returned {action} for a different database"
        );
        Ok(reply)
    }

    pub fn configuration(&self, id: &str) -> Result<Value> {
        let grants = self.history(id, "grants")?;
        let heads = self.history(id, "heads")?;
        let heads: Vec<Value> = array(&heads, "heads")?
            .iter()
            .map(|h| {
                json!({"deviceId": h["stream"], "writerSeq": h["seq"],
                    "entryHash": h["entry_id"]})
            })
            .collect();
        let mut members = vec![];
        let mut ends = json!({});
        let mut renew = json!({});
        for grant in array(&grants, "members")? {
            let key = grant["signer"]
                .as_str()
                .context("LastDB returned an invalid grant member")?;
            ensure!(
                grant["role"].as_str().is_some_and(valid_role),
                "LastDB returned an invalid grant member"
            );
            members.push(json!({"nodeKey":key,"role":grant["role"],"state":"active"}));
            if let Some(end) = grant["until_ms"].as_i64() {
                ends[key] = json!(end)
            }
            if let Some(end) = grant["renew_until_ms"].as_i64() {
                renew[key] = json!(end)
            }
        }
        if grants["any"] == "read" {
            members.push(json!({"nodeKey":"any","role":"read","state":"active"}));
            if let Some(end) = grants["any_until_ms"].as_i64() {
                ends["any"] = json!(end)
            }
            if let Some(end) = grants["any_renew_until_ms"].as_i64() {
                renew["any"] = json!(end)
            }
        }
        let mut row = json!({"databaseId":id,"members":members,"grantEnds":ends,
            "renewUntil":renew,"heads":heads,"relays":self.history(id,"relays")?["urls"]});
        if let Some(any) = grants.get("any") {
            row["any"] = any.clone()
        }
        if !grants["seq"].is_null() {
            row["writerSeq"] = grants["seq"].clone()
        }
        if !grants["entry_id"].is_null() {
            row["entryHash"] = grants["entry_id"].clone();
        } else if let Some(top) = heads
            .iter()
            .rev()
            .max_by_key(|h| h["writerSeq"].as_u64().unwrap_or(0))
        {
            // Before the first grant, use the highest head only for comparing policy edits.
            if top["entryHash"].as_str().is_some_and(|s| !s.is_empty()) {
                row["entryHash"] = top["entryHash"].clone();
                if row["writerSeq"].is_null() && !top["writerSeq"].is_null() {
                    row["writerSeq"] = top["writerSeq"].clone();
                }
            }
        }
        Ok(row)
    }

    pub(crate) fn configuration_row(&self, db: &Value) -> Result<Value> {
        let id = string(db, "id")?;
        let mut row = json!({"databaseId":id,"name":db["name"]});
        match self.configuration(id) {
            Ok(Value::Object(fields)) => row.as_object_mut().unwrap().extend(fields),
            Ok(_) => bail!("invalid sharing configuration"),
            Err(e) => {
                if let Some(code) = status(&e) {
                    row["status"] = json!("unavailable");
                    row["httpStatus"] = json!(code);
                } else if matches!(
                    e.downcast_ref::<lastdb_app_client::Error>(),
                    Some(lastdb_app_client::Error::Transport(_))
                ) {
                    row["status"] = json!("unavailable");
                } else {
                    return Err(e);
                }
            }
        }
        Ok(row)
    }

    pub fn configurations(&self, selector: Option<&str>) -> Result<Vec<Value>> {
        if let Some(name) = selector.filter(|s| !s.is_empty()) {
            return Ok(vec![self.configuration_row(&self.sharing_owner(name)?)?]);
        }
        let owned: Vec<_> = self
            .database_rows()?
            .into_iter()
            .filter(can_manage)
            .collect();
        let mut rows = Vec::with_capacity(owned.len());
        for chunk in owned.chunks(4) {
            std::thread::scope(|scope| -> Result<()> {
                let jobs: Vec<_> = chunk
                    .iter()
                    .map(|db| scope.spawn(move || self.configuration_row(db)))
                    .collect();
                for job in jobs {
                    rows.push(job.join().map_err(|_| anyhow!("sharing worker failed"))??);
                }
                Ok(())
            })?;
        }
        Ok(rows)
    }
}
