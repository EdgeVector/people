use super::*;

const KINDS: [(&str, &str, &str); 2] = [
    (CIRCLE_SCHEMA, "circles", "circle_id"),
    (DATABASE_UPDATE_SCHEMA, "databases", "database_id"),
];

impl Node {
    pub fn directory(&self) -> Result<Value> {
        let mut rows = json!({"circles":{},"databases":{}});
        let mut active: Vec<_> = KINDS.into_iter().map(|kind| (kind, Value::Null)).collect();
        while !active.is_empty() {
            let reads = active
                .iter()
                .map(|((schema, hash, _), cursor)| {
                    let mut read = json!({"schema":schema,"range":{"hash":hash},"limit":64});
                    if !cursor.is_null() {
                        read["cursor"] = cursor.clone()
                    }
                    read
                })
                .collect();
            let pages = self.read(reads)?;
            for (((_, hash, key), cursor), page) in active.iter_mut().zip(pages) {
                for row in array(&page, "records")? {
                    let id = string(&row["fields"], key)?;
                    rows[*hash][id] = row.clone();
                }
                *cursor = page["next_cursor"].clone();
            }
            active.retain(|(_, cursor)| cursor.as_str().is_some_and(|s| !s.is_empty()));
        }
        let mut circles = vec![];
        let mut pending = Keys::new();
        let mut operations = json!({});
        for (id, row) in rows["circles"].as_object().unwrap() {
            let fields = &row["fields"];
            let members: Value = serde_json::from_str(string(fields, "members")?)?;
            let links: Value = serde_json::from_str(string(fields, "links")?)?;
            circles.push(
                json!({"id":id,"name":string(fields,"name")?,"members":members,"links":links}),
            );
        }
        circles.sort_by_key(|c| c["id"].as_str().unwrap().to_owned());
        for (id, row) in rows["databases"].as_object().unwrap() {
            let fields = &row["fields"];
            if fields["pending"] == true {
                pending.insert(id.clone());
            }
            let op: Value = serde_json::from_str(string(fields, "operation")?)?;
            if !op.is_null() {
                operations[id] = op
            }
        }
        Ok(json!({"circles":circles,"pending":pending,"operations":operations,"rows":rows}))
    }

    // Keep the write receipt's revisions for the second, post-delivery save.
    pub(super) fn save_directory(&self, dir: &mut Value, extra: Option<Value>) -> Result<()> {
        let mut desired = json!({"circles":{},"databases":{}});
        for circle in array(dir, "circles")? {
            let id = string(circle, "id")?;
            desired["circles"][id] = json!({
                "circle_id":id, "name":circle["name"],
                "members":encoded(&circle["members"]), "links":encoded(&circle["links"])
            });
        }
        let pending: Keys = serde_json::from_value(dir["pending"].clone())?;
        let ops = &dir["operations"];
        for id in pending
            .iter()
            .chain(ops.as_object().context("invalid operations")?.keys())
        {
            desired["databases"][id] = json!({"database_id":id,"pending":pending.contains(id),"operation":encoded(&ops[id])});
        }
        let mut changes = vec![];
        let mut targets = vec![];
        for (schema, hash, _) in KINDS {
            let wanted = desired[hash].as_object().unwrap();
            let stored = dir["rows"][hash]
                .as_object()
                .context("invalid circle directory")?;
            for id in wanted.keys().chain(stored.keys()).collect::<BTreeSet<_>>() {
                let fields = &desired[hash][id];
                let previous = stored.get(id);
                if previous.is_some_and(|old| &old["fields"] == fields) {
                    continue;
                }
                changes.push(mutation(
                    schema,
                    json!({"hash":hash,"range":id}),
                    fields.clone(),
                    previous,
                )?);
                targets.push((hash, id.clone(), fields.clone()));
            }
        }
        changes.extend(extra);
        if changes.is_empty() {
            return Ok(());
        }
        let revisions = self.write(changes)?;
        for ((hash, id, fields), revision) in targets.into_iter().zip(revisions) {
            let stored = dir["rows"][hash].as_object_mut().unwrap();
            if fields.is_null() {
                stored.remove(&id);
            } else {
                stored.insert(id, json!({"fields":fields,"revision":revision}));
            }
        }
        Ok(())
    }

    pub fn schemas(&self, id: &str) -> Result<Value> {
        let reply = self.db(
            "schemas",
            json!({"database":id,"include_definition_ids":true}),
        )?;
        let mut result = json!({});
        for row in array(&reply, "schemas")? {
            if row["state"] == "available"
                && row["definition_id"].as_str().is_some_and(|s| !s.is_empty())
            {
                result[string(row, "name")?] = row["definition_id"].clone();
            }
        }
        Ok(result)
    }

    pub(super) fn circle_policy(&self, id: &str) -> Result<Value> {
        let Some(row) = self.get(CIRCLE_POLICY_SCHEMA, json!(id))? else {
            return Ok(json!({"circles":[],"direct":{}}));
        };
        let saved: Value = serde_json::from_str(string(&row["fields"], "circles")?)?;
        if saved.is_array() {
            return Ok(json!({"circles":saved,"direct":{}}));
        }
        array(&saved, "circles")?;
        ensure!(saved["direct"].is_object(), "invalid circle policy");
        Ok(saved)
    }

    pub fn describe(&self, id: &str) -> Result<Value> {
        Ok(self.circle_policy(id)?["circles"].take())
    }

    pub fn store_policy(&self, id: &str, policy: &Value) -> Result<()> {
        let previous = self.get(CIRCLE_POLICY_SCHEMA, json!(id))?;
        let data = ascii_json(&policy.to_string());
        if !previous
            .as_ref()
            .is_some_and(|row| row["fields"]["circles"] == data)
        {
            self.put(
                CIRCLE_POLICY_SCHEMA,
                json!(id),
                json!({"circles":data}),
                previous.as_ref(),
            )?;
        }
        Ok(())
    }
}
