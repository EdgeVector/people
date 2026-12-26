use super::commands::*;
use clap::{ArgAction, Command};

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
                .arg(
                    option(
                        "app",
                        "Install the schemas of this installed app. Run it again to resume",
                    )
                    .value_name("APP")
                    .conflicts_with_all(["org", "setup", "version"]),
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
