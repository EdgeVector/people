//! Private circle edits and owner previews. Only the signed roster grants access.
use crate::*;
use std::collections::{BTreeMap, BTreeSet};
use std::fs::{File, OpenOptions};
use unicode_casefold::UnicodeCaseFold;
use uuid::Uuid;

mod delivery;
mod edit;
mod policy;
mod store;

type Keys = BTreeSet<String>;
const STALE: &str = "sharing changed since the preview; review the changes again";

pub fn role_named(role: &str) -> Result<String> {
    Ok(match role {
        "viewer" => "read",
        "commenter" | "album-organizer" => "submit",
        "read" | "submit" | "write" => role,
        _ => bail!("choose read, submit or write, or one of viewer, commenter and album-organizer"),
    }
    .to_owned())
}

// Match Python's compact, sorted JSON including ensure_ascii for preview tokens.
pub fn encoded(v: &Value) -> String {
    ascii_json(&canonical(v))
}

fn ascii_json(text: &str) -> String {
    use std::fmt::Write;
    let mut out = String::with_capacity(text.len());
    for unit in text.encode_utf16() {
        if unit < 127 {
            out.push(unit as u8 as char)
        } else {
            write!(out, "\\u{unit:04x}").unwrap()
        }
    }
    out
}

fn fold(s: &str) -> String {
    s.case_fold().collect()
}

fn new_id(name: &str, circles: &[Value]) -> String {
    let namespace = Uuid::new_v5(&Uuid::NAMESPACE_URL, b"people/circle");
    let name = fold(name);
    for attempt in 0u64.. {
        let id = Uuid::new_v5(&namespace, format!("{name}#{attempt}").as_bytes()).to_string();
        if !circles.iter().any(|c| c["id"] == id) {
            return id;
        }
    }
    unreachable!()
}

pub fn confirm(preview: &Value, token: &Value, defer: bool) -> Result<()> {
    ensure!(token.is_null() || token == &preview["token"], STALE);
    let mut unresolved = vec![];
    let mut blocked = vec![];
    for row in array(preview, "databases")? {
        let name = string(row, "name")?;
        let conflicts = row["conflicts"]
            .as_array()
            .map(Vec::as_slice)
            .unwrap_or_default();
        for item in conflicts {
            let key = string(item, "nodeKey")?;
            let person = preview["contactNames"][key].as_str().unwrap_or(key);
            unresolved.push(format!("--resolve {name}:{person}=keep|people"));
        }
        if let Some(error) = row["error"].as_str().filter(|_| conflicts.is_empty()) {
            blocked.push(format!("{name}: {error}"));
        }
    }
    ensure!(
        defer || unresolved.is_empty(),
        "grants changed outside People; rerun with {}",
        unresolved.join(" ")
    );
    ensure!(blocked.is_empty(), "{}", blocked.join("; "));
    Ok(())
}

impl Node {
    pub fn circle_lock(&self) -> Result<File> {
        let dir = self.state_dir();
        std::fs::create_dir_all(&dir)?;
        let file = OpenOptions::new()
            .create(true)
            .append(true)
            .open(dir.join("people-circle-edit.lock"))?;
        if let Err(err) = fs2::FileExt::try_lock_exclusive(&file) {
            if err.kind() == std::io::ErrorKind::WouldBlock {
                bail!("another circle edit is in progress; retry when it finishes")
            }
            return Err(err.into());
        }
        Ok(file)
    }

    pub fn circle_command(&self, cmd: &str, a: &Value) -> Result<Value> {
        let review = self.review(a)?;
        let _lock = self.circle_lock()?;
        if cmd == "db retry" {
            return self.retry_circles(a, review);
        }
        ensure!(
            matches!(cmd, "circle set" | "circle remove"),
            "unknown circle command"
        );
        let selector = string(a, "circle")?;
        let dir = self.directory()?;
        let circles = array(&dir, "circles")?;
        let mut matches = circles.iter().filter(|c| {
            c["id"] == selector
                || c["name"]
                    .as_str()
                    .is_some_and(|name| fold(name) == fold(selector))
        });
        let current = matches.next();
        let remove = cmd == "circle remove";
        let circle = if remove {
            ensure!(
                current.is_some() && matches.next().is_none(),
                "there is no circle named {selector}"
            );
            current.unwrap().clone()
        } else {
            self.circle_set_args(a, selector, circles, current)?
        };
        let mut args = json!({"circle":circle,"review":review,"remove":remove});
        let mut result = self.edit_locked(&args, false, None, None)?;
        let apply = a["apply"] == true;
        if apply {
            confirm(&result, &a["token"], a["defer_conflicts"] == true)?;
            args["token"] = result["token"].take();
            result = self.edit_locked(&args, true, None, None)?;
        }
        result["applied"] = json!(apply);
        result["circle"] = circle;
        Ok(result)
    }

    fn circle_set_args(
        &self,
        a: &Value,
        name: &str,
        circles: &[Value],
        current: Option<&Value>,
    ) -> Result<Value> {
        let rows = self.database_rows()?;
        let mut circle = current.cloned().unwrap_or_else(
            || json!({"id":new_id(name,circles),"name":name,"members":[],"links":{}}),
        );
        let links = circle["links"]
            .as_object_mut()
            .context("invalid circle links")?;
        for link in a["link"].as_array().into_iter().flatten() {
            let (db, role) = link
                .as_str()
                .and_then(|s| s.split_once('='))
                .context("write --link as DATABASE=read, DATABASE=submit or DATABASE=write")?;
            let row = selected_from(&rows, db)?;
            ensure!(can_manage(&row), "{db} needs an owned whole-database share");
            links.insert(string(&row, "id")?.to_owned(), json!(role_named(role)?));
        }
        for entry in a["unlink"].as_array().into_iter().flatten() {
            let db = entry.as_str().context("select a database")?;
            if links.shift_remove(db).is_none() {
                links.shift_remove(string(&selected_from(&rows, db)?, "id")?);
            }
        }
        if let Some(rename) = a["rename"].as_str().filter(|s| !s.is_empty()) {
            circle["name"] = json!(rename)
        }
        if let Some(members) = a["members"].as_str() {
            let selectors: Vec<_> = members
                .split(',')
                .filter(|s| !s.is_empty())
                .map(str::to_owned)
                .collect();
            circle["members"] = json!(self.resolve_people(&selectors, true)?);
        }
        Ok(circle)
    }

    fn retry_circles(&self, a: &Value, review: Value) -> Result<Value> {
        let mut args = json!({"review":review});
        if let Some(db) = a["database"].as_str().filter(|s| !s.is_empty()) {
            let rows = self.database_rows()?;
            let matches: Vec<_> = rows
                .iter()
                .filter(|row| row["id"] == db || row["name"] == db)
                .collect();
            ensure!(
                matches.len() == 1 && can_manage(matches[0]),
                "{db} needs an owned database with a supported sharing format"
            );
            args["databaseId"] = matches[0]["id"].clone();
            self.resume_pending(string(&args, "databaseId")?)?;
        }
        let directory = self.directory()?;
        let pending = array(&directory, "pending")?;
        if !pending
            .iter()
            .any(|id| args["databaseId"].is_null() || id == &args["databaseId"])
        {
            return Ok(json!({"applied":true,"databases":[],"pending":pending}));
        }
        let preview = self.edit_locked(&args, false, None, None)?;
        args["token"] = preview["token"].clone();
        let mut result = self.edit_locked(&args, true, None, None)?;
        result["applied"] = json!(true);
        Ok(result)
    }
}
