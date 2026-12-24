use clap::{Arg, ArgAction, Command};
fn command(name: &'static str, about: &'static str) -> Command {
    Command::new(name).about(about)
}
fn pos(name: &'static str, help: &'static str, required: bool) -> Arg {
    Arg::new(name).help(help).required(required)
}
fn option(name: &'static str, help: &'static str) -> Arg {
    Arg::new(name).long(name).help(help)
}
fn integer(s: &str) -> Result<String, String> {
    s.trim()
        .parse::<i64>()
        .map(|v| v.to_string())
        .map_err(|_| "expected an integer".to_owned())
}

fn resolve_option() -> Arg {
    option(
        "resolve",
        "Keep a grant made outside People as a direct grant, or apply People's grant",
    )
    .action(ArgAction::Append)
    .value_name("DATABASE:PERSON=keep|people")
}
fn apply_option() -> Arg {
    option(
        "apply",
        "Make the change. Without it the command only previews",
    )
    .action(ArgAction::SetTrue)
}
fn token_option() -> Arg {
    option(
        "token",
        "With --apply, refuse unless the change still matches this preview",
    )
}
fn defer_conflicts_option() -> Arg {
    option(
        "defer-conflicts",
        "With --apply, leave a database with an unresolved outside grant pending for `db retry`",
    )
    .action(ArgAction::SetTrue)
}

pub(super) fn person() -> Command {
    command("person", "Saved contacts")
        .subcommand_required(true)
        .subcommand(
            command("add", "Verify a contact file and save the contact")
                .arg(pos("name", "", true))
                .arg(option("node-key", "Independently verified node key").required(true))
                .arg(
                    option(
                        "contact",
                        "Contact file the person made with `people contact`",
                    )
                    .required(true),
                ),
        )
        .subcommand(command("list", "List saved contacts").arg(option(
            "prefix",
            "Only names that start with this text, ignoring case",
        )))
        .subcommand(
            command(
                "show",
                "Show what you share with a person and what they share with you",
            )
            .arg(pos("person", "Saved contact name, or node key", true)),
        )
        .subcommand(
            command("rename", "Change a contact's name")
                .arg(pos("person", "Saved contact name, or node key", true))
                .arg(pos("name", "New name", true)),
        )
        .subcommand(
            command(
                "remove",
                "Remove a contact that has no active grant and no circle membership",
            )
            .arg(pos("person", "Saved contact name, or node key", true)),
        )
}

pub(super) fn contact() -> Command {
    command(
        "contact",
        "Make this node's contact: the signed public keys another person saves with `person add`",
    )
    .arg(option(
        "out",
        "Write the contact to this file. Default: print it",
    ))
}

pub(super) fn circle() -> Command {
    command("circle", "Reusable lists of people linked to databases")
        .subcommand_required(true)
        .subcommand(command(
            "list",
            "List circles with their members and linked databases",
        ))
        .subcommand(command("show", "Show one circle").arg(pos(
            "circle",
            "Circle name or ID",
            true,
        )))
        .subcommand(
            command("set", "Create a circle or change the named parts of one")
                .arg(pos("circle", "Circle name or ID", true))
                .arg(
                    option("members", "Replace the members. Use '' for none")
                        .value_name("PERSON,PERSON"),
                )
                .arg(
                    option(
                        "link",
                        "Link a database with the role its members get on the whole database",
                    )
                    .action(ArgAction::Append)
                    .value_name("DATABASE=read|submit|write"),
                )
                .arg(
                    option("unlink", "Remove a database link")
                        .action(ArgAction::Append)
                        .value_name("DATABASE"),
                )
                .arg(option("rename", "New name for the circle").value_name("NAME"))
                .arg(resolve_option())
                .arg(defer_conflicts_option())
                .arg(apply_option())
                .arg(token_option()),
        )
        .subcommand(
            command("remove", "Remove a circle and the access it grants")
                .arg(pos("circle", "Circle name or ID", true))
                .arg(resolve_option())
                .arg(defer_conflicts_option())
                .arg(apply_option())
                .arg(token_option()),
        )
}

pub(super) fn db() -> Command {
    command("db", "Shared databases")
        .subcommand_required(true)
        .subcommand(
            command("create", "Create a share or an organization database")
                .arg(pos("name", "", true))
                .arg(
                    option(
                        "org",
                        "Organization database: grant writers `write` so they publish directly",
                    )
                    .action(ArgAction::SetTrue),
                )
                .arg(option(
                    "setup",
                    "Install a named setup, for example shared-albums or last-social-v1",
                ))
                .arg(
                    option("version", "Setup version")
                        .value_parser(integer)
                        .default_value("1"),
                ),
        )
        .subcommand(
            command("verify", "Verify a database against a named setup")
                .arg(pos("database", "Exact database ID", true))
                .arg(option("setup", "").required(true))
                .arg(
                    option("version", "Setup version")
                        .value_parser(integer)
                        .default_value("1"),
                )
                .arg(
                    option(
                        "finish",
                        "Install missing setup schemas in an owned database",
                    )
                    .action(ArgAction::SetTrue),
                ),
        )
        .subcommand(
            command(
                "attach-app",
                "Save an installed app on an owned database or a joined organization database",
            )
            .arg(pos("database", "Database name or ID", true))
            .arg(pos("app", "Installed app ID", true))
            .arg(option(
                "org",
                "Organization name. Default: the database name",
            ))
            .arg(option(
                "command",
                "Installed command to launch. Default: the app ID",
            )),
        )
        .subcommand(
            command(
                "app-binding",
                "Read the saved database for an organization and app",
            )
            .arg(pos("org", "Organization name", true))
            .arg(pos("app", "Installed app ID", true)),
        )
        .subcommand(command("list", "List owned and received databases"))
        .subcommand(
            command(
                "show",
                "Show one database, its roster and any pending change",
            )
            .arg(pos("database", "Database name or ID", true)),
        )
        .subcommand(
            command("accept", "Accept a People consent code")
                .arg(pos(
                    "receipt",
                    "Consent file. Default: read standard input",
                    false,
                ))
                .arg(
                    option("publisher", "Independently verified publisher node key").required(true),
                )
                .arg(option("name", "Local database name")),
        )
        .subcommand(
            command("retry", "Resume unfinished sharing updates")
                .arg(pos("database", "Database name or ID. Default: all", false))
                .arg(resolve_option()),
        )
}

