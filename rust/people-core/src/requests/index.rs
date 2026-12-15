use super::{active_operation, decode};
use crate::*;

fn index_key(id: &str) -> Value {
    json!({"hash":"awaiting","range":id})
}

pub(super) fn add(request: &Value) -> Result<Value> {
    let id = string(request, "requestId")?;
    let fields = json!({"request_id":id,"app_id":request["appId"],"database_id":request["change"]["databaseId"]});
    mutation(PENDING_SHARING_REQUEST_SCHEMA, index_key(id), fields, None)
}

fn remove(id: &str, row: &Value) -> Result<Value> {
    mutation(
        PENDING_SHARING_REQUEST_SCHEMA,
        index_key(id),
        Value::Null,
        Some(row),
    )
}

impl Node {
    pub(super) fn remove_pending_request(&self, id: &str) -> Result<Option<Value>> {
        self.get(PENDING_SHARING_REQUEST_SCHEMA, index_key(id))?
            .map(|row| remove(id, &row))
            .transpose()
    }

    pub(super) fn awaiting_requests(&self, cursor: Option<&str>) -> Result<Value> {
        let page = self.range(
            PENDING_SHARING_REQUEST_SCHEMA,
            "awaiting",
            64,
            cursor,
            false,
        )?;
        let rows = array(&page, "records")?;
        let mut pending = Vec::new();
        let mut decided = Vec::new();
        if !rows.is_empty() {
            let ids = rows
                .iter()
                .map(|row| string(&row["fields"], "request_id").map(Value::from))
                .collect::<Result<Vec<_>>>()?;
            // A replacement operation archives the prior receipt before it becomes visible.
            // Read operations first so a concurrent replacement cannot hide a decision.
            let directory = self.directory()?;
            let records = self.get_many(SHARING_REQUEST_SCHEMA, ids)?;
            for (row, record) in rows.iter().zip(records) {
                let Some(record) = record else { continue };
                let id = string(&row["fields"], "request_id")?;
                let saved = decode(&record, id)?;
                let request = &saved["declaration"];
                let active = active_operation(&directory, request)?;
                if saved.get("receipt").is_some() || active["requestId"] == id {
                    decided.push(remove(id, row)?);
                } else {
                    pending.push(json!({"requestId":id,"appId":request["appId"],"databaseId":request["change"]["databaseId"]}));
                }
            }
        }
        if !decided.is_empty() {
            if let Err(error) = self.write(decided) {
                // A concurrent owner command may already have pruned these entries.
                if status(&error) != Some(409) {
                    return Err(error);
                }
            }
        }
        Ok(json!({"requests":pending,"nextCursor":page["next_cursor"]}))
    }
}
