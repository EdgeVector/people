//! Compatibility types for the Rust People implementation.
//!
//! The schema manifest remains the source of truth. Rust code must use these
//! names and fields without changing the stored contract.

pub use anyhow::{anyhow, bail, ensure, Context, Result};
use serde::Deserialize;
pub use serde_json::{json, Value};
mod circles;
mod contacts;
mod invitations;
mod node;
#[cfg(feature = "portable")]
pub mod portable;
mod requests;
mod setup;
mod sharing;
mod views;
pub use contacts::fold;
pub use node::*;
pub use views::*;
pub fn string<'a>(v: &'a Value, k: &str) -> Result<&'a str> {
    v[k].as_str()
        .with_context(|| format!("missing or invalid {k}"))
}
pub fn array<'a>(v: &'a Value, k: &str) -> Result<&'a Vec<Value>> {
    v[k].as_array()
        .with_context(|| format!("missing or invalid {k}"))
}
pub fn sha(text: &str) -> String {
    use sha2::{Digest, Sha256};
    format!("{:x}", Sha256::digest(text.as_bytes()))
}
pub fn checked_name(s: &str) -> Result<&str> {
    let n = s.trim();
    ensure!(
        (1..=100).contains(&n.chars().count()),
        "enter a name of 1 to 100 characters"
    );
    Ok(n)
}
pub fn is_hex(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|c| c.is_ascii_digit() || matches!(c, b'a'..=b'f'))
}
pub fn now_ms() -> i64 {
    chrono::Utc::now().timestamp_millis()
}
pub fn canonical(v: &Value) -> String {
    let mut sorted = v.clone();
    sorted.sort_all_objects();
    sorted.to_string()
}

pub const APP_ID: &str = "people";
pub const VERSION: &str = env!("CARGO_PKG_VERSION");
pub const PERSON_SCHEMA: &str = "people/Person";
pub const ADDRESS_BOOK_SCHEMA: &str = "people/AddressBookEntry";
pub const SHARING_UPDATE_SCHEMA: &str = "people/SharingUpdate";
pub const CIRCLE_SCHEMA: &str = "people/Circle";
pub const DATABASE_UPDATE_SCHEMA: &str = "people/DatabaseUpdate";
pub const CIRCLE_POLICY_SCHEMA: &str = "people/CirclePolicy";
pub const SHARING_REQUEST_SCHEMA: &str = "people/SharingRequest";
pub const PENDING_SHARING_REQUEST_SCHEMA: &str = "people/PendingSharingRequest";
pub const DATABASE_SETUP_SCHEMA: &str = "people/DatabaseSetup";
pub const DATABASE_APP_SCHEMA: &str = "people/DatabaseApp";

#[derive(Debug, Clone, Deserialize, PartialEq, Eq)]
pub struct AppManifest {
    pub app_id: String,
    pub version: String,
    pub schemas: Vec<SchemaManifest>,
}

#[derive(Debug, Clone, Deserialize, PartialEq, Eq)]
pub struct SchemaManifest {
    pub name: String,
    pub schema_type: String,
    pub fields: Vec<String>,
    pub record_keys: serde_json::Value,
    pub field_types: serde_json::Value,
}

/// The checked-in manifest is shared by the installer and the Rust core.
/// This prevents a second, drifting schema definition from entering the port.
pub fn manifest() -> Result<AppManifest, serde_json::Error> {
    serde_json::from_str(include_str!("../../../lastdb-app.json"))
}

pub fn schema_names() -> Result<Vec<String>, serde_json::Error> {
    manifest().map(|manifest| {
        manifest
            .schemas
            .into_iter()
            .map(|schema| schema.name)
            .collect()
    })
}
