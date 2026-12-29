import Foundation
import LastDB

/// The side of the person who joins: one request, sent until it is answered. Every call runs
/// on the library's own thread, one after the other.
final class Guest {
    struct Join: Codable {
        var v = 1
        var app: String
        var owner: String
        var database: String
        var secret: String
        var name: String
        var note: String?
        var state: String
        var role: String?
        var told: Bool?
        var slots: [UInt64]?
        /// The request as it was sealed, until it is sent.
        var sealed: String?
        var slot: UInt64?
        var epoch: UInt64?
        var place: Int?
        var sentAt: UInt64?
        var lookedAt: UInt64?
        var notBefore: UInt64?

        var open: Bool { state == "asking" || state == "waiting" }
    }

    /// The mailbox drops a request after two days, so one with no answer goes again before that.
    private static let askAgain = 36 * hourMs
    private static let eager = hourMs / 6

    private let desk: Desk
    init(_ desk: Desk) { self.desk = desk }

    private func note(_ database: String) -> String { "join:\(database)" }
    private func read(_ database: String) throws -> Join? { try desk.read(note(database)) }
    private func write(_ join: Join) throws { try desk.write(note(join.database), join) }

    /// The role this node has now, when it is what the owner gave: a database that everyone may
    /// read still has a role after a person's own access ended.
    func standing(_ database: String) throws -> String? {
        guard try desk.holds(database), let role = try? desk.db.databaseRole(database: database) else { return nil }
        if role == "write" { return role }
        let join = try read(database)
        return join?.state == "joined" && join?.role == role ? role : nil
    }

    func begin(_ code: ShareCode, name: String, note: String) throws {
        if try standing(code.database) != nil { return }
        // A no that came while the app was closed is told once, before the person can ask again.
        if let held = try read(code.database), held.secret == code.secret,
           held.open || (held.state == "declined" && held.told != true) { return }
        try write(Join(
            app: desk.app, owner: code.owner, database: code.database, secret: code.secret,
            name: short(name, 40), note: short(note, 160), state: "asking", slots: []
        ))
    }

    func told(_ database: String) throws {
        guard var join = try read(database), join.state == "declined" else { return }
        join.told = true
        try write(join)
    }

    func state(_ database: String) throws -> String { try read(database)?.state ?? "stopped" }

    func waiting() throws -> [Waiting] {
        try desk.all("join:", as: Join.self).filter { $0.open && $0.app == desk.app }.map {
            Waiting(
                database: $0.database, name: $0.name,
                link: ShareCode(owner: $0.owner, database: $0.database, secret: $0.secret).text(page: nil)
            )
        }
    }

    func stop(_ database: String) throws {
        guard var join = try read(database), join.open else { return }
        join.state = "stopped"
        try write(join)
    }

    func turn(_ attempt: (() throws -> Bool) -> Bool) throws {
        for join in try desk.all("join:", as: Join.self) where join.app == desk.app {
            if join.state == "asking" { _ = attempt { try ask(join) } }
            // An answer to a request before this one also counts, so look in both states.
            if let now = try read(join.database), now.state == "waiting" { _ = attempt { try hear(now) } }
        }
    }

    /// Leave the request in the first free place.
    private func ask(_ saved: Join) throws -> Bool {
        var join = saved
        if (join.notBefore ?? 0) > now() { return false }
        let node = desk.db.node
        let epoch = Place.epoch(at: now())
        let started = join.epoch == epoch ? join.place : nil
        // Someone else can take the place in between: then the next one is tried.
        let start = try started ?? Place.firstFree { place in
            try node.mailboxGet(address: Place.address(join.secret, epoch, place)) != nil
        }
        for place in start..<Place.most {
            let address = Place.address(join.secret, epoch, place)
            if join.sealed == nil || join.epoch != epoch || join.place != place {
                let slot = freshSlot()
                let payload = AskPayload(database: join.database, name: join.name, note: join.note ?? "", slot: slot)
                let sealed = try node.mailboxSeal(
                    app: desk.app, purpose: AskPayload.purpose, payloadJson: Desk.json(payload),
                    recipientNodeKey: join.owner, address: address
                )
                // Saved before it is sent, so a try that was cut off sends the same request, not a second one.
                (join.epoch, join.place, join.sealed, join.slot) = (epoch, place, sealed.base64EncodedString(), slot)
                try write(join)
            }
            let object = Data(base64Encoded: join.sealed!)!
            do {
                try send(object, voucher: Place.voucher(join.secret, epoch, place))
            } catch {
                let there = try node.mailboxGet(address: address)
                if let there, there != object { continue } // someone else asked here: the next place
                if there == nil {
                    guard error.says("voucher", "paid", "payment") else { throw error }
                    // The owner's app has not run for a day, so no place is ready: ask again later.
                    join.notBefore = now() + 30000
                    try write(join)
                    return false
                }
            }
            // The owner may still answer the request before this one.
            join.slots = Array(((join.slots ?? []) + [join.slot!]).suffix(3))
            (join.state, join.sentAt, join.sealed) = ("waiting", now(), nil)
            try write(join)
            return false
        }
        join.notBefore = now() + 60000
        try write(join)
        return false
    }

    private func send(_ object: Data, voucher: String) throws {
        do {
            try desk.db.node.mailboxPutWithVoucher(object: object, voucher: voucher)
        } catch {
            guard error.noVouchers else { throw error }
            try desk.db.node.mailboxPut(object: object)
        }
    }

    /// Look for the owner's answer. True when this node now has the database.
    private func hear(_ saved: Join) throws -> Bool {
        var join = saved
        let node = desk.db.node
        let waited = now() - (join.sentAt ?? 0)
        if waited > Self.eager, now() - (join.lookedAt ?? 0) < 30000 { return false }
        var answer: AnswerPayload?
        for slot in join.slots ?? [] {
            let address = try node.contactAddress(contactNodeKey: join.owner, slot: slot)
            guard let object = try node.mailboxGet(address: address) else { continue }
            let opened = try node.mailboxOpen(app: desk.app, object: object)
            let payload = try JSONDecoder().decode(AnswerPayload.self, from: Data(opened.payloadJson.utf8))
            guard opened.signer == join.owner, opened.purpose == AnswerPayload.purpose, payload.database == join.database else {
                throw PeopleError.badLink
            }
            answer = payload
            if payload.ok { break }
        }
        guard let answer else {
            if waited > Self.eager {
                join.lookedAt = now()
                if waited > Self.askAgain { join.state = "asking" }
                try write(join)
            }
            return false
        }
        if answer.ok, try !desk.holds(join.database) {
            let added = try node.acceptLink(link: answer.link ?? "", name: "shared-\(join.database.prefix(12))")
            guard added.id == join.database else { throw PeopleError.badLink }
        }
        try write(Join(
            app: join.app, owner: join.owner, database: join.database, secret: join.secret, name: join.name,
            state: answer.ok ? "joined" : "declined", role: answer.role
        ))
        return answer.ok
    }
}
