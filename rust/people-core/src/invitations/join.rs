use super::*;

const JOIN_NAMESPACE: Uuid = Uuid::from_u128(0x9342d6df_153e_48fb_a943_44a24c3c22bf);

impl Service<'_> {
    pub(super) fn join(&self, a: &Value, statement: &str, i: &Value) -> Result<Value> {
        let identity = self.identity()?;
        let node = string(identity, "node_key")?;
        ensure!(
            i["publisher"] != node,
            "the publisher cannot join its own invitation"
        );
        let key = format!("{}:{node}", string(i, "inviteId")?);
        let id = a["request_id"]
            .as_str()
            .filter(|s| !s.is_empty())
            .map(str::to_owned)
            .unwrap_or_else(|| Uuid::new_v5(&JOIN_NAMESPACE, key.as_bytes()).to_string());
        operation(&id)?;
        let _invite = self.journal.join_lock(i)?;
        let _operation = self.journal.lock(&id)?;
        if let Some(prior) = self.journal.load(&id)? {
            let state = self.journal.resolve(prior)?;
            ensure!(
                state["kind"] == "join" && state["statement"] == statement,
                "this operation ID belongs to a different join request"
            );
            return public(&state, &id);
        }
        ensure!(!expired(i)?, "this invitation has expired");
        if let Some(name) = a["name"].as_str() {
            checked_local_name(name)?
        }
        for other in self.journal.operations()? {
            if let Some(s) = self.journal.load(&other)? {
                if s["kind"] == "join"
                    && s["statement"] == statement
                    && s["recipient"] == node
                    && s["deviceId"] == identity["device_id"]
                {
                    self.journal
                        .save(&json!({"kind":"alias","operationId":id,"target":other}))?;
                    return public(&s, &id);
                }
            }
        }
        let name = self.available_name(i, &a["name"])?;
        let request = json!({
            "version": 1, "inviteId": i["inviteId"], "inviteHash": sha(statement),
            "requestId": id, "secret": i["secret"], "nodeKey": node,
            "encryptionKey": identity["encryption_key"]
        });
        let object = self.seal(REQUEST, &request, &i["encryptionKey"], &i["requestAddress"])?;
        let state = json!({
            "kind": "join", "operationId": id, "invite": i, "statement": statement,
            "status": "waiting", "name": name, "recipient": node,
            "deviceId": identity["device_id"], "requestObject": object
        });
        // The worker handles all network activity after this durable local request.
        self.journal.save(&state)?;
        public(&state, &id)
    }
    fn available_name(&self, i: &Value, name: &Value) -> Result<Value> {
        if name.is_null() {
            return Ok(Value::Null);
        }
        let rows = self.node.database_rows()?;
        if rows.iter().any(|r| r["id"] == i["databaseId"]) {
            return Ok(Value::Null);
        }
        ensure!(
            !rows.iter().any(|r| r["name"] == *name),
            "this local database name is already used; choose another name or omit --name"
        );
        Ok(name.clone())
    }
    pub(super) fn process_join(&self, s: &mut Value) -> Result<()> {
        let identity = self.identity()?;
        ensure!(
            identity["node_key"] == s["recipient"] && identity["device_id"] == s["deviceId"],
            "this join belongs to another recipient device"
        );
        if expired(&s["invite"])? {
            s["status"] = json!("expired");
            return self.journal.save(s);
        }
        if s["status"] == "waiting" {
            self.receive(s)?
        }
        if s["status"] == "downloading" {
            self.materialize(s)?
        }
        Ok(())
    }
    fn receive(&self, s: &mut Value) -> Result<()> {
        if s["requestUploaded"] != true {
            self.upload(s, "requestObject")?;
            s["requestUploaded"] = json!(true);
            self.journal.save(s)?;
        }
        let i = &s["invite"];
        let Some(obj) = self.fetch(i, "responseAddress")? else {
            return Ok(());
        };
        let (signer, r) = self.open(ACCEPT, &obj, &i["responseAddress"])?;
        check_binding(s, &r)?;
        ensure!(
            i["publisher"] == signer
                && r["recipient"] == s["recipient"]
                && r["requestId"] == s["operationId"]
                && r["databaseId"] == i["databaseId"]
                && r["role"] == i["role"]
                && r["expiresAt"] == i["expiresAt"],
            "acceptance differs from this recipient's invitation request"
        );
        if r["status"] == "cancelled" {
            s["status"] = json!("cancelled");
            return self.journal.save(s);
        }
        let grant = &r["grant"];
        checked_hex(grant, "entryHash")?;
        ensure!(
            grant["databaseId"] == i["databaseId"]
                && grant["role"] == i["role"]
                && grant["until_ms"] == i["expiresAt"],
            "acceptance names a different grant"
        );
        ensure!(
            r["link"]
                .as_str()
                .is_some_and(|l| l.starts_with("lastdb-read-v1.")),
            "acceptance contains invalid join material"
        );
        s["acceptance"] = r;
        s["status"] = json!("downloading");
        self.journal.save(s)
    }
    fn accept_invitation(&self, s: &Value) -> Result<Value> {
        self.db(
            "accept",
            json!({"link":s["acceptance"]["link"],"name":s["name"]}),
        )
    }
    fn materialize(&self, s: &mut Value) -> Result<()> {
        if s["attached"] != true {
            let reply = match self.accept_invitation(s) {
                Err(e)
                    if !s["name"].is_null()
                        && api_error(&e).is_some_and(|api| {
                            api.status == 400
                                && api.error.message == "database selector already in use"
                        }) =>
                {
                    // Keep the verified acceptance, retrying by database identity alone.
                    s["name"] = Value::Null;
                    self.journal.save(s)?;
                    self.accept_invitation(s)?
                }
                result => result?,
            };
            let db = &reply["database"];
            ensure!(
                db["id"] == s["invite"]["databaseId"]
                    && db["publisher"] == s["invite"]["publisher"],
                "LastDB accepted a different publisher or database"
            );
            s["attached"] = json!(true);
            self.journal.save(s)?;
        }
        let i = &s["invite"];
        let listing = self.db("list", json!({}))?;
        let Some(db) = array(&listing, "databases")?
            .iter()
            .find(|r| r["id"] == i["databaseId"])
        else {
            return Ok(());
        };
        if db["publisher"] != i["publisher"]
            || db["state"] != "ready"
            || !permission(&db["may"], string(i, "role")?)
        {
            return Ok(());
        }
        if let Some(app) = i["appId"].as_str() {
            let listing = self.db("schemas", json!({"database":i["databaseId"]}))?;
            let prefix = format!("{app}/");
            if !array(&listing, "schemas")?.iter().any(|schema| {
                if schema["owner_app_id"].is_null() {
                    schema["name"]
                        .as_str()
                        .is_some_and(|n| n.starts_with(&prefix))
                } else {
                    schema["owner_app_id"] == app
                }
            }) {
                return Ok(());
            }
        }
        s["status"] = json!("ready");
        clear(s, &["error"]);
        self.journal.save(s)
    }
}
fn permission(may: &Value, role: &str) -> bool {
    may["read"] == true
        && match role {
            "read" => true,
            "submit" => may["propose"] == true || may["write"] == true,
            "write" => may["write"] == true,
            _ => false,
        }
}
