mod commands;
mod db;
use clap::{Arg, ArgAction, Command};
use commands::*;
use db::db;
use people_core::*;
pub fn parse() -> Result<(Node, String, Value, bool)> {
    let root = Command::new("people")
        .version(VERSION)
        .about("Remember people and share databases from one LastDB home.")
        .subcommand_required(true)
        .arg(
            Arg::new("data-dir")
                .long("data-dir")
                .env("LASTDB_HOME")
                .required(true)
                .help("LastDB home directory"),
        )
        .arg(
            Arg::new("lastdb")
                .long("lastdb")
                .default_value("lastdb")
                .help("The lastdb program, used to find the node socket"),
        )
        .arg(
            Arg::new("grant-length")
                .long("grant-length")
                .default_value("24h")
                .help("Grant period, for example 24h, 7d, 10m or 90s"),
        )
        .arg(
            Arg::new("json")
                .long("json")
                .global(true)
                .action(ArgAction::SetTrue)
                .help("Print JSON. Piped output is JSON without this flag"),
        )
        .subcommand(person())
        .subcommand(contact())
        .subcommand(circle())
        .subcommand(db())
        .subcommand(grant())
        .subcommand(invite())
        .subcommand(invitation())
        .subcommand(request())
        .subcommand(pick_database())
        .subcommand(check())
        .get_matches();
    let (noun, group) = root.subcommand().unwrap();
    let (command, leaf) = match group.subcommand() {
        Some((verb, m)) => (format!("{noun} {verb}"), m),
        None => (noun.to_owned(), group),
    };
    let mut args = json!({});
    for id in leaf.ids() {
        let k = id.as_str();
        let field = k.replace('-', "_");
        args[field] = if let Ok(Some(b)) = leaf.try_get_one::<bool>(k) {
            json!(b)
        } else if matches!(k, "link" | "unlink" | "resolve") {
            json!(leaf.get_many::<String>(k).unwrap().collect::<Vec<_>>())
        } else {
            json!(leaf.get_one::<String>(k))
        };
    }
    let option = |k: &str| root.get_one::<String>(k).unwrap();
    let length = option("grant-length");
    let invalid = "give a grant length such as 24h, 7d, 10m or 90s";
    ensure!(
        length.is_ascii() && (2..=8).contains(&length.len()) && !length.starts_with('0'),
        invalid
    );
    let (n, u) = length.split_at(length.len() - 1);
    ensure!(n.bytes().all(|b| b.is_ascii_digit()), invalid);
    let ms = n.parse::<i64>()?
        * match u {
            "s" => 1000,
            "m" => 60000,
            "h" => 3600000,
            "d" => 86400000,
            _ => bail!(invalid),
        };
    ensure!(ms <= 366 * 86400000, "a grant length is at most 366 days");
    Ok((
        Node::new(option("data-dir").into(), option("lastdb").into(), ms)?,
        command,
        args,
        root.get_flag("json"),
    ))
}
