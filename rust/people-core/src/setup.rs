use crate::*;
use rand::{rngs::OsRng, RngCore};

mod bindings;
mod catalog;

const PENDING: &str = "pending-key:";

impl Node {
    pub fn setup_command(&self, cmd: &str, a: &Value) -> Result<Value> {
        match cmd {
            "db attach-app" => self.attach_app(a),
            "db app-binding" => self.app_binding(string(a, "org")?, string(a, "app")?),
            "db create" | "db verify" => {
                let version = a["version"].as_str().unwrap_or("1").trim().parse::<i64>()?;
                let setup = a["setup"].as_str().unwrap_or_default();
                let create = cmd == "db create";
                if let Some(app) = a["app"].as_str().filter(|_| create) {
                    return self.create_app_database(checked_name(string(a, "name")?)?, app);
                }
                if create && setup.is_empty() {
                    return self.create_database(checked_name(string(a, "name")?)?, None);
                }
                ensure!(
                    !create || a["org"] != true,
                    "--org creates an empty organization database; attach apps after creation"
                );
                let definitions = catalog::definitions(setup, version)?;
                let selector = string(a, if create { "name" } else { "database" })?;
                ensure!(
                    (1..=64).contains(&selector.len())
                        && selector
                            .bytes()
                            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-')),
                    "enter a valid database ID or local name"
                );
                let (database, verified) = if create {
                    self.provision(setup, selector, &definitions, None)?
                } else {
                    let existing = self.setup_database(selector)?;
                    if a["finish"] == true {
                        let name = existing["name"].as_str().unwrap_or_default();
                        ensure!(
                            existing["may"]["grant"] == true && !name.is_empty(),
                            "select a named database you own to finish setup"
                        );
                        self.provision(setup, name, &definitions, Some(&existing))?
                    } else {
                        (
                            existing,
                            self.verify_setup(setup, selector, &definitions, false)?,
                        )
                    }
                };
                Ok(json!({"databaseId":database["id"],"name":database["name"],
                    "setupName":setup,"version":version,"definitions":verified}))
            }
            _ => bail!("unknown setup command: {cmd}"),
        }
    }

    fn setup_database(&self, id: &str) -> Result<Value> {
        self.database_rows()?
            .into_iter()
            .find(|row| row["id"] == id)
            .filter(|row| row["default"] != true && row["state"] == "ready")
            .context("select a ready whole-database share by ID")
    }

    /// Create a database and place an installed app's schemas in it. The app's own signed
    /// manifest is the only source of the schemas, so People knows no app by name.
    fn create_app_database(&self, name: &str, app: &str) -> Result<Value> {
        // Read the app first: a missing app must not leave an empty database behind.
        let (access, manifest) = bindings::installed_app(app)?;
        ensure!(
            manifest["schemas"]
                .as_array()
                .is_some_and(|s| !s.is_empty()),
            "app '{app}' declares no schemas; create the database without --app"
        );
        let key = format!("app:{app}:{name}");
        let (database, saved) = self.reserved_database(&key, name, None)?;
        let id = string(&database, "id")?;
        // A later run also adds schemas that a newer version of the app declares.
        let schemas = self.prepare_installed_schemas(id, app, &access, &manifest)?;
        if saved["fields"]["ready"] != true {
            self.save_setup(&key, id, true, Some(&saved))?;
        }
        Ok(json!({"databaseId":id,"name":database["name"],"appId":app,
            "appVersion":manifest["version"],"schemas":schemas}))
    }

    fn provision(
        &self,
        setup: &str,
        name: &str,
        definitions: &[Value],
        existing: Option<&Value>,
    ) -> Result<(Value, Value)> {
        let key = format!("{setup}:1:{name}");
        let (database, saved) = self.reserved_database(&key, name, existing)?;
        let id = string(&database, "id")?;
        let ready = saved["fields"]["ready"] == true;
        if !ready {
            let installed = self.verify_setup(setup, id, definitions, true)?;
            self.install_missing(id, definitions, &installed)?;
        }
        let verified = self.verify_setup(setup, id, definitions, false)?;
        if !ready {
            self.save_setup(&key, id, true, Some(&saved))?;
        }
        Ok((database, verified))
    }

