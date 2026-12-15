use super::*;

// Different databases have independent signed histories. Keep the sorted input
// order in the result even when the node answers out of order.
fn parallel<T: Sync, U: Send>(items: &[T], work: impl Fn(&T) -> U + Sync) -> Result<Vec<U>> {
    let mut results = Vec::with_capacity(items.len());
    let work = &work;
    for batch in items.chunks(4) {
        std::thread::scope(|scope| -> Result<()> {
            let jobs: Vec<_> = batch
                .iter()
                .map(|item| scope.spawn(move || work(item)))
                .collect();
            for job in jobs {
                results.push(job.join().map_err(|_| anyhow!("circle worker failed"))?);
            }
            Ok(())
        })?;
    }
    Ok(results)
}

impl Node {
    pub(super) fn prepare_circles(
        &self,
        dir: &Value,
        databases: &Keys,
        review: &Value,
    ) -> Result<Vec<Value>> {
        let mut owned = BTreeMap::new();
        for row in self.database_rows()?.into_iter().filter(can_manage) {
            owned.insert(string(&row, "id")?.to_owned(), row["name"].clone());
        }
        let ids: Vec<_> = databases.iter().cloned().collect();
        parallel(&ids, |id| {
            let Some(name) = owned.get(id) else {
                return json!({"databaseId":id,"name":id,"error":"This database is unavailable or you no longer own it."});
            };
            let mut plan = self
                .linked_plan(dir, id, &review[id])
                .unwrap_or_else(|e| json!({"error":e.to_string()}));
            plan["databaseId"] = json!(id);
            plan["name"] = name.clone();
            plan
        })
    }

    fn linked_plan(&self, dir: &Value, id: &str, choices: &Value) -> Result<Value> {
        let mut linked = vec![];
        for circle in array(dir, "circles")? {
            if let Some(role) = circle["links"].get(id) {
                linked.push(policy::normalized(
                    circle,
                    role.as_str().unwrap_or_default(),
                )?);
            }
        }
        let op = &dir["operations"][id];
        let direct = if op["status"] == "confirmed" {
            &Value::Null
        } else {
            &op["direct"]
        };
        self.plan_circle(id, &linked, choices, direct)
    }

    pub(super) fn replay_circles(
        &self,
        dir: &Value,
        plans: &mut [Value],
        review: &Value,
    ) -> Result<()> {
        let saved = plans
            .iter()
            .filter(|p| p["savedRequest"] == true)
            .map(|p| string(p, "databaseId").map(str::to_owned))
            .collect::<Result<Vec<_>>>()?;
        let reopened: Keys = parallel(&saved, |id| {
            self.resume_pending(id).ok().map(|_| id.clone())
        })?
        .into_iter()
        .flatten()
        .collect();
        if reopened.is_empty() {
            return Ok(());
        }
        // A saved update could belong to an unrelated action. Replan against the new roster.
        let refreshed = self.prepare_circles(dir, &reopened, review)?;
        for item in refreshed {
            if let Some(plan) = plans
                .iter_mut()
                .find(|p| p["databaseId"] == item["databaseId"])
            {
                *plan = item;
            }
        }
        Ok(())
    }

    fn apply_circle(&self, plan: &Value) -> Result<Value> {
        let id = string(plan, "databaseId")?;
        if array(plan, "ops")?.is_empty() {
            self.store_policy(id, &plan["policy"])?;
            Ok(json!({"entryHash":plan["entryHash"],"writerSeq":plan["writerSeq"]}))
        } else {
            self.apply_ops(id, &plan["ops"], &plan["policy"])
        }
    }

    fn deliver_circle(&self, plan: &Value) -> Value {
        let mut row =
            json!({"databaseId":plan["databaseId"],"name":plan["name"],"status":"pending"});
        if let Some(error) = plan.get("error") {
            row["error"] = error.clone();
            if let Some(conflicts) = plan.get("conflicts") {
                row["conflicts"] = conflicts.clone();
                row["status"] = json!("needsReview");
            }
            return row;
        }
        match self.apply_circle(plan) {
            Ok(reply) => {
                for field in ["entryHash", "writerSeq"] {
                    if reply[field].is_string() || reply[field].is_i64() || reply[field].is_u64() {
                        row[field] = reply[field].clone();
                    }
                }
                row["status"] = json!("confirmed");
            }
            Err(e) => row["error"] = json!(e.to_string()),
        }
        row
    }

    pub(super) fn finish_circles(&self, mut dir: Value, plans: &[Value]) -> Result<Value> {
        let outcomes = parallel(plans, |plan| self.deliver_circle(plan))?;
        let mut pending: Keys = serde_json::from_value(dir["pending"].clone())?;
        for outcome in &outcomes {
            let id = string(outcome, "databaseId")?;
            let confirmed = outcome["status"] == "confirmed";
            if confirmed {
                pending.remove(id);
            }
            let op = &dir["operations"][id];
            if op.is_null() || op["status"] == "confirmed" {
                continue;
            }
            let mut receipt = json!({"requestId":op["requestId"]});
            for key in ["databaseId", "status", "entryHash", "writerSeq", "error"] {
                if !outcome[key].is_null() {
                    receipt[key] = outcome[key].clone();
                }
            }
            if !confirmed && !op["direct"].is_null() {
                receipt["direct"] = op["direct"].clone();
            }
            dir["operations"][id] = receipt;
        }
        dir["pending"] = json!(pending);
        self.save_directory(&mut dir, None)?;
        Ok(json!({"databases":outcomes,"pending":pending}))
    }
}
