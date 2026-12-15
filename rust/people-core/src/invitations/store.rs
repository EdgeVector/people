use super::*;
use fs2::FileExt;
use std::{
    fs::{self, DirBuilder, File, OpenOptions},
    io::{ErrorKind, Read, Write},
    os::unix::fs::{DirBuilderExt, OpenOptionsExt},
    path::PathBuf,
};

const MAX_BYTES: usize = 512 * 1024;
const MAX_OPERATIONS: usize = 1000;
pub(super) struct Journal(PathBuf);

pub(super) fn operation(id: &str) -> Result<&str> {
    ensure!(
        Uuid::parse_str(id).is_ok_and(|v| !v.is_nil() && v.to_string() == id),
        "use a canonical UUID for the invitation operation"
    );
    Ok(id)
}

impl Journal {
    pub(super) fn new(node: &Node) -> Result<Self> {
        // Python scopes journals by Path.resolve(), including symlinks such as /tmp.
        // The launcher may restrict metadata access outside the app data directory.
        let home = node
            .home
            .canonicalize()
            .or_else(|_| std::path::absolute(&node.home))?;
        let root = node
            .state_dir()
            .join("invitations-v1")
            .join(sha(&home.to_string_lossy()));
        DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(&root)?;
        Ok(Self(root))
    }
    fn exclusive(&self, name: &str) -> Result<File> {
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .mode(0o600)
            .open(self.0.join(format!("{name}.lock")))?;
        FileExt::lock_exclusive(&file)?;
        Ok(file)
    }
    pub(super) fn lock(&self, id: &str) -> Result<File> {
        self.exclusive(operation(id)?)
    }
    pub(super) fn join_lock(&self, invite: &Value) -> Result<File> {
        self.exclusive(&format!("join-{}", checked_hex(invite, "inviteId")?))
    }
    pub(super) fn operations(&self) -> Result<Vec<String>> {
        let mut ids = Vec::new();
        for entry in fs::read_dir(&self.0)? {
            let path = entry?.path();
            if path.extension().is_some_and(|ext| ext == "json") {
                let stem = path
                    .file_stem()
                    .and_then(|s| s.to_str())
                    .context("invalid journal filename")?;
                ids.push(operation(stem)?.to_owned());
                ensure!(
                    ids.len() <= MAX_OPERATIONS,
                    "invitation journal has too many operations"
                );
            }
        }
        ids.sort();
        Ok(ids)
    }
    pub(super) fn load(&self, id: &str) -> Result<Option<Value>> {
        let path = self.0.join(format!("{}.json", operation(id)?));
        let file = match File::open(path) {
            Ok(f) => f,
            Err(e) if e.kind() == ErrorKind::NotFound => return Ok(None),
            Err(e) => return Err(e.into()),
        };
        let mut raw = Vec::new();
        file.take(MAX_BYTES as u64 + 1).read_to_end(&mut raw)?;
        ensure!(
            raw.len() <= MAX_BYTES,
            "invitation journal exceeds its size limit"
        );
        let state: Value = serde_json::from_slice(&raw)
            .map_err(|_| anyhow!("invitation journal is invalid; refusing recovery"))?;
        ensure!(
            state["operationId"] == id,
            "invitation journal identity differs; refusing recovery"
        );
        Ok(Some(state))
    }
    pub(super) fn resolve(&self, state: Value) -> Result<Value> {
        if state["kind"] != "alias" {
            return Ok(state);
        }
        let target = state["target"]
            .as_str()
            .map(|id| self.load(id))
            .transpose()?
            .flatten();
        target
            .filter(|s| s["kind"] == "join")
            .context("invitation recovery reference is missing; refusing a new claim")
    }
    pub(super) fn save(&self, state: &Value) -> Result<()> {
        let id = operation(string(state, "operationId")?)?;
        let path = self.0.join(format!("{id}.json"));
        let raw = canonical(state);
        ensure!(
            raw.len() <= MAX_BYTES,
            "invitation journal exceeds its size limit"
        );
        // Serialize new entries across operation locks so concurrent joins respect the cap.
        let _capacity = if !path.try_exists()? {
            let lock = self.exclusive("capacity")?;
            ensure!(
                self.operations()?.len() < MAX_OPERATIONS,
                "invitation journal is full; retain existing recovery state"
            );
            Some(lock)
        } else {
            None
        };
        let tmp = self.0.join(format!(".writing-{}", Uuid::new_v4()));
        let mut file = OpenOptions::new()
            .create_new(true)
            .write(true)
            .mode(0o600)
            .open(&tmp)?;
        let result = file
            .write_all(raw.as_bytes())
            .and_then(|_| file.sync_all())
            .and_then(|_| fs::rename(&tmp, path));
        if result.is_err() {
            let _ = fs::remove_file(tmp);
        }
        result?;
        File::open(&self.0)?.sync_all()?;
        Ok(())
    }
}
