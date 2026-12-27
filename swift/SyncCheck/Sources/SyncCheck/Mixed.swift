import Foundation
import LastDBPeople

/// Share with a web page, both ways. `scripts/sync-check/mixed.mjs` is the page's side. It
/// passes the page's link and reads this app's link from the first line.
@MainActor func shareWithWebPage(relay: String, scratch: URL, webLink: String) async throws {
    let phone = try await Member("phone", in: scratch).open(relay)
    let mine = try await phone.create()
    try await phone.put(mine, ["app": "from the app"])
    print("link \(try await phone.people.share(mine))")
    let joins = Task { try await phone.people.join(webLink, name: "phone") }
    try await phone.ask(from: "web").allow()
    let theirs = try await joins.value.database
    try await phone.put(theirs, ["app": "from the app"])
    let both = ["app": "from the app", "web": "from the page"]
    for database in [mine, theirs] {
        try await until("the app holds both records") { try await phone.records(database) == both ? true : nil }
    }
    print("agreed")
    // The page still has to fetch what was written here.
    _ = readLine()
    try await phone.close()
}
