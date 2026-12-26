use crate::*;
use serde_json::Map;
use std::{
    env, fs,
    path::{Path, PathBuf},
};

fn label(s: &str) -> bool {
    (1..=64).contains(&s.len())
        && s.as_bytes()[0].is_ascii_alphanumeric()
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.' | b'-'))
}

fn address(org: &str, app: &str) -> Result<Value> {
    ensure!(
        label(org) && label(app),
        "use a short organization name and installed app ID"
    );
    Ok(json!({"hash":org,"range":app}))
}

fn describe(org: &str, app: &str, fields: &Value) -> Value {
    json!({"org":org,"appId":app,"databaseId":fields["database_id"],"command":fields["command"]})
}

fn apps_root() -> Result<PathBuf> {
    if let Some(root) = env::var_os("LASTDB_APPS_ROOT").filter(|s| !s.is_empty()) {
        return Ok(root.into());
    }
    let home = env::var_os("HOME")
        .filter(|s| !s.is_empty())
        .context("HOME is required for managed apps")?;
    Ok(PathBuf::from(home).join(".local/share/lastdb-apps"))
}

fn object(path: &Path, message: String) -> Result<Value> {
    fs::read(path)
        .ok()
        .and_then(|data| serde_json::from_slice::<Value>(&data).ok())
        .filter(Value::is_object)
        .context(message)
}

/// The signed access and the manifest of an installed app.
pub(super) fn installed_app(app: &str) -> Result<(Value, Value)> {
    ensure!(label(app), "use an installed app ID");
    let current = apps_root()?.join(app).join("current");
    let mut receipt = object(
        &current.join("lastdb-app-install.json"),
        format!("app '{app}' is not installed"),
    )?;
    ensure!(
        receipt["version"] == 1,
        "app '{app}' has an unsupported install receipt"
    );
    ensure!(
        receipt["inactive"] == false,
        "app '{app}' is inactive and cannot prepare database schemas"
    );
    let manifest = object(
        &current.join("source/lastdb-app.json"),
        format!("app '{app}' has an invalid manifest"),
    )?;
    ensure!(
        manifest["app_id"] == app
            && receipt["app_id"] == app
            && manifest["version"].is_string()
            && receipt["app_version"] == manifest["version"],
        "app '{app}' has an invalid manifest"
    );
    ensure!(
        receipt["listing"]["access"].is_object(),
        "app '{app}' declares no LastDB access"
    );
    Ok((receipt["listing"]["access"].take(), manifest))
}

fn has_command(app: &str, manifest: &Value, command: &str) -> Result<()> {
    let source = apps_root()?.join(app).join("current/source");
    let matched = manifest["install"]["links"]
        .as_array()
        .is_some_and(|links| {
            links.iter().any(|link| {
                link["command"] == command
                    && link["source"]
                        .as_str()
                        .is_some_and(|path| !path.is_empty() && source.join(path).exists())
            })
        });
    ensure!(matched, "app '{app}' has no command '{command}'");
    Ok(())
}

fn wanted_schemas(access: &Value) -> Result<(Map<String, Value>, bool)> {
    let mut wanted = Map::new();
    for side in [&access["read"], &access["write"]] {
        if let Some(entries) = side.as_object() {
            for (name, id) in entries {
                ensure!(
                    !name.is_empty() && id.as_str().is_some_and(|s| !s.is_empty()),
                    "invalid schema grant entry for '{name}'"
                );
                if let Some(previous) = wanted.get(name) {
                    ensure!(
                        previous.is_null() || previous == id,
                        "schema '{name}' is signed to two definition ids"
                    );
                }
                wanted.insert(name.clone(), id.clone());
            }
        } else if let Some(names) = side.as_array() {
            for value in names {
                let name = value
                    .as_str()
                    .filter(|s| !s.is_empty())
                    .with_context(|| format!("invalid schema grant entry for {value}"))?;
                wanted.entry(name).or_insert(Value::Null);
            }
        }
    }
    Ok((wanted, access["read"] == "*" || access["write"] == "*"))
}

