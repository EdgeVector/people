import Foundation
@_exported import LastDB

/// What went wrong, in terms an app can act on.
public enum PeopleError: LocalizedError, Sendable, Equatable {
    /// The owner needs a LastDB Cloud plan to share.
    case needsPlan
    /// The owner said no.
    case declined
    case badLink
    /// This node did not make the database, so it cannot share it.
    case notOwner(String)
    case noRequest
    /// `close` or `stopWaiting` was called.
    case stopped

    public var errorDescription: String? {
        switch self {
        case .needsPlan: "Sharing needs a LastDB Cloud plan."
        case .declined: "The owner said no."
        case .badLink: "This is not a share link, or part of it is missing."
        case .notOwner(let why): "This database cannot be shared from here: \(why)"
        case .noRequest: "This person did not ask to join."
        case .stopped: "The request was taken back."
        }
    }
}

public enum Role: String, Sendable { case read, write }

/// One person on the owner's list.
public struct Person: Sendable, Equatable, Identifiable {
    public enum State: String, Sendable { case asking, allowed, declined, removed }
    /// The person's node key. It is theirs alone.
    public let key: String
    public let database: String
    /// What the person typed. Nobody checked it.
    public let name: String
    public let note: String
    public let state: State
    /// What they may do now. Nil when they have no access.
    public let role: String?
    /// When their access ends unless this app renews it.
    public let until: Date?
    public let askedAt: Date
    public var id: String { "\(database):\(key)" }
}

/// A person who asks to join. The owner says `allow()` or `decline()`.
public struct Ask: @unchecked Sendable, Identifiable {
    public let database: String
    public let key: String
    public let name: String
    public let note: String
    public let askedAt: Date
    public var id: String { "\(database):\(key)" }
    /// Weak, so a request that an app keeps does not keep the database open.
    private(set) weak var people: People?

    public func allow(as role: Role? = nil) async throws { try await open().allow(database, person: key, as: role) }
    public func decline() async throws { try await open().decline(database, person: key) }
}

private extension Ask {
    func open() throws -> People {
        guard let people else { throw PeopleError.stopped }
        return people
    }
}

/// A database this person was let into.
public struct Joined: Sendable, Equatable {
    public let database: String
    public let role: String
}

/// What one `sync` did.
public struct Synced: Sendable {
    /// Each database: how it ended, what is still unsent, and whether there is more to do.
    public let databases: [DatabaseSync]
    /// When another sync is worth its cost. A hint.
    public let next: Duration
    /// The first thing that went wrong, for a log. Nil when nothing did.
    public let trouble: String?
}

/// A request of this person with no answer yet.
public struct Waiting: Sendable, Equatable {
    public let database: String
    public let name: String
    public let link: String
}

/// Social sharing for one app: one person shares a database with other people through one
/// link, and says yes or no to each person who asks to join.
///
///     let people = try await People.open(app: "trip-planner")
///     let link = try await people.share(database)                       // the owner
///     for await ask in people.asks { try await ask.allow() }            // the owner
///     let trip = try await people.join(link, name: "Ana").database      // the other person
///
/// It syncs by itself until `close()`, or only when the app calls `sync` if `every` is nil.
/// Everything it remembers is in this person's LastDB.
public final class People: @unchecked Sendable {
    /// This person's node key.
    public let key: String

    private let line: CoreThread
    /// Reading the owner's list does not wait for the network.
    private let reads: CoreThread
    private let desk: Desk
    private let owner: Owner
    private let guest: Guest
    private let every: Duration?
    /// The next two are used on `line` only.
    private var known: Bool
    private var told: Set<String> = []
    /// How far this app has heard of the changes of each database. Used on `line` only.
    private var heard: [String: (id: String, through: UInt64)] = [:]

    private let lock = NSLock()
    private var closed = false
    private var loop: Task<Void, Never>?
    private var problem: String?
    private var askers: [UUID: AsyncStream<Ask>.Continuation] = [:]
    private var changers: [UUID: AsyncStream<[String]>.Continuation] = [:]

    /// Start this app's own LastDB, or make a new one the first time, and share from it. The
    /// key is kept in the Keychain of this device.
    ///
    /// `every` is the time between two syncs that this library starts by itself. With nil,
    /// nothing syncs until the app calls `sync`, so the app chooses when. `join` then returns
    /// after a `sync` that brought the answer.
    ///
    /// `app` is your app's id, the same for everyone and on every platform: lower-case letters,
    /// digits and hyphens. Pass another `relayURL` only to try the app against `lastdb dev`.
    public static func open(
        app: String, relayURL: String = People.cloud, every: Duration? = .seconds(2),
        directory: URL? = nil, seedStore: (any SeedStore)? = nil
    ) async throws -> People {
        let configuration = Configuration(dataDirectory: directory, appSubdirectory: app, relayURL: relayURL, seedStore: seedStore)
        let db = try await CoreThread("lastdb-open").run { try LastDB.open(configuration) }
        return try await open(db, app: app, every: every, cloud: relayURL == People.cloud)
    }

