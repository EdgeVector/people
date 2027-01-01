import Foundation
import LastDBPeople

// Shares a database between people with the library and nothing else, then checks after every
// step that everyone holds exactly the same records. `scripts/swift-sync-check.sh` starts the
// relay and passes its address and a scratch folder.

setvbuf(stdout, nil, _IONBF, 0)
let relay = CommandLine.arguments[1]
let scratch = URL(fileURLWithPath: CommandLine.arguments[2], isDirectory: true)
if CommandLine.arguments.count == 5, CommandLine.arguments[3] == "offline" {
    try await writeOffline(relay: relay, scratch: scratch, database: CommandLine.arguments[4])
    exit(0)
}
if CommandLine.arguments.count > 3 {
    try await shareWithWebPage(relay: relay, scratch: scratch, webLink: CommandLine.arguments[3])
    exit(0)
}

/// Access lasts this long and is renewed at half of it, so a round sees both.
let shortAccess = Duration.seconds(12)

let starting = Watch("everyone opens, and the owner shares")
let owner = try await Member("owner", in: scratch).open(relay)
let ana = try await Member("Ana", in: scratch).open(relay)
let ben = try await Member("Ben", in: scratch).open(relay)
let database = try await owner.create()
/// What everyone has to hold.
var wanted = Dictionary(uniqueKeysWithValues: (0..<20).map { ("first-\($0)", "made before sharing \($0)") })
try await owner.put(database, wanted)

func must(_ value: Bool, _ what: String) throws { if !value { throw Failed(what) } }

/// Do `work`, then wait until everyone named holds `wanted`, with nothing extra.
@MainActor func step(_ title: String, _ who: [Member], _ work: @MainActor () async throws -> Void) async throws {
    let watch = Watch(title)
    defer { watch.done() }
    let start = clock.now
    try await work()
    do {
        try await until(title) {
            for one in who where try await one.records(database) != wanted { return Bool?.none }
            return true
        }
    } catch {
        for one in who {
            let held = (try? await one.records(database)) ?? [:]
            let off = Set(held.keys).union(wanted.keys).filter { held[$0] != wanted[$0] }
            print("\(one.name): \(off.count) records differ \(off.sorted().prefix(5)) \(one.people.trouble ?? "")")
        }
        throw error
    }
    let took = (clock.now - start).components
    print("ok  \(title): \(took.seconds * 1000 + took.attoseconds / 1_000_000_000_000_000) ms")
}

@MainActor func write(_ one: Member, _ entries: [String: String]) async throws {
    try await one.put(database, entries)
    wanted.merge(entries) { $1 }
}

@MainActor func drop(_ one: Member, _ key: String) async throws {
    try await one.drop(database, key)
    wanted[key] = nil
}

let link = try await owner.people.share(database, page: URL(string: "https://app.example/list"), access: shortAccess)
let again = try await owner.people.share(database, page: URL(string: "https://app.example/list"), access: shortAccess)
try must(link == again, "the link changed")
starting.done()

let anaJoins = Task { try await ana.people.join(link, name: "Ana") }
let benJoins = Task { try await ben.people.join(link, name: "Ben") }
let fromAna = try await owner.ask(from: "Ana")
let fromBen = try await owner.ask(from: "Ben")
let early = [try await ana.holds(database), try await ben.holds(database)]
try must(early == [false, false], "someone holds the database before the owner said yes")
try await step("a yes, and the records are there", [owner, ana]) {
    try await fromAna.allow()
    let joined = try await anaJoins.value
    try must(joined.database == database && joined.role == "write", "Ana joined something else")
}
try must(try await !ben.holds(database), "Ben holds the database after a yes to Ana")
try await step("a second yes", [owner, ana, ben]) {
    try await fromBen.allow()
    _ = try await benJoins.value
}

