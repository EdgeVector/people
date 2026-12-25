use crate::*;
use std::{collections::BTreeSet, fs::File, io::Read};
pub(crate) const PREFIX: &str = "people-contact-v1.";
pub(crate) const PURPOSE: &str = "people.contact.v1";
const BAD:&str="this is not a People contact; ask the person for a new contact made with `people contact --out PATH`";
fn key(v: &Value, k: &str) -> Result<()> {
    let s = string(v, k)?;
    ensure!(is_hex(s) && s.bytes().any(|b| b != b'0'), "invalid {k}");
    Ok(())
}
pub(crate) fn public(p: &Value) -> Value {
    json!({"nodeKey":p["node_key"],"name":p["display_name"]})
}
impl Node {
    pub fn own_contact(&self, out: Option<&str>) -> Result<Value> {
        let id = self.mailbox("identity", json!({}))?;
        for k in ["signer", "encryption_key", "stream"] {
            key(&id, k)?
        }
        ensure!(
            matches!(id["environment"].as_str(), Some("dev" | "prod")),
            "mailbox returned an invalid environment"
        );
        let reply=self.mailbox("sign",json!({"purpose":PURPOSE,"payload":{"v":1,"node_key":id["signer"],"encryption_key":id["encryption_key"]}}))?;
        let statement = string(&reply, "statement")?;
        ensure!(
            !statement.is_empty(),
            "mailbox returned an invalid signed statement"
        );
        let text = format!("{PREFIX}{statement}");
        if let Some(path) = out {
            std::fs::write(path, format!("{text}\n"))?;
            Ok(json!({"nodeKey":id["signer"],"out":path}))
        } else {
            Ok(json!({"nodeKey":id["signer"],"contact":text}))
        }
    }
    pub fn remember_file(&self, k: &str, name: &str, path: &str) -> Result<Value> {
        ensure!(is_hex(k), "enter the verified LastDB node key");
        let name = checked_name(name)?;
        self.free_name(k, name)?;
        let mut data = vec![];
        File::open(path)?.take(4097).read_to_end(&mut data)?;
        ensure!(data.len() <= 4096 && data.is_ascii(), BAD);
        let text = std::str::from_utf8(&data)?.trim();
        let statement = text
            .strip_prefix(PREFIX)
            .filter(|s| !s.is_empty())
            .context(BAD)?;
        let v=self.mailbox("verify",json!({"statement":statement,"purpose":PURPOSE})).map_err(|err|match status(&err){
 Some(400|403)=>anyhow!("the contact's signature did not verify ({}); ask the person for a new contact made with `people contact --out PATH`",api_error(&err).unwrap().error.message),_=>err})?;
        validate_contact(&v, k)?;
        self.save_contact(k, name, Some(text))
    }
    fn contact_pair(&self, id: &str, entry: &Value) -> Result<(Option<Value>, Option<Value>)> {
        let pages = self.read(vec![
            json!({"schema":PERSON_SCHEMA,"key":{"hash":id}}),
            json!({"schema":ADDRESS_BOOK_SCHEMA,"key":entry}),
        ])?;
        Ok((
            array(&pages[0], "records")?.first().cloned(),
            array(&pages[1], "records")?.first().cloned(),
        ))
    }
    pub fn save_contact(&self, k: &str, name: &str, code: Option<&str>) -> Result<Value> {
        let id = sha(k);
        let entry = json!({"hash":"contacts","range":id});
        for _ in 0..3 {
            let (person, index) = self.contact_pair(&id, &entry)?;
            ensure!(
                person.is_some() || code.is_some(),
                "this person is not in the address book"
            );
            let p = person_fields(person.as_ref().map(|r| &r["fields"]), k, name, code)?;
            let mut ops = vec![];
            if person.as_ref().map(|r| &r["fields"]) != Some(&p) {
                ops.push(mutation(
                    PERSON_SCHEMA,
                    json!(id),
                    p.clone(),
                    person.as_ref(),
                )?)
            }
            if index.is_none() {
                ops.push(mutation(
                    ADDRESS_BOOK_SCHEMA,
                    entry.clone(),
                    json!({"person_id":id}),
                    None,
                )?)
            }
            if !ops.is_empty() {
                if let Err(e) = self.write(ops) {
                    if status(&e) == Some(409) {
                        continue;
                    }
                    return Err(e);
                }
            }
            return Ok(public(&p));
        }
        bail!("contact changed concurrently; retry the operation")
    }
    pub fn contacts(&self, keys: &[String]) -> Result<Value> {
        let mut result = json!({});
        let ids: Vec<_> = keys
            .iter()
            .collect::<BTreeSet<_>>()
            .into_iter()
            .map(|s| json!(sha(s)))
            .collect();
        for batch in ids.chunks(64) {
            for row in self
                .get_many(PERSON_SCHEMA, batch.to_vec())?
                .into_iter()
                .flatten()
            {
                let p = &row["fields"];
                result[string(p, "node_key")?] = p.clone();
            }
        }
        Ok(result)
    }
    pub fn people_list(&self) -> Result<Vec<Value>> {
        let mut people = vec![];
        let mut cursor = None;
        loop {
            let page = self.range(ADDRESS_BOOK_SCHEMA, "contacts", 64, cursor.as_deref(), true)?;
            let ids = array(&page, "keys")?
                .iter()
                .map(|k| Ok(json!(string(k, "range")?)))
                .collect::<Result<Vec<_>>>()?;
            people.extend(
                self.get_many(PERSON_SCHEMA, ids)?
                    .into_iter()
                    .flatten()
                    .map(|r| dated(public(&r["fields"]), &r["fields"])),
            );
            cursor = page["next_cursor"]
                .as_str()
                .filter(|s| !s.is_empty())
                .map(str::to_owned);
            if cursor.is_none() {
                break;
            }
        }
        people.sort_by_cached_key(|r| fold(r["name"].as_str().unwrap_or_default()));
        Ok(people)
    }
    /// Refuse a name that another saved contact has, ignoring case. A contact
    /// keeps its own name, so names stored twice before this rule stay usable.
    pub fn free_name(&self, k: &str, name: &str) -> Result<()> {
        let name = checked_name(name)?;
        let wanted = fold(name);
        let people = self.people_list()?;
        let held = |own: bool| {
            named(&people, &wanted)
                .iter()
                .any(|p| (p["nodeKey"] == k) == own)
        };
        ensure!(
            held(true) || !held(false),
            "another saved contact is already named {name}; choose a different name"
        );
        Ok(())
    }
    pub fn resolve_people(&self, selectors: &[String], known: bool) -> Result<Vec<String>> {
        let people = if selectors.iter().any(|s| !is_hex(s)) {
            self.people_list()?
        } else {
            vec![]
        };
        let mut direct = vec![];
        let mut result = vec![];
        for s in selectors {
            if is_hex(s) {
                direct.push(s.clone());
                result.push(s.clone());
                continue;
            }
            let mut matches = named(&people, &fold(s));
            if matches.len() > 1 {
                // Stored names that differ only by case: the exact spelling selects.
                matches.retain(|p| p["name"] == s.as_str());
            }
            ensure!(
                matches.len() == 1,
                "expected one saved contact named {s}; use the node key"
            );
            result.push(string(matches[0], "nodeKey")?.into());
        }
        if known {
            let saved = self.contacts(&direct)?;
            ensure!(
                direct.iter().all(|k| saved.get(k).is_some()),
                "save this person's verified contact first"
            )
        }
        Ok(result)
    }
    pub fn remove_person(&self, k: &str) -> Result<Value> {
        let _lock = self.circle_lock()?;
        let dir = self.directory()?;
        let mut names = vec![];
        for c in array(&dir, "circles")? {
            if array(c, "members")?.contains(&json!(k)) {
                names.push(string(c, "name")?)
            }
        }
        ensure!(
            names.is_empty(),
            "remove this person from these circles first: {}",
            names.join(", ")
        );
        let configs = self.configurations(None)?;
        let mut active = vec![];
        for c in &configs {
            if c.get("status").is_some() {
                names.push(string(c, "name")?)
            } else if array(c, "members")?
                .iter()
                .any(|m| m["nodeKey"] == k && m["state"] == "active")
            {
                active.push(string(c, "name")?)
            }
        }
        ensure!(
            names.is_empty(),
            "could not confirm the roster of: {}",
            names.join(", ")
        );
        ensure!(
            active.is_empty(),
            "this person has access until their grant ends on: {}",
            active.join(", ")
        );
        let id = sha(k);
        let entry = json!({"hash":"contacts","range":id});
        let (p, index) = self.contact_pair(&id, &entry)?;
        let p = p.context("this person is not in the address book")?;
        ensure!(
            p["fields"]["node_key"] == k,
            "stored contact has a different node key"
        );
        let mut ops = vec![mutation(PERSON_SCHEMA, json!(id), Value::Null, Some(&p))?];
        if index.is_some() {
            ops.push(mutation(
                ADDRESS_BOOK_SCHEMA,
                entry,
                Value::Null,
                index.as_ref(),
            )?)
        }
        self.write(ops)?;
        let mut result = public(&p["fields"]);
        result["removed"] = json!(true);
        Ok(result)
    }
}
pub fn fold(s: &str) -> String {
    use unicode_casefold::UnicodeCaseFold;
    s.case_fold().collect()
}
/// `person list` and `person show` also report when the contact was saved.
pub(crate) fn dated(mut row: Value, person: &Value) -> Value {
    if person["added_at"].is_string() {
        row["addedAt"] = person["added_at"].clone();
    }
    row
}
fn named<'a>(people: &'a [Value], folded: &str) -> Vec<&'a Value> {
    people
        .iter()
        .filter(|p| fold(p["name"].as_str().unwrap_or_default()) == folded)
        .collect()
}
pub(crate) fn validate_contact(v: &Value, k: &str) -> Result<()> {
    let p = &v["payload"];
    ensure!(
        p.as_object().is_some_and(|m| m.len() == 3) && p["v"].as_u64() == Some(1),
        "the contact is not version 1 of the People contact"
    );
    key(p, "node_key")?;
    key(p, "encryption_key")?;
    ensure!(
        p["node_key"] == v["signer"],
        "the contact names a different node key than its signature"
    );
    ensure!(
        v["signer"] == k,
        "the contact does not match the trusted node key"
    );
    Ok(())
}
pub(crate) fn person_fields(
    previous: Option<&Value>,
    k: &str,
    name: &str,
    code: Option<&str>,
) -> Result<Value> {
    let id = sha(k);
    let mut p = previous.cloned().unwrap_or_else(|| {
        json!({
            "person_id":id, "node_key":k, "avatar":"none",
            "added_at":chrono::Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs,false)
        })
    });
    ensure!(
        p["node_key"] == k,
        "stored contact has a different node key"
    );
    p["display_name"] = json!(checked_name(name)?);
    if let Some(c) = code {
        p["contact_code"] = json!(c)
    }

    Ok(p)
}
