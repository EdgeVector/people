use crate::*;
use std::collections::HashMap;

// Setup identifiers belong to People's CLI. Schema names and owners come from the files.
pub(super) fn definitions(setup: &str, version: i64) -> Result<Vec<Value>> {
    ensure!(
        version == 1 && matches!(setup, "shared-albums" | "last-social-v1"),
        "choose a supported People database setup and version"
    );
    let mut files = vec![
        include_str!("../../../../setups/shared-albums-v1/Album.json"),
        include_str!("../../../../setups/shared-albums-v1/AlbumItem.json"),
        include_str!("../../../../setups/shared-albums-v1/Photo.json"),
        include_str!("../../../../setups/shared-albums-v1/Comment.json"),
    ];
    if setup == "last-social-v1" {
        files.extend([
            include_str!("../../../../setups/last-social-v1/Post.json"),
            include_str!("../../../../setups/last-social-v1/Reaction.json"),
            include_str!("../../../../setups/last-social-v1/Member.json"),
        ]);
    }
    files
        .into_iter()
        .map(|file| Ok(serde_json::from_str(file)?))
        .collect()
}

fn matches_definition(row: &Value, request: &Value) -> bool {
    let expected = &request["schema"];
    let keys = &row["record_keys"];
    let Some(fields) = row["fields"].as_array() else {
        return false;
    };
    row["state"] == "Available"
        && row["owner_app_id"] == request["app_id"]
        && row["definition_id"].as_str().is_some_and(is_hex)
        && row.get("file_required").unwrap_or(&Value::Bool(false))
            == expected.get("file_required").unwrap_or(&Value::Bool(false))
        && keys["primary"] == expected["record_keys"]["primary"]
        && keys.get("alternates").is_none()
        && ["descriptive_name", "purpose_statement", "schema_type"]
            .iter()
            .all(|&field| row[field] == expected[field])
        && expected["fields"].as_array().is_some_and(|required| {
            required.iter().all(|field| {
                fields.contains(field)
                    && field.as_str().is_some_and(|name| {
                        ["field_types", "field_descriptions"]
                            .iter()
                            .all(|&kind| row[kind][name] == expected[kind][name])
                    })
            })
        })
}

impl Node {
    pub(super) fn schema_catalog(&self, id: &str) -> Result<Value> {
        self.db(
            "schemas",
            json!({"database":id,"include_full":true,"include_definition_ids":true}),
        )
    }

    pub(super) fn verify_setup(
        &self,
        setup: &str,
        id: &str,
        definitions: &[Value],
        allow_missing: bool,
    ) -> Result<Value> {
        let listing = self.schema_catalog(id)?;
        let mut rows = HashMap::new();
        for row in array(&listing, "schemas")? {
            rows.insert(string(row, "name")?, row);
        }
        let mut verified = json!({});
        for request in definitions {
            let name = string(&request["schema"], "name")?;
            let row = rows.get(name);
            if allow_missing && row.is_none() {
                continue;
            }
            let row = row
                .filter(|row| matches_definition(row, request))
                .with_context(|| format!("{name} does not match the {setup} version 1 setup"))?;
            verified[name] = row["definition_id"].clone();
        }
        Ok(verified)
    }

    pub(super) fn install_missing(
        &self,
        id: &str,
        definitions: &[Value],
        installed: &Value,
    ) -> Result<()> {
        let mut declarations = Vec::new();
        for request in definitions {
            if installed.get(string(&request["schema"], "name")?).is_none() {
                let mut body = request.clone();
                body["database"] = json!(id);
                declarations.push(body);
            }
        }
        self.declare_schemas(&declarations, true)
    }

    // The extension takes one schema per request. Limit concurrent requests for large apps.
    pub(super) fn declare_schemas(&self, declarations: &[Value], verify_after: bool) -> Result<()> {
        for batch in declarations.chunks(8) {
            std::thread::scope(|scope| -> Result<()> {
                let workers: Vec<_> = batch
                    .iter()
                    .map(|body| scope.spawn(move || self.db("declare_schema", body.clone())))
                    .collect();
                for worker in workers {
                    if let Err(error) = worker
                        .join()
                        .map_err(|_| anyhow!("schema installation failed"))?
                    {
                        // Only versioned setups reconcile conflicts with a full catalog check.
                        if !verify_after || status(&error) != Some(409) {
                            return Err(error);
                        }
                    }
                }
                Ok(())
            })?;
        }
        Ok(())
    }
}
