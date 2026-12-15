use super::*;

type Roles = BTreeMap<String, String>;

fn strength(role: &str) -> Result<u8> {
    Ok(match role {
        "read" => 0,
        "submit" => 1,
        "write" => 2,
        _ => bail!("a circle gives read, submit or write on a linked database"),
    })
}

pub(super) fn normalized(circle: &Value, role: &str) -> Result<Value> {
    let name = circle["name"].as_str().unwrap_or_default().trim();
    ensure!(
        (1..=64).contains(&name.chars().count()),
        "circle names must be unique and at most 64 characters"
    );
    let keys: Keys = serde_json::from_value(circle["members"].clone())
        .context("circle members must be verified node keys")?;
    ensure!(
        keys.iter().all(|key| is_hex(key)),
        "circle members must be verified node keys"
    );
    strength(role)?;
    Ok(json!({"name":name,"members":keys,"role":role,"id":string(circle,"id")?}))
}

fn include(roles: &mut Roles, key: &str, role: &str) -> Result<()> {
    let held = roles.entry(key.to_owned()).or_insert_with(|| "read".into());
    if strength(role)? > strength(held)? {
        *held = role.to_owned()
    }
    Ok(())
}

fn resolve(circles: &[Value]) -> Result<Roles> {
    let mut roles = Roles::new();
    for circle in circles {
        for key in array(circle, "members")? {
            include(
                &mut roles,
                key.as_str().context("invalid member")?,
                string(circle, "role")?,
            )?;
        }
    }
    Ok(roles)
}

fn outside(members: &[&Value], before: &Roles, policy: &Value, ends: &Value) -> Result<Vec<Value>> {
    let mut changes = vec![];
    for row in members {
        let key = string(row, "nodeKey")?;
        let Some(role) = before.get(key) else {
            continue;
        };
        let saved = &policy["confirmed"][key];
        let previous = if saved.is_null() {
            json!({"state":"active","role":role})
        } else {
            let fading = &saved["fading"];
            if row["role"] == fading["role"]
                && ends[key]
                    .as_i64()
                    .is_some_and(|end| end <= fading["untilMs"].as_i64().unwrap_or(0))
            {
                continue;
            }
            json!({"state":saved["state"],"role":saved["role"]})
        };
        let current = json!({"state":row["state"],"role":row["role"]});
        if previous != current {
            changes.push(json!({"nodeKey":key,"confirmed":previous,"current":current}));
        }
    }
    Ok(changes)
}

fn projected(
    members: &[&Value],
    desired: &Roles,
    current: &Value,
    policy: &Value,
    circles: &[Value],
    direct: &Roles,
) -> Result<Value> {
    let now = now_ms();
    let renewing = |key: &str| current["renewUntil"][key].as_i64().unwrap_or_default() > now;
    let mut roster = Roles::new();
    for row in members {
        roster.insert(
            string(row, "nodeKey")?.to_owned(),
            string(row, "role")?.to_owned(),
        );
    }
    let mut confirmed = json!({});
    let mut ops = vec![];
    for (key, role) in desired {
        let held = roster.get(key);
        // A weaker role already granted takes effect when the stronger grant expires.
        if !renewing(key)
            || (held != Some(role) && policy["confirmed"][key]["role"] != role.as_str())
        {
            ops.push(json!({"op":"grant","nodeKey":key,"role":role}));
        }
        let mut entry = json!({"state":"active","role":role});
        if let (Some(stronger), Some(end)) = (held, current["grantEnds"][key].as_i64()) {
            if strength(stronger)? > strength(role)? {
                entry["fading"] = json!({"role":stronger,"untilMs":end})
            }
        }
        confirmed[key] = entry;
        include(&mut roster, key, role)?;
    }
    ensure!(
        roster.len() <= 98,
        "This database allows 98 roster entries."
    );
    let mut rows = vec![];
    for (key, role) in roster {
        if !desired.contains_key(&key) && renewing(&key) {
            ops.push(json!({"op":"remove","nodeKey":key}));
        }
        rows.push(json!({"nodeKey":key,"role":role,"state":"active"}));
    }
    Ok(json!({
        "previous":members, "members":rows, "ops":ops,
        "policy":{"circles":circles,"direct":direct,"confirmed":confirmed},
        "entryHash":current["entryHash"], "writerSeq":current["writerSeq"]
    }))
}

impl Node {
    pub(super) fn plan_circle(
        &self,
        id: &str,
        circles: &[Value],
        choices: &Value,
        change: &Value,
    ) -> Result<Value> {
        if !self.pending_edit(id)?.is_null() {
            return Ok(
                json!({"error":"A sharing request is waiting for confirmation.","savedRequest":true}),
            );
        }
        let policy = self.circle_policy(id)?;
        let current = self.configuration(id)?;
        let mut before = resolve(array(&policy, "circles")?)?;
        let mut desired = resolve(circles)?;
        let mut direct: Roles = serde_json::from_value(policy["direct"].clone())?;
        for (key, role) in &direct {
            include(&mut before, key, role)?;
        }
        let mut keys: Keys = desired.keys().cloned().collect();
        if !change.is_null() {
            keys.insert(string(change, "nodeKey")?.to_owned());
        }
        let people = self.contacts(&keys.into_iter().collect::<Vec<_>>())?;
        ensure!(
            desired.keys().all(|key| people.get(key).is_some()),
            "save verified contacts before sharing with them"
        );
        let members: Vec<_> = array(&current, "members")?
            .iter()
            .filter(|m| m["nodeKey"] != "any")
            .collect();
        if !change.is_null() {
            let key = string(change, "nodeKey")?;
            ensure!(
                people.get(key).is_some(),
                "save this person's verified contact before sharing"
            );
            if change["operation"] == "removePersonGrant" {
                direct.remove(key);
            } else {
                direct.insert(key.to_owned(), role_named(string(change, "role")?)?);
            }
        }
        let conflicts = outside(&members, &before, &policy, &current["grantEnds"])?;
        if !conflicts.is_empty() {
            if choices.as_object().map(|c| c.len()) != Some(conflicts.len())
                || conflicts
                    .iter()
                    .any(|row| choices.get(row["nodeKey"].as_str().unwrap()).is_none())
            {
                return Ok(
                    json!({"error":"Review grants changed outside People before updating this database.","conflicts":conflicts}),
                );
            }
            for row in conflicts {
                let key = string(&row, "nodeKey")?;
                match choices[key].as_str() {
                    Some("keepDirect") => {
                        direct.insert(key.to_owned(), string(&row["current"], "role")?.to_owned());
                    }
                    Some("usePeople") => {}
                    _ => bail!("Choose how to resolve each outside grant."),
                }
            }
        }
        for member in &members {
            let key = string(member, "nodeKey")?;
            if desired.contains_key(key) && !before.contains_key(key) && member["state"] == "active"
            {
                direct.insert(key.to_owned(), string(member, "role")?.to_owned());
            }
        }
        if change["operation"] == "removePersonGrant" {
            ensure!(
                !desired.contains_key(string(change, "nodeKey")?),
                "this person has access through a circle; remove them from it first"
            );
        }
        for (key, role) in &direct {
            include(&mut desired, key, role)?;
        }
        projected(&members, &desired, &current, &policy, circles, &direct)
    }
}
