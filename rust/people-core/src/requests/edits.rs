use super::{active_operation, declaration, outcome, MISSING};
use crate::*;

struct RequestEdit {
    args: Value,
    operation: Value,
    label: Value,
}

const RESOLVE: &str = "write --resolve as DATABASE:PERSON=keep or DATABASE:PERSON=people";

impl Node {
    pub fn review(&self, a: &Value) -> Result<Value> {
        let mut review = json!({});
        if a["resolve"].is_null() {
            return Ok(review);
        }
        let mut parsed = Vec::new();
        let mut people = Vec::new();
        for entry in array(a, "resolve")? {
            let (target, choice) = entry
                .as_str()
                .and_then(|s| s.rsplit_once('='))
                .context(RESOLVE)?;
            let (database, person) = target.split_once(':').context(RESOLVE)?;
            ensure!(!database.is_empty() && !person.is_empty(), "{RESOLVE}");
            let resolution = match choice {
                "keep" => "keepDirect",
                "people" => "usePeople",
                _ => bail!("{RESOLVE}"),
            };
            parsed.push((database, resolution));
            people.push(person.to_owned());
        }
        if !parsed.is_empty() {
            let rows = self.database_rows()?;
            let keys = self.resolve_people(&people, false)?;
            ensure!(keys.len() == parsed.len(), "incomplete person selection");
            for ((database, choice), key) in parsed.into_iter().zip(keys) {
                let row = selected_from(&rows, database)?;
                review[string(&row, "id")?][key] = json!(choice);
            }
        }
        Ok(review)
    }

    fn request_edit(
        &self,
        request: &Value,
        directory: &Value,
        review: &Value,
    ) -> Result<RequestEdit> {
        let change = &request["change"];
        let database = string(change, "databaseId")?;
        let mut args = json!({"review":review});
        let mut operation = json!({"requestId":request["requestId"],"databaseId":database});
        let label = if let Some(node) = change["nodeKey"].as_str() {
            let people = self.contacts(&[node.to_owned()])?;
            ensure!(
                !people[node].is_null(),
                "save this person's verified contact before sharing"
            );
            operation["direct"] = change.clone();
            json!(string(&people[node], "display_name")?)
        } else {
            let mut circle = array(directory, "circles")?
                .iter()
                .find(|row| row["id"] == change["circleId"])
                .context("the circle no longer exists")?
                .clone();
            let links = circle["links"]
                .as_object_mut()
                .context("invalid circle links")?;
            if change["operation"] == "setCircleBinding" {
                links.insert(database.to_owned(), change["role"].clone());
            } else {
                links.shift_remove(database);
            }
            let label = circle["name"].clone();
            args["circle"] = circle;
            label
        };
        Ok(RequestEdit {
            args,
            operation,
            label,
        })
    }

    pub(super) fn review_request(
        &self,
        id: &str,
        review: &Value,
        token: Option<&Value>,
    ) -> Result<Value> {
        let (_, data) = self.load_request(id)?.context(MISSING)?;
        let request = &data["declaration"];
        let directory = self.directory()?;
        let active = active_operation(&directory, request)?;
        if data.get("receipt").is_some() || active["requestId"] == id {
            return self.request_status(id);
        }
        let RequestEdit {
            mut args,
            operation,
            label,
        } = self.request_edit(request, &directory, review)?;
        if let Some(token) = token {
            self.archive_request(active)?;
            args["token"] = token.clone();
            self.edit_locked(
                &args,
                true,
                Some(&operation),
                self.remove_pending_request(id)?,
            )?;
            return self.request_status(id);
        }
        let preview = self.edit_locked(&args, false, Some(&operation), None)?;
        let mut result = outcome(request, &Value::Null);
        result.as_object_mut().unwrap().extend(
            preview
                .as_object()
                .context("invalid sharing preview")?
                .clone(),
        );
        result["subjectName"] = label;
        Ok(result)
    }

    pub(super) fn owner_grant(&self, cmd: &str, a: &Value) -> Result<Value> {
        let review = self.review(a)?;
        let selector = string(a, "database")?;
        let database = self.selected(selector)?;
        ensure!(
            can_manage(&database),
            "{selector} needs an owned whole-database share"
        );
        let people = self.resolve_people(&[string(a, "person")?.to_owned()], true)?;
        let key = people.first().context("choose a verified person")?;
        let mut change =
            json!({"operation":"removePersonGrant","databaseId":database["id"],"nodeKey":key});
        if cmd == "grant set" {
            change["operation"] = json!("setPersonGrant");
            change["role"] = json!(circles::role_named(string(a, "role")?)?);
        }
        let request = declaration::owner(change)?;
        let _lock = self.circle_lock()?;
        let directory = self.directory()?;
        let RequestEdit {
            mut args,
            operation,
            label,
        } = self.request_edit(&request, &directory, &review)?;
        let mut result = self.edit_locked(&args, false, Some(&operation), None)?;
        let apply = a["apply"] == true;
        if apply {
            circles::confirm(&result, &a["token"], false)?;
            self.archive_request(active_operation(&directory, &request)?)?;
            args["token"] = result["token"].clone();
            result = self.edit_locked(&args, true, Some(&operation), None)?;
        }
        result["subjectName"] = label;
        result["change"] = request["change"].clone();
        result["applied"] = json!(apply);
        Ok(result)
    }
}
