use crate::*;
use std::io::Read;
use uuid::Uuid;

pub(super) fn request_id(value: &Value) -> Result<&str> {
    let message = "use a canonical UUID for the sharing request and its selections";
    let text = value.as_str().context(message)?;
    let id = Uuid::parse_str(text).ok().context(message)?;
    ensure!(!id.is_nil() && id.to_string() == text, "{message}");
    Ok(text)
}

pub(super) fn submitted() -> Result<Value> {
    let mut raw = Vec::new();
    std::io::stdin().lock().take(16385).read_to_end(&mut raw)?;
    ensure!(
        (1..=16384).contains(&raw.len()),
        "provide a sharing declaration within 16 KiB"
    );
    let data: Value = serde_json::from_slice(&raw)?;
    let fields = data.as_object().context("provide a sharing declaration")?;
    ensure!(
        fields.len() == 3
            && ["requestId", "appId", "change"]
                .iter()
                .all(|k| fields.contains_key(*k)),
        "provide a request ID, an app ID, and a sharing change"
    );
    let id = request_id(&data["requestId"])?;
    let app = data["appId"].as_str().unwrap_or_default();
    ensure!(
        (1..=64).contains(&app.len())
            && app.as_bytes()[0].is_ascii_alphanumeric()
            && app
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-')),
        "enter the proposing app's identifier"
    );
    Ok(json!({"requestId":id,"appId":app,"change":parse_change(&data["change"])?}))
}

pub(super) fn owner(change: Value) -> Result<Value> {
    let change = parse_change(&change)?;
    let namespace = Uuid::new_v5(&Uuid::NAMESPACE_URL, b"people/owner-change");
    let id = Uuid::new_v5(&namespace, circles::encoded(&change).as_bytes());
    Ok(json!({"requestId":id.to_string(),"change":change}))
}

fn parse_change(change: &Value) -> Result<Value> {
    let fields = change
        .as_object()
        .context("provide a sharing declaration")?;
    let database = change["databaseId"].as_str().unwrap_or_default();
    ensure!(
        is_hex(database),
        "use a 64-character lowercase hex database id"
    );
    let operation = change["operation"].as_str().unwrap_or_default();
    let mut result = json!({"operation":operation,"databaseId":database});
    match operation {
        "setCircleBinding" | "removeCircleBinding" => {
            result["circleId"] = json!(request_id(&change["circleId"])?);
        }
        "setPersonGrant" | "removePersonGrant" => {
            let node = change["nodeKey"].as_str().unwrap_or_default();
            ensure!(is_hex(node), "choose a verified person");
            result["nodeKey"] = json!(node);
        }
        _ => bail!("choose a sharing declaration operation"),
    }
    if operation.starts_with("remove") {
        ensure!(fields.len() == 3, "a removal takes no role");
    } else if fields.len() == 4 && fields.contains_key("preset") {
        let preset = change["preset"].as_str().unwrap_or_default();
        ensure!(
            matches!(preset, "viewer" | "commenter" | "album-organizer"),
            "choose Viewer, Commenter, or Album organizer"
        );
        result["role"] = json!(crate::circles::role_named(preset)?);
    } else {
        let role = change["role"].as_str().unwrap_or_default();
        ensure!(
            fields.len() == 4 && matches!(role, "read" | "submit" | "write"),
            "choose one preset, or the role read, submit or write"
        );
        result["role"] = json!(role);
    }
    Ok(result)
}