let all = [owner, ana, ben]
try await step("the owner writes", all) { try await write(owner, ["by-owner": "one"]) }
try await step("a guest writes", all) { try await write(ana, ["by-ana": "one"]) }
try await step("a guest changes the owner's records", all) {
    try await write(ben, ["by-owner": "changed by Ben", "first-0": "changed by Ben"])
}
try await step("the owner changes a guest's record", all) { try await write(owner, ["by-ana": "changed by the owner"]) }
try await step("a guest and the owner delete", all) {
    try await drop(ana, "first-1")
    try await drop(owner, "by-ana")
}
try await step("three write 20 each at once", all) {
    let sets = all.map { one in Dictionary(uniqueKeysWithValues: (0..<20).map { ("\(one.name)-\($0)", one.name) }) }
    try await withThrowingTaskGroup(of: Void.self) { group in
        for (one, entries) in zip(all, sets) { group.addTask { try await one.put(database, entries) } }
        try await group.waitForAll()
    }
    for entries in sets { wanted.merge(entries) { $1 } }
}
try await step("three write the same record at once", all) {
    try await withThrowingTaskGroup(of: Void.self) { group in
        for one in all { group.addTask { try await one.put(database, ["fought": "by \(one.name)"]) } }
        try await group.waitForAll()
    }
    // Everyone settles on one of the three, and stays with it.
    var before = ""
    let settled: String = try await until("all agree on the record all three wrote") {
        var held: [String] = []
        for one in all { held.append(try await one.records(database)["fought"] ?? "") }
        try await Task.sleep(for: .milliseconds(600))
        defer { before = held.joined(separator: ",") }
        return Set(held).count == 1 && before == held.joined(separator: ",") ? held[0] : nil
    }
    wanted["fought"] = settled
}

try await ben.close()
try await step("two go on without the third", [owner, ana]) {
    try await write(owner, ["while-ben-away": "one", "owner-0": "changed while Ben was away"])
    try await drop(ana, "owner-1")
}
try await step("someone who was closed opens and catches up", all) { try await ben.open(relay) }

try await ana.close()
try await writeElsewhere(as: ana, scratch: scratch, database: database)
wanted.merge(writtenOffline) { $1 }
wanted[droppedOffline] = nil
try await write(ben, ["meanwhile": "by Ben"])
try await step("someone who wrote with no network is back", all) { try await ana.open(relay) }

// Cara asks while the owner's app is closed, closes hers too, and is told no.
let refusal = Watch("Cara asks, and hears no")
let cara = try await Member("Cara", in: scratch).open(relay)
try await owner.close()
let unheard = Task { [people = cara.people!] in try await people.join(link, name: "Cara") }
try await until("Cara's request is sent") { try await cara.people.waiting().isEmpty ? nil : true }
try await Task.sleep(for: .seconds(1))
try await write(ana, ["owner-away": "by Ana"])
try await cara.close()
_ = await unheard.result
try await step("the owner opens again: the request and the changes are there", all) {
    try await owner.open(relay)
    try await owner.ask(from: "Cara").decline()
}
try await cara.open(relay)
do {
    _ = try await cara.people.join(link, name: "Cara")
    throw Failed("Cara got in after a no")
} catch PeopleError.declined {}
try must(try await !cara.holds(database), "Cara holds the database after a no")
refusal.done()

// Ben is removed. Their access ends, and what happens after that does not reach them.
let row = try await owner.people.list(database).first { $0.name == "Ben" }!
try must(row.state == .allowed && row.role == "write" && row.until! > Date(), "Ben is not on the owner's list")
let end = try await owner.people.remove(database, person: row.key)
try must(end.timeIntervalSinceNow <= 12, "a removed person keeps access for too long")
try await Task.sleep(for: .seconds(max(0, end.timeIntervalSinceNow) + 1.5))
try await step("two go on after one is removed", [owner, ana]) {
    try await write(owner, ["after-ben": "by the owner"])
    try await write(ana, ["after-ben-2": "by Ana"])
}
try? await ben.put(database, ["from-outside": "Ben"])
try await Task.sleep(for: .seconds(3))
let outside = [try await owner.records(database), try await ana.records(database)]
try must(outside.allSatisfy { $0["from-outside"] == nil }, "a removed person can still write")
let seen = (try? await ben.records(database)) ?? [:]
try must(seen["after-ben"] == nil && seen["after-ben-2"] == nil, "a removed person still gets records")
let states = try await owner.people.list(database)
try must(states.first { $0.name == "Ben" }?.state == .removed, "Ben is not marked as removed")
try must(states.first { $0.name == "Ana" }?.state == .allowed, "Ana lost their place")
print("ok  a removed person gets nothing new and cannot write")

for one in all + [cara] { try await one.close() }
print("sync check: everyone agreed after every step")
