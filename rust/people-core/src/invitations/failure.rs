//! Journal diagnostics contain only closed labels and status codes. Provider
//! text may contain endpoints or invitation material and must stay private.
use super::*;
use lastdb_app_client::{ApiError, Error};

const SNAPSHOT: &str =
    "this database must publish its first snapshot before signing authority entries";
const WAIT: &str = "The database has not published its first snapshot; this invitation will retry.";
const UNAVAILABLE: &str = "LastDB or mailbox is unavailable; this operation will resume.";

fn snapshot(api: &ApiError) -> bool {
    api.status == 503 && api.code().as_str() == "busy" && api.error.message == SNAPSHOT
}
fn paid(api: &ApiError) -> bool {
    matches!(
        api.error.message.as_str(),
        "mailbox upload requires a paid account"
            | "mailbox upload requires a connected paid account"
    )
}
fn refused(api: &ApiError) -> bool {
    matches!(api.status, 400 | 401 | 403 | 404 | 409 | 422)
}
fn reason(api: &ApiError) -> String {
    let message = api.error.message.as_str();
    if let Some(code) = message.strip_prefix("mailbox request failed: ") {
        if code.len() == 3
            && matches!(code.as_bytes()[0], b'1'..=b'5')
            && code.bytes().all(|b| b.is_ascii_digit())
        {
            return format!("mailbox_http_{code}");
        }
    }
    match message {
        s if s.starts_with("mailbox configuration: mailbox_origin") => "mailbox_origin_unavailable",
        s if s.starts_with("mailbox configuration:") => "mailbox_configuration",
        s if s.starts_with("mailbox contract:") => "mailbox_contract",
        _ if paid(api) => "paid_account_required",
        "mailbox invite was already used" => "voucher_used",
        "active paid cloud subscription required — run 'lastdb cloud payment checkout' first" => {
            "cloud_payment_required"
        }
        "this node's key may not share this database" => "publisher_permission_missing",
        "this app socket is bound to another database" => "app_database_binding_mismatch",
        _ if snapshot(api) => "first_snapshot_pending",
        _ if api.status == 409 && api.code().as_str() == "no_cloud_account" => "no_cloud_account",
        _ => "native_refusal",
    }
    .into()
}
fn diagnostic(api: &ApiError, action: &str, phase: &Value) -> Value {
    let mut report =
        json!({"phase":phase,"action":action,"httpStatus":api.status,"reason":reason(api)});
    let code = api.code().as_str();
    if matches!(code, "busy" | "no_cloud_account") {
        report["code"] = json!(code)
    }
    report
}
fn resume(s: &mut Value, api: &ApiError) {
    let delay = api.retry_after.or_else(|| {
        let detail = serde_json::to_value(api.error.detail.as_ref()?).ok()?;
        Some(detail["retry_after_ms"].as_u64()?.div_ceil(1000))
    });
    if let Some(seconds @ 1..=86400) = delay {
        s["resumeAt"] = json!(now_ms() + seconds as i64 * 1000)
    } else {
        clear(s, &["resumeAt"])
    }
}
fn preparation_failure(s: &mut Value, api: Option<&ApiError>, transport: bool) {
    let (reason, message) = match api {
        Some(e) if snapshot(e) => {
            resume(s, e);
            ("transport", WAIT)
        }
        Some(e) if e.status == 403 && paid(e) => (
            "eligibility",
            "Connect the publisher to a paid LastDB cloud account, then retry this invitation.",
        ),
        Some(e) if refused(e) => ("refused", "Invitation preparation failed verification."),
        None if !transport => (
            "verification",
            "Invitation preparation failed verification.",
        ),
        _ => ("transport", "Mailbox unavailable; preparation will resume."),
    };
    s["failure"] = json!({"stage":"preparing","reason":reason});
    s["status"] = json!(if reason == "transport" {
        "preparing"
    } else {
        "failed"
    });
    s["error"] = json!(message);
}
impl Service<'_> {
    pub(super) fn failure(&self, s: &mut Value, err: &anyhow::Error, worker: bool) -> Result<()> {
        let api = api_error(err);
        let action = self.action.get();
        let transport = err.is::<std::io::Error>()
            || matches!(
                err.downcast_ref::<Error>(),
                Some(Error::Transport(_) | Error::NoSocket(_))
            );
        if let Some(e) = api.filter(|_| worker) {
            s["diagnostic"] = diagnostic(e, action, &s["status"]);
        }
        if s["kind"] == "owner" && s["status"] == "preparing" {
            preparation_failure(s, api, transport);
        } else if let Some(e) = api {
            if s["kind"] == "owner"
                && (snapshot(e)
                    || (e.status == 503 && e.code().as_str() == "busy" && action == "databases"))
            {
                if s.get("grantAck").is_none() {
                    s["status"] = json!("bound")
                }
                s["error"] = json!(if snapshot(e) {
                    WAIT
                } else {
                    "LastDB is busy; this invitation will retry."
                });
                resume(s, e);
            } else if refused(e) {
                s["status"] = json!("failed");
                s["error"] = json!(if s["kind"] == "join" {
                    "Invitation request was refused; it may already be used."
                } else {
                    "Invitation processing was refused."
                });
            } else {
                s["error"] = json!(UNAVAILABLE)
            }
        } else if transport {
            s["error"] = json!(UNAVAILABLE)
        } else {
            s["status"] = json!("failed");
            s["error"] = json!("Invitation verification failed; no new access will be granted.");
        }
        self.journal.save(s)
    }
}
