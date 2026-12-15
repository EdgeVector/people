use super::*;

fn impact(plan: &Value) -> Result<Value> {
    let mut row = json!({"databaseId":plan["databaseId"],"name":plan["name"]});
    if let Some(error) = plan.get("error") {
        row["error"] = error.clone();
        if let Some(conflicts) = plan.get("conflicts") {
            row["conflicts"] = conflicts.clone()
        }
        return Ok(row);
    }
    let previous = array(plan, "previous")?;
    let mut changes = vec![];
    for member in array(plan, "members")? {
        let before = previous.iter().find(|m| m["nodeKey"] == member["nodeKey"]);
        if before != Some(member) {
            changes.push(json!({"nodeKey":member["nodeKey"],"before":before,"after":member}));
        }
    }
    row["entryHash"] = plan["entryHash"].clone();
    row["writerSeq"] = plan["writerSeq"].clone();
    row["changes"] = json!(changes);
    Ok(row)
}

fn links(circle: &Value) -> Result<&serde_json::Map<String, Value>> {
    circle["links"]
        .as_object()
        .context("select the databases linked to this circle")
}

impl Node {
    fn replacement(
        &self,
        prior: &[Value],
        change: &Value,
        remove: bool,
    ) -> Result<(Vec<Value>, Keys)> {
        let id = string(change, "id")?;
        ensure!(
            Uuid::parse_str(id).is_ok_and(|uuid| uuid.to_string() == id),
            "select a circle by its ID"
        );
        let previous = prior.iter().find(|c| c["id"] == id);
        let mut desired: Vec<_> = prior.iter().filter(|c| c["id"] != id).cloned().collect();
        let mut databases = Keys::new();
        if let Some(old) = previous {
            databases.extend(links(old)?.keys().cloned());
        }
        if remove {
            ensure!(previous.is_some(), "this circle no longer exists");
            return Ok((desired, databases));
        }
        let mut row = policy::normalized(change, "read")?;
        let name = fold(string(&row, "name")?);
        ensure!(
            !desired
                .iter()
                .any(|c| c["name"].as_str().is_some_and(|s| fold(s) == name)),
            "use a unique circle name"
        );
        let keys: Vec<String> = serde_json::from_value(row["members"].clone())?;
        let contacts = self.contacts(&keys)?;
        ensure!(
            keys.iter().all(|key| contacts.get(key).is_some()),
            "save verified contacts before adding circle members"
        );
        let bindings = links(change)?;
        ensure!(
            bindings
                .values()
                .all(|role| matches!(role.as_str(), Some("read" | "submit" | "write"))),
            "a circle gives read, submit or write on a linked database"
        );
        databases.extend(bindings.keys().cloned());
        if let Some(old) =
            previous.filter(|old| old["name"] == row["name"] && old["members"] == row["members"])
        {
            databases.retain(|db| old["links"][db] != change["links"][db]);
        }
        row.as_object_mut().unwrap().remove("role");
        row["links"] = change["links"].clone();
        desired.push(row);
        desired.sort_by_key(|c| c["id"].as_str().unwrap().to_owned());
        Ok((desired, databases))
    }

    fn circle_preview(&self, token: &str, plans: &[Value]) -> Result<Value> {
        let databases = plans.iter().map(impact).collect::<Result<Vec<_>>>()?;
        let mut keys = Keys::new();
        for row in &databases {
            for field in ["changes", "conflicts"] {
                for item in row[field].as_array().into_iter().flatten() {
                    keys.insert(string(item, "nodeKey")?.to_owned());
                }
            }
        }
        let mut names = json!({});
        if let Ok(people) = self.contacts(&keys.into_iter().collect::<Vec<_>>()) {
            if let Some(entries) = people.as_object() {
                for (key, person) in entries {
                    names[key] = person["display_name"].clone();
                }
            }
        }
        Ok(json!({"token":token,"databases":databases,"contactNames":names}))
    }

    // Caller holds circle_lock across preview, confirmation and apply.
    pub fn edit_locked(
        &self,
        args: &Value,
        apply: bool,
        operation: Option<&Value>,
        remove_request: Option<Value>,
    ) -> Result<Value> {
        let mut dir = self.directory()?;
        let mut pending: Keys = serde_json::from_value(dir["pending"].clone())?;
        let retrying = args.get("circle").is_none() && operation.is_none();
        let mut databases = Keys::new();
        if let Some(change) = args.get("circle") {
            let (desired, affected) =
                self.replacement(array(&dir, "circles")?, change, args["remove"] == true)?;
            dir["circles"] = Value::Array(desired);
            databases = affected;
        }
        if let Some(op) = operation {
            let id = string(op, "databaseId")?;
            databases.insert(id.to_owned());
            dir["operations"][id] = op.clone();
            dir["operations"][id]["status"] = json!("pending");
        }
        if retrying {
            databases = pending.clone();
            if let Some(id) = args["databaseId"].as_str() {
                databases.retain(|db| db == id);
            }
            ensure!(
                !databases.is_empty(),
                "there is no pending circle update for the selection"
            );
        } else {
            ensure!(pending.is_disjoint(&databases),"finish the pending sharing update for the affected database before changing it again");
        }
        let review = &args["review"];
        let mut plans = self.prepare_circles(&dir, &databases, review)?;
        // Sync can rematerialize identical records with new revisions. Hash the decision only.
        let token = sha(&encoded(&json!([dir["circles"], plans, operation])));
        if !apply {
            return self.circle_preview(&token, &plans);
        }
        ensure!(args["token"] == token, STALE);
        ensure!(
            retrying
                || !plans
                    .iter()
                    .any(|p| p.get("error").is_some() && p.get("conflicts").is_none()),
            "resolve the unavailable databases before applying this edit"
        );
        ensure!(
            operation.is_none() || !plans.iter().any(|p| p.get("error").is_some()),
            "resolve the outside grants in the preview before approving this request"
        );
        pending.extend(databases);
        dir["pending"] = json!(pending);
        self.save_directory(&mut dir, remove_request)?;
        if retrying {
            self.replay_circles(&dir, &mut plans, review)?;
        }
        self.finish_circles(dir, &plans)
    }
}
