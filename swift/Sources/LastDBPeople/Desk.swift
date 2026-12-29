import CryptoKit
import Foundation
import LastDB

// What both sides of sharing use: the link, the numbered places for requests, and the notes
// this library keeps in the person's own LastDB. `web/shared.mjs` is the same for web apps,
// and the two have to stay alike: a phone can join what a web page shares.

let hourMs: UInt64 = 60 * 60 * 1000
let dayMs: UInt64 = 24 * hourMs

/// Requests go into numbered places, in order. The numbers start again every `epochMs`, so the
/// next free place is always near the start.
enum Place {
    static let epochMs = 8 * hourMs
    static let most = 256

    static func epoch(at time: UInt64) -> UInt64 { time / epochMs }
    static func address(_ secret: String, _ epoch: UInt64, _ place: Int) -> String {
        digest("lastdb-people-ask-v1", secret, epoch, place)
    }
    static func voucher(_ secret: String, _ epoch: UInt64, _ place: Int) -> String {
        digest("lastdb-people-voucher-v1", secret, epoch, place)
    }

    /// The first free place. Places fill in order, so a few looks find it: at 0, 3, 15 and so on up
    /// to a free one, then halving what is left. A look is a public read, and much cheaper than a
    /// refused write.
    static func firstFree(_ isTaken: (Int) throws -> Bool) rethrows -> Int {
        var free = 0 // every place before this one is taken
        var end = 0
        while end < most, try isTaken(end) {
            free = end + 1
            end = min(most, end * 4 + 3)
        }
        while free < end {
            let middle = (free + end) / 2
            if try isTaken(middle) { free = middle + 1 } else { end = middle }
        }
        return free
    }

    private static func digest(_ label: String, _ secret: String, _ epoch: UInt64, _ place: Int) -> String {
        SHA256.hash(data: Data("\(label)\0\(secret)\0\(epoch)\0\(place)".utf8)).hex
    }
}

/// The sealed messages: a request to the owner, and the owner's answer.
struct AskPayload: Codable {
    static let purpose = "people-ask-v1"
    var v = 1
    var database: String
    var name: String
    var note: String
    var slot: UInt64
}

struct AnswerPayload: Codable {
    static let purpose = "people-answer-v1"
    var v = 1
    var database: String
    var ok: Bool
    var role: String?
    var link: String?
}

/// One node, the app it serves, and the notes kept for sharing. This library is the only one
/// that writes them, so they are read from the node once and a turn asks the node for none.
final class Desk: @unchecked Sendable {
    private static let book = "lastdb-people"
    let db: LastDB
    let app: String
    let key: String
    private let lock = NSLock()
    private var notes: [String: Data] = [:]

    init(_ db: LastDB, app: String) throws {
        self.db = db
        self.app = app
        key = try db.nodeKey()
        for key in try db.list(namespace: Self.book) {
            if let body = try db.get(namespace: Self.book, key: key), !body.isEmpty { notes[key] = Data(body.utf8) }
        }
    }

    func read<T: Decodable>(_ key: String, as type: T.Type = T.self) throws -> T? {
        try lock.withLock { notes[key] }.map { try JSONDecoder().decode(type, from: $0) }
    }

    func write(_ key: String, _ note: some Encodable) throws {
        let body = try Self.json(note)
        try db.put(namespace: Self.book, key: key, body: body)
        lock.withLock { notes[key] = Data(body.utf8) }
    }

    func all<T: Decodable>(_ start: String, as type: T.Type = T.self) throws -> [T] {
        try lock.withLock { notes.filter { $0.key.hasPrefix(start) } }.values.map { try JSONDecoder().decode(type, from: $0) }
    }

    func holds(_ database: String) throws -> Bool {
        try db.listDatabases().contains { $0.id == database }
    }

    static func json(_ value: some Encodable) throws -> String {
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        return String(decoding: try encoder.encode(value), as: UTF8.self)
    }
}

func now() -> UInt64 { UInt64(Date().timeIntervalSince1970 * 1000) }
func short(_ text: String, _ length: Int) -> String {
    String(text.trimmingCharacters(in: .whitespacesAndNewlines).prefix(length))
}
func freshSecret() -> String { SymmetricKey(size: .bits256).withUnsafeBytes { Data($0).hex } }
/// Which of two nodes' shared addresses an answer goes to. 48 bits, which JavaScript also holds.
func freshSlot() -> UInt64 { UInt64.random(in: 1..<(1 << 48)) }

extension Error {
    func says(_ words: String...) -> Bool {
        let text = String(describing: self)
        return words.contains { text.localizedCaseInsensitiveContains($0) }
    }
    /// A relay of one's own takes requests without vouchers.
    var noVouchers: Bool { says("vouchers require the LastDB Cloud") }
}

extension Sequence where Element == UInt8 {
    var hex: String { map { String(format: "%02x", $0) }.joined() }
}
