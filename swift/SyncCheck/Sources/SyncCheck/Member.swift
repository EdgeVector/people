import Foundation
import LastDBPeople

struct Failed: Error, CustomStringConvertible {
    let description: String
    init(_ text: String) { description = text }
}

/// The same app as `scripts/sync-check/page.html`, so a phone and a web page can share.
let app = "people-check"
let schema = "people-check/Entry"
struct Entry: Codable { var text: String }

/// One person: what they keep between starts, and their running app.
final class Member: @unchecked Sendable {
    let name: String
    private let folder: URL
    private let seeds: MemorySeedStore
    private(set) var people: People!
    private var listening: Task<Void, Never>?
    private let lock = NSLock()
    private var asked: [Ask] = []
    var asks: [Ask] { lock.withLock { asked } }

    init(_ name: String, in scratch: URL, seed: Data? = nil) {
        self.name = name
        seeds = MemorySeedStore(seed: seed)
        folder = scratch.appendingPathComponent(name, isDirectory: true)
    }

    /// What opens this person's node again in another process.
    func seed() throws -> Data? { try seeds.load() }

    /// Start the app.
    @discardableResult
    func open(_ relay: String) async throws -> Member {
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        people = try await People.open(app: app, relayURL: relay, every: .milliseconds(250), directory: folder, seedStore: seeds)
        let stream = people.asks
        listening = Task { [weak self] in
            for await ask in stream { self?.lock.withLock { self?.asked.append(ask) } }
        }
        return self
    }

    func close() async throws {
        guard let people else { return }
        await people.close()
        await listening?.value
        try await people.run { try $0.close() }
        self.people = nil
        lock.withLock { asked = [] }
    }

    func create() async throws -> String {
        let setup = """
        [{"app_id":"\(app)","schema":{"name":"\(schema)","descriptive_name":"Entry",
        "purpose_statement":"One entry of the sharing check.","record_keys":{"primary":{"kind":"hash"}},
        "fields":{"text":{"type":"string","description":"What the entry says."}}}}]
        """
        return try await people.run { try $0.createDatabase(name: "shared-list", setup: Data(setup.utf8)).id }
    }

    func put(_ database: String, _ entries: [String: String]) async throws {
        try await people.run { db in
            for (key, text) in entries {
                _ = try db.putRecord(database: database, schema: schema, hash: key, record: Entry(text: text))
            }
        }
    }

    func drop(_ database: String, _ key: String) async throws {
        _ = try await people.run { try $0.deleteRecord(database: database, schema: schema, hash: key) }
    }

    func holds(_ database: String) async throws -> Bool {
        try await people.run { try $0.listDatabases().contains { $0.id == database } }
    }

    func records(_ database: String) async throws -> [String: String] {
        try await people.run { db in
            var found: [String: String] = [:]
            for address in try db.listRecords(database: database, schema: schema) {
                found[address.hash] = try db.getRecord(database: database, schema: schema, hash: address.hash, as: Entry.self)?.1.text
            }
            return found
        }
    }

    func ask(from name: String) async throws -> Ask {
        try await until("\(self.name) sees \(name)") { self.asks.last { $0.name == name } }
    }
}

/// How long a step may take until everyone agrees.
let limit = Duration.seconds(30)
let clock = ContinuousClock()

/// Ends the whole check when `what` is not done in time. `until` cannot: a join, or a call into
/// the library, that never comes back gives it no chance to look at the clock.
final class Watch: Sendable {
    private let timer: Task<Void, Error>

    init(_ what: String, limit: Duration = .seconds(90)) {
        timer = Task.detached {
            try await Task.sleep(for: limit)
            print("FAILED \(what): not done after \(limit)")
            exit(1)
        }
    }

    func done() { timer.cancel() }
}

@discardableResult
func until<T>(_ what: String, _ look: () async throws -> T?) async throws -> T {
    let start = clock.now
    while clock.now - start < limit {
        if let found = try? await look() { return found }
        try await Task.sleep(for: .milliseconds(25))
    }
    throw Failed("waited \(limit): \(what)")
}
