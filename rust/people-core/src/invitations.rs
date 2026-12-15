//! Single-use invitations. Only the native grant and its publication receipt authorize access.
use crate::*;
use std::{
    cell::{Cell, OnceCell},
    io::Write,
};
use uuid::Uuid;
mod failure;
mod join;
mod mailbox;
mod owner;
mod store;
mod wire;
mod worker;
use store::{operation, Journal};
use wire::*;

struct Service<'a> {
    node: &'a Node,
    journal: &'a Journal,
    identity: OnceCell<Value>,
    action: Cell<&'static str>,
}

impl Node {
    pub fn invitations(&self, cmd: &str, a: &Value) -> Result<Value> {
        ensure!(
            std::env::var("LASTDB_APP").as_deref() == Ok(APP_ID),
            "run invitations through the installed People app launcher"
        );
        let journal = Journal::new(self)?;
        let service = Service::new(self, &journal);
        match cmd {
            "invitation create" => {
                let result = service.create(a)?;
                if a["serve"] != true {
                    return Ok(result);
                }
                {
                    let mut out = std::io::stdout().lock();
                    writeln!(out, "{result}")?;
                    out.flush()?;
                }
                self.watch_invitations(&journal, 2000, false)
            }
            "invitation join" | "invitation inspect" => {
                let statement = read_statement(a)?;
                let (signer, i) = service.verify(INVITE, &statement)?;
                check_invite(&signer, &i)?;
                checked_app(&a["app"])?;
                ensure!(
                    a["app"].is_null() || a["app"] == i["appId"],
                    "this invitation belongs to another app"
                );
                if cmd == "invitation join" {
                    service.join(a, &statement, &i)
                } else {
                    ensure!(!expired(&i)?, "this invitation has expired");
                    Ok(summary(&i))
                }
            }
            "invitation status" => {
                let id = string(a, "operation")?;
                let state = journal
                    .load(id)?
                    .context("invitation operation not found on this device")?;
                public(&journal.resolve(state)?, id)
            }
            "invitation cancel" => service.cancel(string(a, "operation")?),
            "invitation process" => {
                let interval = a["interval_ms"]
                    .as_str()
                    .unwrap_or("2000")
                    .parse::<u64>()
                    .ok()
                    .filter(|v| (250..=60_000).contains(v))
                    .context("worker interval must be between 250 and 60000 milliseconds")?;
                if a["watch"] == true {
                    self.watch_invitations(&journal, interval, a["exit_on_stdin_close"] == true)
                } else {
                    self.process_invitations(&journal, &|| false)
                }
            }
            _ => bail!("unknown invitation command"),
        }
    }
}

impl<'a> Service<'a> {
    fn new(node: &'a Node, journal: &'a Journal) -> Self {
        Self {
            node,
            journal,
            identity: OnceCell::new(),
            action: Cell::new("databases"),
        }
    }
    fn db(&self, action: &str, body: Value) -> Result<Value> {
        self.action.set("databases");
        self.node.db(action, body)
    }
    fn create(&self, a: &Value) -> Result<Value> {
        let id = a["request_id"]
            .as_str()
            .filter(|id| !id.is_empty())
            .map(str::to_owned)
            .unwrap_or_else(|| Uuid::new_v4().to_string());
        operation(&id)?;
        let role = a["role"].as_str().unwrap_or("submit");
        ensure!(
            matches!(role, "read" | "submit" | "write"),
            "choose read, submit, or write"
        );
        checked_app(&a["app"])?;
        let selector = string(a, "database")?;
        let rows = self.node.database_rows()?;
        let row = selected_from(&rows, selector)
            .ok()
            .filter(can_manage)
            .with_context(|| {
                format!("{selector} needs an owned database with a supported sharing format")
            })?;
        let database = checked_hex(&row, "id")?;
        let _lock = self.journal.lock(&id)?;
        let mut state = if let Some(state) = self.journal.load(&id)? {
            let prior = &state["invite"];
            ensure!(
                state["kind"] == "owner"
                    && prior["databaseId"] == database
                    && prior["role"] == role
                    && prior["appId"] == a["app"],
                "this operation ID belongs to a different invitation"
            );
            state
        } else {
            if let Some(app) = a["app"].as_str() {
                self.node.prepare_app(&row, app)?
            }
            self.db("heads", json!({"database":database}))?;
            let invite = payload(self.identity()?, database, role, &a["app"])?;
            let statement = self.sign(INVITE, &invite)?;
            let state = json!({
                "kind": "owner", "operationId": id, "invite": invite,
                "statement": statement, "invitation": link(&statement), "status": "preparing"
            });
            self.journal.save(&state)?;
            state
        };
        if retryable(&state) {
            state["status"] = json!(if expired(&state["invite"])? {
                "expired"
            } else {
                "preparing"
            });
            clear(&mut state, &["failure", "error"]);
            self.journal.save(&state)?;
        }
        if state["status"] == "preparing" {
            if let Err(e) = self.prepare(&mut state) {
                self.failure(&mut state, &e, false)?;
                return Err(e);
            }
        }
        public(&state, &id)
    }
    fn cancel(&self, id: &str) -> Result<Value> {
        let _lock = self.journal.lock(id)?;
        let mut state = self
            .journal
            .load(id)?
            .filter(|s| s["kind"] == "owner")
            .context("select an invitation created on this device")?;
        self.coordinator(&state)?;
        ensure!(
            matches!(
                string(&state, "status")?,
                "preparing" | "open" | "cancelled" | "expired"
            ) || retryable(&state),
            "this invitation is already bound; use ordinary membership removal"
        );
        state["status"] = json!("cancelled");
        self.journal.save(&state)?;
        public(&state, id)
    }
}

fn clear(s: &mut Value, keys: &[&str]) {
    if let Some(map) = s.as_object_mut() {
        for k in keys {
            map.remove(*k);
        }
    }
}