fn manifest_catalog(app: &str, manifest: &Value) -> Result<Map<String, Value>> {
    let schemas = manifest["schemas"]
        .as_array()
        .with_context(|| format!("app '{app}' manifest schemas must be a list"))?;
    let mut catalog = Map::new();
    for entry in schemas {
        let raw = entry["name"]
            .as_str()
            .map(str::trim)
            .filter(|name| !name.is_empty())
            .with_context(|| format!("app '{app}' has an invalid schema in its manifest"))?;
        let name = match raw.split_once('/') {
            Some((ns, local)) if !ns.is_empty() && !local.is_empty() => raw.to_owned(),
            _ => format!("{app}/{raw}"),
        };
        ensure!(
            !catalog.contains_key(&name),
            "app '{app}' lists '{name}' more than once"
        );
        catalog.insert(name, entry.clone());
    }
    Ok(catalog)
}

impl Node {
    /// Declare the app's schemas that the database lacks. Returns the names of all of them.
    pub(super) fn prepare_installed_schemas(
        &self,
        id: &str,
        app: &str,
        access: &Value,
        manifest: &Value,
    ) -> Result<Vec<String>> {
        let (mut wanted, wide) = wanted_schemas(access)?;
        if wanted.is_empty() && !wide {
            return Ok(Vec::new());
        }
        let catalog = manifest_catalog(app, manifest)?;
        if wide {
            let prefix = format!("{app}/");
            for name in catalog.keys() {
                if wanted.contains_key(name) {
                    continue;
                }
                ensure!(
                    name.starts_with(&prefix),
                    "app '{app}' may not declare schema '{name}' outside namespace '{app}/'"
                );
                wanted.insert(name.clone(), Value::Null);
            }
        }
        let listing = self.schema_catalog(id)?;
        let held: std::collections::HashMap<_, _> = array(&listing, "schemas")?
            .iter()
            .filter_map(|row| Some((row["name"].as_str()?, &row["definition_id"])))
            .collect();
        let mut declarations = Vec::new();
        for (name, signed_id) in &wanted {
            if held
                .get(name.as_str())
                .is_some_and(|&id| signed_id.is_null() || id == signed_id)
            {
                continue;
            }
            let schema = catalog
                .get(name)
                .with_context(|| format!("schema '{name}' is missing from app '{app}' manifest"))?;
            let namespace = name.split_once('/').context("missing schema namespace")?.0;
            declarations.push(
                json!({"database":id,"app_id":namespace,"schema":schema,"intent":"catalog_sync"}),
            );
        }
        self.declare_schemas(&declarations, false)?;
        Ok(wanted.into_iter().map(|(name, _)| name).collect())
    }

    pub(super) fn attach_app(&self, a: &Value) -> Result<Value> {
        let database = self.selected(string(a, "database")?)?;
        let org = a["org"]
            .as_str()
            .filter(|s| !s.is_empty())
            .or_else(|| database["name"].as_str())
            .unwrap_or_default();
        let may = &database["may"];
        ensure!(
            !org.is_empty()
                && database["state"] == "ready"
                && database["default"] != true
                && (may["grant"] == true || may["read"] == true),
            "select a ready owned database or joined organization and give it a name"
        );
        let app = string(a, "app")?;
        let key = address(org, app)?;
        let command = a["command"]
            .as_str()
            .filter(|s| !s.is_empty())
            .unwrap_or(app);
        ensure!(label(command), "use a valid installed command name");
        let id = string(&database, "id")?;
        let fields = json!({"database_id":id,"command":command});
        let previous = self.get(DATABASE_APP_SCHEMA, key.clone())?;
        if let Some(record) = &previous {
            ensure!(
                record["fields"] == fields,
                "{org} already has a different binding for {app}"
            );
        }
        let (access, manifest) = installed_app(app)?;
        has_command(app, &manifest, command)?;
        self.prepare_installed_schemas(id, app, &access, &manifest)?;
        if previous.is_none() {
            if let Err(error) = self.put(DATABASE_APP_SCHEMA, key.clone(), fields.clone(), None) {
                if status(&error) != Some(409)
                    || !self
                        .get(DATABASE_APP_SCHEMA, key)?
                        .is_some_and(|row| row["fields"] == fields)
                {
                    return Err(error);
                }
            }
        }
        Ok(describe(org, app, &fields))
    }

    pub(super) fn app_binding(&self, org: &str, app: &str) -> Result<Value> {
        let record = self
            .get(DATABASE_APP_SCHEMA, address(org, app)?)?
            .with_context(|| format!("{org} has no binding for {app}; use people db attach-app"))?;
        let fields = &record["fields"];
        ensure!(
            fields["database_id"].as_str().is_some_and(is_hex)
                && fields["command"].as_str().is_some_and(label),
            "the saved binding for {org} and {app} is invalid"
        );
        Ok(describe(org, app, fields))
    }
}
