use people_core::*;
use std::io::{self, IsTerminal, Write};
pub fn emit(mut v: Value, json: bool) -> Result<()> {
    let mut out = io::stdout().lock();
    if json || !out.is_terminal() {
        v.sort_all_objects();
        writeln!(out, "{v}")?
    } else {
        let text = match &v {
            Value::Array(rows) => table(rows),
            Value::Object(_) if v.get("token").is_some() || v.get("applied").is_some() => {
                change(&v)
            }
            Value::Object(_) => fields(&v),
            Value::Null => String::new(),
            _ => cell("", &v),
        };
        if !text.is_empty() {
            writeln!(out, "{text}")?
        }
    }
    Ok(())
}
fn role(v: &Value) -> &str {
    match v.as_str() {
        Some("read") => "read only",
        Some("submit") => "can submit changes",
        Some("write") => "can publish changes directly",
        _ => "no access",
    }
}
fn cell(k: &str, v: &Value) -> String {
    match v {
        Value::Null => "-".into(),
        Value::Bool(b) => if *b { "True" } else { "False" }.into(),
        Value::String(s) => s.clone(),
        Value::Array(a) if a.is_empty() => "-".into(),
        Value::Array(a) => a.iter().map(|v| cell("", v)).collect::<Vec<_>>().join(", "),
        Value::Object(m) if k == "links" && m.is_empty() => "-".into(),
        Value::Object(m) if k == "links" => m
            .iter()
            .map(|(id, r)| format!("{id}: {}", role(r)))
            .collect::<Vec<_>>()
            .join(", "),
        Value::Object(_) => v["name"]
            .as_str()
            .map(str::to_owned)
            .unwrap_or_else(|| canonical(v)),
        _ => v.to_string(),
    }
}
fn table(rows: &[Value]) -> String {
    if rows.is_empty() {
        return "None.".into();
    }
    if !rows.iter().all(Value::is_object) {
        return rows
            .iter()
            .map(|r| cell("", r))
            .collect::<Vec<_>>()
            .join("\n");
    }
    let mut cols = vec![];
    for row in rows {
        for k in row.as_object().unwrap().keys() {
            if !cols.contains(k) {
                cols.push(k.clone())
            }
        }
    }
    let mut lines = vec![cols.clone()];
    for row in rows {
        lines.push(cols.iter().map(|k| cell(k, &row[k])).collect())
    }
    let widths: Vec<_> = (0..cols.len())
        .map(|i| {
            lines
                .iter()
                .map(|line| line[i].chars().count())
                .max()
                .unwrap()
        })
        .collect();
    lines
        .iter()
        .map(|line| {
            line.iter()
                .zip(&widths)
                .map(|(s, w)| format!("{s:width$}", width = *w))
                .collect::<Vec<_>>()
                .join("  ")
                .trim_end()
                .to_owned()
        })
        .collect::<Vec<_>>()
        .join("\n")
}
fn fields(v: &Value) -> String {
    v.as_object()
        .unwrap()
        .iter()
        .map(|(k, x)| {
            let sub = match x {
                Value::Object(_) if k != "links" => fields(x),
                Value::Array(rows) if !rows.is_empty() && rows.iter().all(Value::is_object) => {
                    table(rows)
                }
                _ => return format!("{k}: {}", cell(k, x)),
            };
            format!("{k}:\n  {}", sub.replace('\n', "\n  "))
        })
        .collect::<Vec<_>>()
        .join("\n")
}
fn items(v: &Value) -> impl Iterator<Item = &Value> {
    v.as_array().into_iter().flatten()
}
fn change(v: &Value) -> String {
    let mut lines = vec![];
    let name = |m: &Value| {
        let k = m["nodeKey"].as_str().unwrap_or("");
        v["contactNames"][k].as_str().unwrap_or(k).to_owned()
    };
    let delta = |m: &Value| {
        format!(
            "{}: {} -> {}",
            name(m),
            role(&m["before"]["role"]),
            role(&m["after"]["role"])
        )
    };
    let status = |m: &Value| {
        format!(
            "{}{}",
            cell("", &m["status"]),
            m.get("entryHash")
                .map(|h| format!(" at entry {}", cell("", h)))
                .unwrap_or_default()
        )
    };
    if let Some(subject) = v.get("subjectName") {
        lines.push(format!(
            "{}: {} for {}",
            v["appId"].as_str().unwrap_or("owner"),
            cell("", &v["change"]["operation"]),
            cell("", subject)
        ))
    }
    if v.get("before").is_some() {
        lines.push(format!("{}: {}", cell("", &v["name"]), delta(v)))
    }
    for r in items(&v["databases"]) {
        let title = r["name"]
            .as_str()
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| r["databaseId"].as_str().unwrap_or(""));
        if r.get("status").is_some() {
            lines.push(format!("{title}: {}", status(r)))
        } else if r.get("error").is_none() && items(&r["changes"]).next().is_none() {
            lines.push(format!("{title}: access stays the same"))
        }
        if let Some(e) = r.get("error") {
            lines.push(format!("{title}: {}", cell("", e)))
        }
        for m in items(&r["changes"]) {
            lines.push(format!("{title}: {}", delta(m)))
        }
        for m in items(&r["conflicts"]) {
            lines.push(format!(
                "{title}: {} was changed outside People to {}",
                name(m),
                role(&m["current"]["role"])
            ))
        }
    }
    if items(&v["pending"]).next().is_some() {
        lines.push(format!(
            "unfinished: {}. Run `people db retry`.",
            cell("", &v["pending"])
        ))
    }
    if v.get("status").is_some() && v.get("databases").is_none() {
        lines.push(format!("status: {}", status(v)))
    }
    if v["applied"] == false || v.get("applied").is_none() && v.get("token").is_some() {
        lines.push(
            if v.get("requestId").is_some() {
                "Nothing was changed. Approve it with `people request approve`."
            } else {
                "Nothing was changed. Rerun with --apply to make this change."
            }
            .into(),
        );
        if let Some(token) = v.get("token") {
            lines.push(format!("token: {}", cell("", token)))
        }
    }
    if let Some(end) = v.get("untilMs").filter(|n| n.is_i64() || n.is_u64()) {
        lines.push(format!("grant ends: {}", cell("", end)));
    }
    lines.join("\n")
}
