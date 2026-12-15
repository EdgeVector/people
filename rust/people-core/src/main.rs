mod cli;
mod output;
use people_core::*;
fn run() -> Result<()> {
    let (node, cmd, a, json) = cli::parse()?;
    output::emit(node.execute(&cmd, &a)?, json)
}
fn main() {
    if let Err(e) = run() {
        eprintln!(
            "people: {}",
            e.to_string()
                .split_whitespace()
                .collect::<Vec<_>>()
                .join(" ")
        );
        std::process::exit(1)
    }
}