    /// The owned database reserved under `key`, created on the first run or after a lost reply.
    fn reserved_database(
        &self,
        key: &str,
        name: &str,
        existing: Option<&Value>,
    ) -> Result<(Value, Value)> {
        let mut saved = match self.get(DATABASE_SETUP_SCHEMA, json!(key))? {
            Some(record) => record,
            None => self.reserve_setup(key, name, existing)?,
        };
        let stored = string(&saved["fields"], "database_id")?;
        let database = if let Some(retry) = stored.strip_prefix(PENDING) {
            self.create_database(name, Some(retry))?
        } else if let Some(row) = existing {
            ensure!(
                row["id"] == stored,
                "this setup is already bound to a different database"
            );
            row.clone()
        } else if saved["fields"]["ready"] == true {
            self.setup_database(stored)?
        } else {
            // A bare ID can also be the original create key after a lost response.
            match self
                .database_rows()?
                .into_iter()
                .find(|row| row["id"] == stored)
            {
                Some(row) => row,
                None => self.create_database(name, Some(stored))?,
            }
        };
        let id = string(&database, "id")?;
        ensure!(
            existing.map_or(true, |row| row["id"] == id) && database["may"]["grant"] == true,
            "this setup belongs to an owned database"
        );
        if id != stored {
            saved = self.save_setup(key, id, false, Some(&saved))?;
        }
        Ok((database, saved))
    }

    fn reserve_setup(&self, key: &str, name: &str, existing: Option<&Value>) -> Result<Value> {
        if let Some(row) = existing {
            return self.save_setup(key, string(row, "id")?, false, None);
        }
        ensure!(
            !self.database_rows()?.iter().any(|row| row["name"] == name),
            "that name is already in use; select the owned database by ID to finish setup"
        );
        // Persist the random retry key before asking LastDB to create the database.
        let mut bytes = [0u8; 32];
        OsRng.try_fill_bytes(&mut bytes)?;
        self.save_setup(
            key,
            &format!("{PENDING}{}", hex::encode(bytes)),
            false,
            None,
        )
    }

    fn save_setup(
        &self,
        key: &str,
        id: &str,
        ready: bool,
        previous: Option<&Value>,
    ) -> Result<Value> {
        let fields = json!({"database_id":id,"ready":ready});
        match self.put(DATABASE_SETUP_SCHEMA, json!(key), fields.clone(), previous) {
            Ok(revision) => Ok(json!({"fields":fields,"revision":revision})),
            Err(error) if status(&error) == Some(409) => {
                // Adopt the winning reservation. Later writes must agree on ID and progress.
                let current = self.get(DATABASE_SETUP_SCHEMA, json!(key))?;
                current
                    .filter(|row| {
                        previous.is_none()
                            || (row["fields"]["database_id"] == id
                                && (!ready || row["fields"]["ready"] == true))
                    })
                    .ok_or(error)
            }
            Err(error) => Err(error),
        }
    }

    /// Invitations require an already prepared database. Only attach-app installs schemas.
    pub fn prepare_app(&self, database: &Value, app: &str) -> Result<()> {
        let id = string(database, "id")?;
        let listing = self.db("schemas", json!({"database":id}))?;
        let prefix = format!("{app}/");
        ensure!(
            array(&listing, "schemas")?.iter().any(|row| {
                if row["owner_app_id"].is_null() {
                    row["name"]
                        .as_str()
                        .is_some_and(|name| name.starts_with(&prefix))
                } else {
                    row["owner_app_id"] == app
                }
            }),
            "prepare the app's schemas in this database before inviting"
        );
        Ok(())
    }
}
