use crate::{contacts::dated, *};
pub fn can_manage(r: &Value) -> bool {
    r["default"] != true && r["may"]["grant"] == true
}
pub fn database_row(mut r: Value) -> Value {
    if let Some(owner) = r.as_object_mut().and_then(|row| row.remove("owner")) {
        r["publisher"] = owner;
    }
    if let Some(p) = r.get_mut("publish").and_then(Value::as_object_mut) {
        if let Some(t) = p.remove("last_attempt") {
            p.insert("lastAttempt".into(), t);
        }
    }
    r
}
pub fn selected_from(rows: &[Value], s: &str) -> Result<Value> {
    let mut found = rows.iter().filter(|r| r["id"] == s || r["name"] == s);
    let row = found.next();
    ensure!(
        row.is_some() && found.next().is_none(),
        "{s} is not one database registered on this device"
    );
    Ok(row.unwrap().clone())
}
fn members(config: &Value) -> impl Iterator<Item = &Value> {
    config["members"].as_array().into_iter().flatten()
}
fn keys(config: &Value) -> impl Iterator<Item = String> + '_ {
    members(config).filter_map(|m| m["nodeKey"].as_str().map(str::to_owned))
}
impl Node {
    pub fn database_rows(&self) -> Result<Vec<Value>> {
        Ok(array(&self.db("list", json!({}))?, "databases")?
            .iter()
            .cloned()
            .map(database_row)
            .collect())
    }
    pub fn selected(&self, s: &str) -> Result<Value> {
        selected_from(&self.database_rows()?, s)
    }
    fn database_list(&self) -> Result<Value> {
        let mut rows = self.database_rows()?;
        rows.retain(|r| r["default"] != true);
        rows.sort_by_cached_key(|r| {
            fold(
                r["name"]
                    .as_str()
                    .filter(|s| !s.is_empty())
                    .or(r["id"].as_str())
                    .unwrap_or_default(),
            )
        });
        Ok(json!(rows))
    }
    fn picker(&self, a: &Value) -> Result<Value> {
        let mut choices = vec![];
        for r in self.database_rows()? {
            if r["default"] == true {
                continue;
            }
            if r["may"]["write"] == true
                || (r["state"] == "ready" && (a["intent"] == "read" || r["may"]["propose"] == true))
            {
                let mut choice = json!({"databaseId":r["id"],"name":r["name"]});
                if a["database"] == r["id"] {
                    return Ok(choice);
                }
                for k in ["state", "may", "role"] {
                    choice[k] = r[k].clone()
                }
                choices.push(choice)
            }
        }
        ensure!(
            a["database"].as_str().unwrap_or_default().is_empty(),
            "this database cannot be selected for the requested use"
        );
        Ok(json!(choices))
    }
    fn database_view(&self, s: &str) -> Result<Value> {
        let row = self.selected(s)?;
        let mut view = json!({"database":row});
        if !can_manage(&row) {
            if row["default"] != true {
                if row["may"]["write"] == true {
                    view["writeAccess"]=json!("You can publish changes directly. Organization members can read the published records.")
                } else if row["may"]["propose"] == true {
                    view["writeAccess"]=json!("Your changes are proposals. The publisher's node accepts new records and changes to records you created.")
                }
            }
            return Ok(view);
        }
        let id = string(&row, "id")?;
        let mut config = self.configuration_row(&row)?;
        let contacts = self.contacts(&keys(&config).collect::<Vec<_>>())?;
        let circles = self.describe(id)?;
        for m in config
            .get_mut("members")
            .and_then(Value::as_array_mut)
            .into_iter()
            .flatten()
        {
            let key = string(m, "nodeKey")?.to_owned();
            m["name"] = contacts[&key]["display_name"].clone();
            m["circles"] = Value::Array(
                circles
                    .as_array()
                    .context("invalid circles")?
                    .iter()
                    .filter(|c| {
                        c["members"]
                            .as_array()
                            .is_some_and(|ms| ms.contains(&json!(key)))
                    })
                    .map(|c| c["name"].clone())
                    .collect(),
            );
        }
        view["sharing"] = config;
        view["pendingEdit"] = self.pending_edit(id)?;
        view["circles"] = circles;
        view["schemas"] = self.schemas(id)?;
        Ok(view)
    }
    fn grants(&self, selector: Option<&str>) -> Result<Value> {
        let configs = self.configurations(selector)?;
        let contacts = self.contacts(&configs.iter().flat_map(keys).collect::<Vec<_>>())?;
        let mut rows = vec![];
        for c in &configs {
            let mut db = json!({"database":c["name"],"databaseId":c["databaseId"]});
            if let Some(status) = c.get("status") {
                db["status"] = status.clone();
                rows.push(db);
                continue;
            }
            for m in members(c).filter(|m| m["state"] == "active") {
                let mut r = db.clone();
                r.as_object_mut()
                    .unwrap()
                    .extend(m.as_object().unwrap().clone());
                let key = string(m, "nodeKey")?;
                r["user"] = json!(contacts[key]["display_name"].as_str().unwrap_or(key));
                rows.push(r);
            }
        }
        Ok(json!(rows))
    }
    fn person_view(&self, key: &str) -> Result<Value> {
        let contacts = self.contacts(&[key.into()])?;
        let p = contacts
            .get(key)
            .context("this person is not in the address book")?;
        let mut outgoing = vec![];
        for c in self.configurations(None)? {
            let mut db = json!({"databaseId":c["databaseId"],"name":c["name"]});
            if let Some(status) = c.get("status") {
                db["status"] = status.clone()
            } else if let Some(m) = members(&c).find(|m| m["nodeKey"] == key) {
                db.as_object_mut()
                    .unwrap()
                    .extend(m.as_object().unwrap().clone())
            } else {
                continue;
            }
            outgoing.push(db)
        }
        let incoming: Vec<_> = self
            .database_rows()?
            .into_iter()
            .filter(|r| r["publisher"] == key)
            .collect();
        let person = dated(json!({"nodeKey":key,"name":p["display_name"]}), p);
        Ok(json!({"person":person,"outgoing":outgoing,"incoming":incoming}))
    }
    fn circle_view(&self, s: &str) -> Result<Value> {
        let dir = self.directory()?;
        let matches: Vec<_> = array(&dir, "circles")?
            .iter()
            .filter(|c| c["id"] == s || fold(s) == fold(c["name"].as_str().unwrap_or_default()))
            .collect();
        ensure!(matches.len() == 1, "there is no circle named {s}");
        let c = matches[0];
        let keys: Vec<String> = serde_json::from_value(c["members"].clone())?;
        let contacts = self.contacts(&keys)?;
        let dbs = self.database_rows()?;
        let members: Vec<_> = keys
            .iter()
            .map(|k| json!({"nodeKey":k,"name":contacts[k]["display_name"]}))
            .collect();
        let mut links = vec![];
        let mut ids: Vec<_> = c["links"]
            .as_object()
            .context("invalid links")?
            .keys()
            .collect();
        ids.sort();
        for id in ids {
            let db = dbs.iter().find(|d| can_manage(d) && d["id"] == id.as_str());
            links.push(json!({"databaseId":id,"name":db.map(|d|&d["name"]),"role":c["links"][id]}))
        }
        let pending: Vec<_> = array(&dir, "pending")?
            .iter()
            .filter(|d| d.as_str().is_some_and(|id| c["links"].get(id).is_some()))
            .collect();
        Ok(json!({"id":c["id"],"name":c["name"],"members":members,"links":links,"pending":pending}))
    }
    pub fn execute(&self, cmd: &str, a: &Value) -> Result<Value> {
        match cmd {
            "check" => self.check(),
            "contact" => self.own_contact(a["out"].as_str()),
            "person add" => {
                let (key, name) = (string(a, "node_key")?, string(a, "name")?);
                self.free_name(key, name)?;
                self.remember_file(key, name, string(a, "contact")?)
            }
            "person list" => {
                let prefix = fold(a["prefix"].as_str().unwrap_or_default());
                let mut people = self.people_list()?;
                people
                    .retain(|p| fold(p["name"].as_str().unwrap_or_default()).starts_with(&prefix));
                Ok(json!(people))
            }
            "person rename" | "person remove" | "person show" => {
                let key = self
                    .resolve_people(&[string(a, "person")?.into()], true)?
                    .remove(0);
                match cmd {
                    "person rename" => {
                        let name = string(a, "name")?;
                        self.free_name(&key, name)?;
                        self.save_contact(&key, name, None)
                    }
                    "person remove" => self.remove_person(&key),
                    _ => self.person_view(&key),
                }
            }
            "db list" => self.database_list(),
            "db show" => self.database_view(string(a, "database")?),
            "pick-database" => self.picker(a),
            "grant list" => self.grants(a["database"].as_str()),
            "circle list" => Ok(self.directory()?["circles"].take()),
            "circle show" => self.circle_view(string(a, "circle")?),
            "circle set" | "circle remove" | "db retry" => self.circle_command(cmd, a),
            "db create" | "db verify" | "db attach-app" | "db app-binding" => {
                self.setup_command(cmd, a)
            }
            "db accept" | "invite" => self.consent_command(cmd, a),
            _ if cmd.starts_with("invitation ") => self.invitations(cmd, a),
            _ if cmd.starts_with("request ") || matches!(cmd, "grant set" | "grant remove") => {
                self.request_command(cmd, a)
            }
            _ => bail!("unknown People command"),
        }
    }
}