pub(super) fn grant() -> Command {
    command("grant","Access for one person on one database").subcommand_required(true)
        .subcommand(command("list","List active grants")
            .arg(pos("database","Database name or ID. Default: all",false)))
        .subcommand(command("set","Give one person their own grant on a whole-database share")
            .arg(pos("database","Database name or ID",true))
            .arg(pos("person","Saved contact name, or node key",true))
            .arg(option("role","The signed role, or People's name for one (viewer, commenter, album-organizer). Default: read").value_name("read|submit|write").default_value("read"))
            .arg(resolve_option())
            .arg(apply_option())
            .arg(token_option()))
        .subcommand(command("remove","Remove one person's own grant: renewal stops and access ends at its grant end")
            .arg(pos("database","Database name or ID",true))
            .arg(pos("person","Saved contact name, or node key",true))
            .arg(resolve_option())
            .arg(apply_option())
            .arg(token_option()))
}

pub(super) fn invite() -> Command {
    command("invite", "Mint a hand-off consent code after a chain grant")
        .arg(pos("database", "Database name or ID", true))
        .arg(pos("person", "Saved contact name, or node key", false))
        .arg(
            option(
                "open",
                "Mint a Deliver consent code (grant#any); do not name a person",
            )
            .action(ArgAction::SetTrue),
        )
        .arg(option("name", "Contact name, with --contact"))
        .arg(option(
            "contact",
            "Contact file from `people contact`, for a new or updated contact",
        ))
        .arg(option(
            "out",
            "Write the consent code to this file, readable by you only",
        ))
}

pub(super) fn invitation() -> Command {
    command(
        "invitation",
        "Single-use encrypted invitations managed by People",
    )
    .subcommand_required(true)
    .subcommand(
        command("create", "Create an invitation for one new member")
            .arg(pos("database", "Database name or ID", true))
            .arg(option(
                "request-id",
                "Stable operation UUID; reuse when retrying",
            ))
            .arg(
                option("role", "")
                    .value_parser(["read", "submit", "write"])
                    .default_value("submit"),
            )
            .arg(
                option(
                    "serve",
                    "Print the link, then process invitations in the foreground",
                )
                .action(ArgAction::SetTrue),
            )
            .arg(option(
                "app",
                "Installed content app whose schemas are prepared in the database",
            )),
    )
    .subcommand(
        command("join", "Request membership with an invitation link")
            .arg(pos("receipt", "Link file. Default: standard input", false))
            .arg(option("request-id", "Stable local operation UUID"))
            .arg(option("name", "Local database name"))
            .arg(option("app", "Expected content app")),
    )
    .subcommand(
        command(
            "inspect",
            "Verify an invitation and show its access without claiming it",
        )
        .arg(pos("receipt", "Link file. Default: standard input", false))
        .arg(option("app", "Expected content app")),
    )
    .subcommand(
        command("status", "Read durable local invitation progress").arg(pos("operation", "", true)),
    )
    .subcommand(
        command(
            "cancel",
            "Cancel an unused invitation on its creating device",
        )
        .arg(pos("operation", "", true)),
    )
    .subcommand(
        command("process", "Process pending invitations on this device")
            .arg(
                option("watch", "Run until this foreground process is stopped")
                    .action(ArgAction::SetTrue),
            )
            .arg(
                option("exit-on-stdin-close", "")
                    .action(ArgAction::SetTrue)
                    .hide(true),
            )
            .arg(
                option("interval-ms", "")
                    .value_parser(integer)
                    .default_value("2000"),
            ),
    )
}

pub(super) fn request() -> Command {
    command("request", "Sharing changes proposed by apps")
        .subcommand_required(true)
        .subcommand(command(
            "submit",
            "Save a JSON declaration from standard input for owner review",
        ))
        .subcommand(command("status", "Read the outcome of a proposal").arg(pos(
            "request_id",
            "",
            true,
        )))
        .subcommand(
            command("list", "List proposals awaiting a decision")
                .arg(option("cursor", "Continue from nextCursor")),
        )
        .subcommand(
            command("show", "Preview what approving a proposal changes")
                .arg(pos("request_id", "", true))
                .arg(resolve_option()),
        )
        .subcommand(
            command("approve", "Approve a proposal and apply it")
                .arg(pos("request_id", "", true))
                .arg(resolve_option())
                .arg(token_option()),
        )
        .subcommand(command("decline", "Decline a proposal").arg(pos("request_id", "", true)))
}

pub(super) fn pick_database() -> Command {
    command(
        "pick-database",
        "List databases an app can use, or select one by ID",
    )
    .arg(
        option("intent", "")
            .required(true)
            .value_parser(["read", "write"]),
    )
    .arg(option("database", "Exact database ID"))
}

pub(super) fn check() -> Command {
    command(
        "check",
        "Check LastDB owner API compatibility before installation",
    )
}
