use crate::*;
use lastdb_app_client::{AppClient, CallOptions, Retry};
use std::{env, path::PathBuf, process::Command, time::Duration};

pub struct Node {
    pub client: AppClient,
    pub home: PathBuf,
    pub executable: PathBuf,
    pub grant_ms: i64,
}

impl Node {
    pub fn state_dir(&self) -> PathBuf {
        env::var_os("LASTDB_APP_DATA")
            .filter(|s| !s.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| self.home.clone())
    }
    pub fn new(home: PathBuf, executable: PathBuf, grant_ms: i64) -> Result<Self> {
        // Python hashes the resolved home when choosing a private invitation journal.
        let home = home
            .canonicalize()
            .with_context(|| format!("could not resolve {}", home.display()))?;
        let socket = match env::var_os("LASTDB_SOCKET_PATH").filter(|s| !s.is_empty()) {
            Some(p) => PathBuf::from(p),
            None => {
                let report = Command::new(&executable)
                    .arg("--data-dir")
                    .arg(&home)
                    .args(["status", "--json", "--timeout", "5"])
                    .output()?;
                let status: Value = serde_json::from_slice(&report.stdout)?;
                PathBuf::from(string(&status, "socket")?)
            }
        };
        let id = env::var("LASTDB_APP").unwrap_or_else(|_| APP_ID.into());
        let client = AppClient::at(&socket, APP_ID)
            .with_app_id(&id)
            .with_timeout(Duration::from_secs(95))
            .with_retry(Retry::NONE);
        Ok(Self {
            client,
            home,
            executable,
            grant_ms,
        })
    }
    pub fn check(&self) -> Result<Value> {
        let v = self
            .client
            .clone()
            .with_timeout(Duration::from_secs(5))
            .check_version()
            .map_err(|err| match err {
                lastdb_app_client::Error::Api(_) => operation_error("GET /app/v6/version", err),
                _ => anyhow!("People requires a LastDB node that speaks app API 6 ({err})"),
            })?;
        let version = serde_json::to_value(v)?;
        ensure!(
            array(&version, "extensions")?.contains(&json!("mailbox")),
            "People requires the LastDB mailbox app extension"
        );
        Ok(json!({"ready":true,"appApiVersion":version["app_api_version"]}))
    }
    pub fn db(&self, action: &str, mut body: Value) -> Result<Value> {
        let id = body
            .as_object_mut()
            .context("expected database parameters")?
            .remove("request_id");
        body.as_object_mut().unwrap().retain(|_, v| !v.is_null());
        body["action"] = json!(action);
        let options = CallOptions {
            idempotency_key: id.and_then(|v| v.as_str().map(str::to_owned)),
            ..CallOptions::NONE
        };
        Ok(serde_json::to_value(
            self.client
                .databases(&serde_json::from_value(body)?, &options)
                .map_err(|e| operation_error("POST /app/v6/x/databases", e))?,
        )?)
    }
    pub fn mailbox(&self, action: &str, mut body: Value) -> Result<Value> {
        ensure!(
            env::var("LASTDB_APP").as_deref() == Ok(APP_ID),
            "run through the installed People app launcher"
        );
        body["action"] = json!(action);
        Ok(serde_json::to_value(
            self.client
                .mailbox(&serde_json::from_value(body)?, &CallOptions::NONE)
                .map_err(|e| operation_error("POST /app/v6/x/mailbox", e))?,
        )?)
    }
    pub fn read(&self, mut reads: Vec<Value>) -> Result<Vec<Value>> {
        if reads.is_empty() {
            return Ok(vec![]);
        }
        for item in &mut reads {
            if let Some(range) = item.get_mut("range") {
                range["kind"] = json!("all");
                item["kind"] = json!("range");
            } else {
                item["kind"] = json!("key");
            }
        }
        let mut results = Vec::with_capacity(reads.len());
        for batch in reads.chunks(64) {
            results.extend(self.read_batch(batch)?);
        }
        Ok(results)
    }
    fn read_batch(&self, reads: &[Value]) -> Result<Vec<Value>> {
        let reply = self
            .client
            .read(
                &serde_json::from_value(json!({"reads":reads}))?,
                &CallOptions::NONE,
            )
            .map_err(|e| operation_error("POST /app/v6/read", e))?;
        let mut result = serde_json::to_value(reply)?;
        let rows = result["results"]
            .as_array_mut()
            .context("missing read results")?;
        ensure!(rows.len() == reads.len(), "incomplete read results");
        for row in rows.iter_mut() {
            if row["kind"] == "error" {
                let error = &row["error"];
                bail!(
                    "POST /app/v6/read returned HTTP 200 ({})",
                    string(error, "message")?
                )
            }
            ensure!(
                matches!(row["kind"].as_str(), Some("records" | "keys")),
                "unsupported read result"
            );
            if let Some(records) = row.get_mut("records").and_then(Value::as_array_mut) {
                for record in records {
                    let fields = record["record"].take();
                    record["fields"] = fields;
                }
            }
        }
        Ok(std::mem::take(rows))
    }
    pub fn get(&self, schema: &str, key: Value) -> Result<Option<Value>> {
        Ok(self.get_many(schema, vec![key])?.remove(0))
    }
    pub fn get_many(&self, schema: &str, keys: Vec<Value>) -> Result<Vec<Option<Value>>> {
        self.read(
            keys.into_iter()
                .map(|k| json!({"schema":schema,"key":point(k)}))
                .collect(),
        )?
        .into_iter()
        .map(|page| Ok(array(&page, "records")?.first().cloned()))
        .collect()
    }
    pub fn range(
        &self,
        schema: &str,
        hash: &str,
        limit: usize,
        cursor: Option<&str>,
        keys_only: bool,
    ) -> Result<Value> {
        let mut read = json!({"schema":schema,"range":{"hash":hash},"limit":limit});
        if let Some(c) = cursor {
            read["cursor"] = json!(c)
        }
        if keys_only {
            read["keys_only"] = json!(true)
        }
        Ok(self.read(vec![read])?.remove(0))
    }
    pub fn write(&self, mutations: Vec<Value>) -> Result<Vec<String>> {
        ensure!(
            !mutations.is_empty() && mutations.len() <= 1024,
            "invalid atomic mutation count"
        );
        let count = mutations.len();
        let reply = self
            .client
            .write(
                &serde_json::from_value(json!({"mutations":mutations}))?,
                &CallOptions::NONE,
            )
            .map_err(|e| operation_error("POST /app/v6/write", e))?;
        let value = serde_json::to_value(reply)?;
        ensure!(
            value["status"] == "applied",
            "LastDB queued this write; People requires an applied write"
        );
        let revisions: Vec<String> = serde_json::from_value(value["revisions"].clone())?;
        ensure!(revisions.len() == count, "incomplete write receipt");
        Ok(revisions)
    }
    pub fn put(
        &self,
        schema: &str,
        key: Value,
        fields: Value,
        previous: Option<&Value>,
    ) -> Result<String> {
        Ok(self
            .write(vec![mutation(schema, key, fields, previous)?])?
            .remove(0))
    }
}
fn point(key: Value) -> Value {
    if key.is_string() {
        json!({"hash":key})
    } else {
        key
    }
}
pub fn mutation(
    schema: &str,
    key: Value,
    fields: Value,
    previous: Option<&Value>,
) -> Result<Value> {
    let mut m = json!({"schema":schema,"key":point(key)});
    if let Some(old) = previous {
        m["revision"] = json!(string(old, "revision")?)
    }
    if fields.is_null() {
        ensure!(previous.is_some(), "delete needs a revision");
        m["op"] = json!("delete")
    } else {
        m["op"] = json!(if previous.is_some() {
            "replace"
        } else {
            "create"
        });
        m["record"] = fields
    }
    Ok(m)
}
pub fn api_error(err: &anyhow::Error) -> Option<&lastdb_app_client::ApiError> {
    match err.downcast_ref::<lastdb_app_client::Error>()? {
        lastdb_app_client::Error::Api(e) => Some(e),
        _ => None,
    }
}
pub fn status(err: &anyhow::Error) -> Option<u16> {
    api_error(err).map(|e| e.status)
}
// Preserve the typed refusal for retries and the public CLI diagnostic for callers.
fn operation_error(route: &str, e: lastdb_app_client::Error) -> anyhow::Error {
    if let lastdb_app_client::Error::Api(api) = &e {
        let message = format!(
            "{route} returned HTTP {} ({})",
            api.status, api.error.message
        );
        return anyhow::Error::new(e).context(message);
    }
    e.into()
}