    public static let cloud = "https://api.lastdb.com"

    /// Share from a LastDB that the app already has open. `cloud` is false for a relay of
    /// `lastdb dev`, which has no accounts.
    public static func open(_ db: LastDB, app: String, every: Duration? = .seconds(2), cloud: Bool = true) async throws -> People {
        precondition(app.wholeMatch(of: #/[a-z0-9][a-z0-9-]{0,40}/#) != nil, "app is lower-case letters, digits and hyphens")
        let line = CoreThread("lastdb-people")
        let desk = try await line.run { try Desk(db, app: app) }
        let people = People(desk, line: line, every: every, cloud: cloud)
        people.start()
        return people
    }

    private init(_ desk: Desk, line: CoreThread, every: Duration?, cloud: Bool) {
        self.desk = desk
        self.line = line
        self.every = every
        reads = CoreThread("lastdb-people-reads")
        key = desk.key
        owner = Owner(desk)
        guest = Guest(desk)
        known = !cloud
    }

    /// What went wrong in the last sync. The next one tries again.
    public var trouble: String? { lock.withLock { problem } }

    // MARK: - The owner

    /// The share link of a database this node made. It is the same link each time.
    ///
    /// With `page`, the link opens your app's page, with the code after the `#`. Access lasts
    /// for `access` and this app renews it while it runs, so a removed person keeps access for
    /// that long at most. With `newLink`, requests on the old link are not seen any more.
    public func share(
        _ database: String, page: URL? = nil, role: Role = .write,
        access: Duration = .seconds(7 * 24 * 60 * 60), newLink: Bool = false
    ) async throws -> String {
        try await line.run { [self] in
            try connect()
            return try owner.share(
                database, page: page, role: role.rawValue,
                accessMs: UInt64(access.components.seconds) * 1000, newLink: newLink
            )
        }
    }

    /// Take no more requests. People who are in stay in. `share` turns it on again.
    public func stopSharing(_ database: String) async throws { try await line.run { [self] in try owner.stop(database) } }

    /// Each person who asks, and those who asked while the app was closed.
    public var asks: AsyncStream<Ask> {
        AsyncStream { stream in
            let id = UUID()
            lock.withLock { askers[id] = stream }
            stream.onTermination = { [weak self] _ in _ = self?.lock.withLock { self?.askers.removeValue(forKey: id) } }
            line.add { [weak self] in
                self?.told = []
                try? self?.tell()
            }
        }
    }

    public func allow(_ database: String, person key: String, as role: Role? = nil) async throws {
        try await decide(database, key, "allowing", role)
    }

    public func decline(_ database: String, person key: String) async throws {
        try await decide(database, key, "declining", nil)
    }

    /// The owner's list, kept in the owner's LastDB. Leave out `database` for all of them.
    public func list(_ database: String? = nil) async throws -> [Person] {
        try await reads.run { [self] in try owner.people(database) }
    }

    /// Take a person's access away. Returns when it ends.
    @discardableResult
    public func remove(_ database: String, person key: String) async throws -> Date {
        try await line.run { [self] in try owner.remove(database, key) }
    }

    // MARK: - The person who joins

    /// Ask to join, and wait for the owner's answer. It returns when the owner allowed it and
    /// this node has the database, and throws `PeopleError.declined` when the owner said no.
    /// After a restart call it again with the same link: it carries on, and does not ask twice.
    public func join(_ link: String, name: String = "", note: String = "") async throws -> Joined {
        guard let code = ShareCode(link) else { throw PeopleError.badLink }
        if code.owner == key { return Joined(database: code.database, role: "owner") }
        try await line.run { [self] in
            try guest.begin(code, name: name, note: note)
            if every != nil { _ = turn(.zero) }
        }
        while true {
            let role: String? = try await line.run { [self] in
                if let role = try guest.standing(code.database) { return role }
                switch try guest.state(code.database) {
                case "declined":
                    try guest.told(code.database)
                    throw PeopleError.declined
                case "stopped": throw PeopleError.stopped
                default: return nil
                }
            }
            if let role { return Joined(database: code.database, role: role) }
            if lock.withLock({ closed }) { throw PeopleError.stopped }
            try await Task.sleep(for: min(every ?? .milliseconds(500), .milliseconds(500)))
        }
    }

    /// Requests of this person with no answer yet.
    public func waiting() async throws -> [Waiting] { try await line.run { [self] in try guest.waiting() } }

    public func stopWaiting(_ database: String) async throws { try await line.run { [self] in try guest.stop(database) } }

    // MARK: - Both

    /// Read and write records. Calls run one after the other, away from the main thread, and do
    /// not wait for the network.
    public func run<T>(_ work: @escaping (LastDB) throws -> T) async throws -> T {
        try await reads.run { [desk] in try work(desk.db) }
    }

    /// The databases that may have new records, each time there are some.
    public var changes: AsyncStream<[String]> {
        AsyncStream { stream in
            let id = UUID()
            lock.withLock { changers[id] = stream }
            stream.onTermination = { [weak self] _ in _ = self?.lock.withLock { self?.changers.removeValue(forKey: id) } }
        }
    }

    /// Sync every database for `budget` at most while there is more to do, and send and answer
    /// requests. Being offline does not throw: the result says how each database ended.
    @discardableResult
    public func sync(budget: Duration = .seconds(5)) async -> Synced {
        let synced = try? await line.run { [self] in turn(budget) }
        return synced ?? Synced(databases: [], next: .seconds(5), trouble: nil)
    }

    /// Stop the background work. The node stays open.
    public func close() async {
        let (loop, streams) = lock.withLock {
            closed = true
            return (self.loop, (askers.values.map { $0 }, changers.values.map { $0 }))
        }
        loop?.cancel()
        await loop?.value
        streams.0.forEach { $0.finish() }
        streams.1.forEach { $0.finish() }
        try? await line.run {}
    }

    deinit { loop?.cancel() }

    private func start() {
        guard let every else { return }
        loop = Task { [weak self] in
            while !Task.isCancelled {
                await self?.sync()
                try? await Task.sleep(for: every)
            }
        }
    }

    private func report(_ what: String?) { lock.withLock { problem = what } }

    private func decide(_ database: String, _ key: String, _ state: String, _ role: Role?) async throws {
        try await line.run { [self] in
            let person = try owner.decide(database, key, state, role: role?.rawValue)
            do {
                _ = try owner.answer(person)
                try connect()
                _ = try desk.db.sync(budget: .zero)
            } catch {
                report(error.localizedDescription) // the next turn sends it
            }
        }
    }

    // MARK: - On the library's thread

    /// LastDB Cloud has to know this node's key before it takes anything from it.
    private func connect() throws {
        guard !known else { return }
        try desk.db.connectCloud()
        known = true
    }

    private func turn(_ budget: Duration) -> Synced {
        var failed: Error?
        var wrote = false
        var last: SyncReport?
        var changed: [String] = []
        // One thing that cannot be done now does not hold up the others.
        let attempt: (() throws -> Bool) -> Bool = { work in
            do {
                wrote = try work() || wrote
                return true
            } catch {
                failed = error
                return false
            }
        }
        let sync: (Duration) -> Void = { budget in
            _ = attempt {
                try self.connect()
                last = try self.desk.db.sync(budget: budget)
                return false
            }
        }
        sync(budget)
        _ = attempt { try self.owner.turn(attempt); return false }
        _ = attempt { try self.guest.turn(attempt); return false }
        if wrote { sync(.zero) }
        _ = attempt { changed = try self.news(); try self.tell(); return false }
        if !changed.isEmpty {
            for stream in lock.withLock({ Array(changers.values) }) { stream.yield(changed) }
        }
        let databases = last?.databases ?? []
        // A database whose account has to pay is the owner's to settle. It is in the result.
        let held = databases.first { $0.outcome != .ok && $0.outcome != .paymentRequired }
        let trouble = failed?.localizedDescription ?? held.map { $0.reason ?? "\($0.outcome)" }
        report(trouble)
        return Synced(
            databases: databases, next: .milliseconds(Int64(clamping: last?.nextInMs ?? 5000)),
            trouble: trouble
        )
    }

    /// The databases with records this app has not heard of.
    private func news() throws -> [String] {
        try desk.db.listDatabases().map(\.id).filter { id in
            let before = heard[id]
            guard let page = try? desk.db.changes(database: id, after: before?.through ?? 0) else { return false }
            heard[id] = (page.id, page.head)
            return before?.id != page.id || page.gap || !page.changes.isEmpty
        }
    }

    private func tell() throws {
        let streams = lock.withLock { Array(askers.values) }
        guard !streams.isEmpty else { return }
        for person in try owner.asking() where told.insert("\(person.database):\(person.key):\(person.slot ?? 0)").inserted {
            let ask = Ask(
                database: person.database, key: person.key, name: person.name, note: person.note,
                askedAt: date(person.askedAt), people: self
            )
            streams.forEach { $0.yield(ask) }
        }
    }
}
