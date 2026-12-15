//! Owner review and durable receipts for app-proposed sharing changes.
use crate::*;
use declaration::request_id;

mod declaration;
mod edits;
mod index;

const MISSING: &str = "sharing request does not exist";

fn decode(record: &Value, id: &str) -> Result<Value> {
    let data: Value = serde_json::from_str(string(&record["fields"], "request")?)?;
    ensure!(
        data["declaration"]["requestId"] == id,
        "sharing request ID does not match its record"
    );
    Ok(data)
}

fn active_operation<'a>(directory: &'a Value, request: &Value) -> Result<&'a Value> {
    Ok(&directory["operations"][string(&request["change"], "databaseId")?])
}

fn outcome(request: &Value, receipt: &Value) -> Value {
    let change = &request["change"];
    let mut result = json!({"requestId":request["requestId"],"appId":request["appId"],
        "databaseId":change["databaseId"],"change":change,"status":"awaitingApproval"});
    for key in ["status", "entryHash", "writerSeq", "error"] {
        if !receipt[key].is_null() {
            result[key] = receipt[key].clone();
        }
    }
    result
}

impl Node {
    pub fn request_command(&self, cmd: &str, a: &Value) -> Result<Value> {
        match cmd {
            "request submit" => self.submit_request(declaration::submitted()?),
            "request list" => self.awaiting_requests(a["cursor"].as_str()),
            "request status" => self.request_status(request_id(&a["request_id"])?),
            "request show" | "request approve" => {
                let review = self.review(a)?;
                let _lock = self.circle_lock()?;
                let id = request_id(&a["request_id"])?;
                let preview = self.review_request(id, &review, None)?;
                if cmd == "request show" || preview.get("token").is_none() {
                    return Ok(preview);
                }
                circles::confirm(&preview, &a["token"], false)?;
                self.review_request(id, &review, Some(&preview["token"]))
            }
            "request decline" => {
                let _lock = self.circle_lock()?;
                self.decline_request(request_id(&a["request_id"])?)
            }
            "grant set" | "grant remove" => self.owner_grant(cmd, a),
            _ => bail!("unknown sharing command {cmd}"),
        }
    }

    fn load_request(&self, id: &str) -> Result<Option<(Value, Value)>> {
        self.get(SHARING_REQUEST_SCHEMA, json!(id))?
            .map(|record| {
                let data = decode(&record, id)?;
                Ok((record, data))
            })
            .transpose()
    }

    fn save_request(
        &self,
        id: &str,
        data: &Value,
        previous: Option<&Value>,
        index_change: Option<Value>,
    ) -> Result<()> {
        let fields = json!({"request":circles::encoded(data)});
        let update = mutation(SHARING_REQUEST_SCHEMA, json!(id), fields, previous)?;
        let mut writes = vec![update];
        writes.extend(index_change);
        self.write(writes)?;
        Ok(())
    }

    fn submit_request(&self, request: Value) -> Result<Value> {
        let id = string(&request, "requestId")?;
        if let Some((_, data)) = self.load_request(id)? {
            return self.replay_request(&request, &data);
        }
        let change = &request["change"];
        let invalid = "select an existing circle and an owned whole-database share";
        if let Some(circle) = change["circleId"].as_str() {
            ensure!(
                array(&self.directory()?, "circles")?
                    .iter()
                    .any(|row| row["id"] == circle),
                "{invalid}"
            );
        }
        ensure!(
            self.database_rows()?
                .iter()
                .any(|row| row["id"] == change["databaseId"] && can_manage(row)),
            "{invalid}"
        );
        let data = json!({"declaration":request});
        match self.save_request(id, &data, None, Some(index::add(&request)?)) {
            Ok(()) => Ok(outcome(&request, &Value::Null)),
            Err(error) if status(&error) == Some(409) => {
                let prior = self
                    .load_request(id)?
                    .map(|(_, data)| data)
                    .unwrap_or_default();
                self.replay_request(&request, &prior)
            }
            Err(error) => Err(error),
        }
    }

    fn replay_request(&self, request: &Value, prior: &Value) -> Result<Value> {
        ensure!(
            &prior["declaration"] == request,
            "this request ID belongs to a different declaration"
        );
        self.request_status(string(request, "requestId")?)
    }

    fn request_status(&self, id: &str) -> Result<Value> {
        let (_, data) = self.load_request(id)?.context(MISSING)?;
        let request = &data["declaration"];
        if let Some(receipt) = data.get("receipt") {
            return Ok(outcome(request, receipt));
        }
        let directory = self.directory()?;
        let active = active_operation(&directory, request)?;
        if active["requestId"] == id {
            return Ok(outcome(request, active));
        }
        // Another edit could have archived this receipt between the two reads.
        if !active.is_null() {
            let (_, latest) = self.load_request(id)?.context(MISSING)?;
            return Ok(outcome(request, &latest["receipt"]));
        }
        Ok(outcome(request, &Value::Null))
    }

    fn decline_request(&self, id: &str) -> Result<Value> {
        let (record, mut data) = self.load_request(id)?.context(MISSING)?;
        let request = &data["declaration"];
        if data["receipt"]["status"] == "declined" {
            return Ok(outcome(request, &data["receipt"]));
        }
        let directory = self.directory()?;
        let active = active_operation(&directory, request)?;
        ensure!(
            data["receipt"].is_null() && active["requestId"] != id,
            "only requests awaiting approval can be declined"
        );
        data["receipt"] = json!({"status":"declined"});
        self.save_request(id, &data, Some(&record), self.remove_pending_request(id)?)?;
        Ok(outcome(&data["declaration"], &data["receipt"]))
    }

    fn archive_request(&self, active: &Value) -> Result<()> {
        if active["status"] == "confirmed" {
            let id = request_id(&active["requestId"])?;
            if let Some((record, mut data)) = self.load_request(id)? {
                if data.get("receipt").is_none() {
                    data["receipt"] = active.clone();
                    self.save_request(id, &data, Some(&record), None)?;
                }
            }
        }
        Ok(())
    }
}
