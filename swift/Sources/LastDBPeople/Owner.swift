import Foundation
import LastDB

/// The owner's side: one link, the requests that come in on it, and the answers. Every call
/// runs on the library's own thread, one after the other.
final class Owner {
    /// The link of one database, and which of its places are used and paid for.
    struct Share: Codable, Equatable {
        var v = 1
        var app: String
        var database: String
        var secret: String
        var role: String
        var accessMs: UInt64
        var on = true
        var taken: [String: Int] = [:]
        var paid: [String: Int] = [:]
    }

    /// One person on the owner's list.
    struct Note: Codable {
        var v = 1
        var app: String
        var database: String
        var key: String
        var role: String?
        var accessMs: UInt64?
        var name: String
        var note: String
        var askedAt: UInt64
        var slot: UInt64?
        var state: String
    }

    // A person who asks may have no paid account, so the owner pays for each place with a
    // voucher. LastDB Cloud takes a voucher for a day at most. These places are kept ready for
    // this epoch and the two after it, so a link works for at least 16 hours after the owner's
    // app last ran, and that many people can ask in an epoch while it is closed.
    private static let ahead: UInt64 = 2
    private static let free = 16
    // Each voucher is a request to the relay. A new link waits for the first places only, and a
    // turn pays for a few, so the rest do not hold up the person who shares or the requests that
    // come in.
    private static let first = 4
    private static let few = 4
    /// The mailbox keeps an object for two days.
    private static let kept = 2 * dayMs
    private static let sweepMs = hourMs / 6
    static let access = 7 * dayMs
    private static let renew = 3650 * dayMs
    private static let briskMs = hourMs / 3

    private let desk: Desk
    private var sweptAt: UInt64 = 0

    init(_ desk: Desk) { self.desk = desk }

    private func shareNote(_ database: String) -> String { "share:\(database)" }
    private func personNote(_ database: String, _ key: String) -> String { "person:\(database):\(key)" }

    func share(_ database: String, page: URL?, role: String, accessMs: UInt64, newLink: Bool) throws -> String {
        let held: Share? = newLink ? nil : try desk.read(shareNote(database))
        var share = held ?? Share(app: desk.app, database: database, secret: freshSecret(), role: role, accessMs: accessMs)
        (share.role, share.accessMs, share.on) = (role, accessMs, true)
        do {
            _ = try desk.db.grants(database: database)
            _ = try desk.db.shareLink(database: database)
        } catch {
            throw PeopleError.notOwner(error.localizedDescription)
        }
        try prepare(&share, free: Self.first)
        try desk.write(shareNote(database), share)
        return ShareCode(owner: desk.key, database: database, secret: share.secret).text(page: page)
    }

    func stop(_ database: String) throws {
        guard var share: Share = try desk.read(shareNote(database)) else { return }
        share.on = false
        try desk.write(shareNote(database), share)
    }

    func people(_ database: String?) throws -> [Person] {
        let found = try desk.all("person:", as: Note.self).filter { database == nil || $0.database == database }
        var grants: [String: (database: String, member: GrantMember)] = [:]
        for id in database.map({ [$0] }) ?? Set(found.map(\.database)) {
            for member in (try? desk.db.grants(database: id))?.members ?? [] {
                grants[personNote(id, member.signer)] = (id, member)
            }
        }
        var rows = found.map { person in
            let grant = grants.removeValue(forKey: personNote(person.database, person.key))?.member
            return Person(
                key: person.key, database: person.database, name: person.name, note: person.note,
                state: ["allowing": .allowed, "declining": .declined][person.state] ?? Person.State(rawValue: person.state) ?? .asking,
                role: grant?.role, until: grant.map { date($0.untilMs) }, askedAt: date(person.askedAt)
            )
        }
        // Someone who was given access some other way than through a link.
        for (id, member) in grants.values where member.signer != desk.key {
            rows.append(Person(
                key: member.signer, database: id, name: "", note: "", state: .allowed,
                role: member.role, until: date(member.untilMs), askedAt: date(0)
            ))
        }
        return rows.sorted { $0.askedAt > $1.askedAt }
    }

    /// Does anyone have access so short that it has to be renewed within minutes?
    func brisk() throws -> Bool {
        try desk.all("person:", as: Note.self).contains { $0.state == "allowed" && ($0.accessMs ?? Self.access) < Self.briskMs }
    }

    func asking() throws -> [Note] {
        try desk.all("person:", as: Note.self).filter { $0.state == "asking" && $0.app == desk.app }
    }

    /// The answer is saved first, so one that cannot be sent now goes with a later turn.
    func decide(_ database: String, _ key: String, _ state: String, role: String?) throws -> Note {
        guard var person: Note = try desk.read(personNote(database, key)) else { throw PeopleError.noRequest }
        person.state = state
        person.role = role ?? person.role
        try desk.write(personNote(database, key), person)
        return person
    }

    func remove(_ database: String, _ key: String) throws -> Date {
        let ended = try desk.db.removeMember(database: database, grantee: key)
        var person = try desk.read(personNote(database, key), as: Note.self)
            ?? Note(app: desk.app, database: database, key: key, name: "", note: "", askedAt: 0, state: "removed")
        person.state = "removed"
        try desk.write(personNote(database, key), person)
        return date(ended.untilMs)
    }

    /// One turn. `attempt` runs a piece of work and says whether it went well.
    func turn(_ attempt: (() throws -> Bool) -> Bool) throws {
        let sweep = now() - sweptAt > Self.sweepMs
        var well = true
        for share in try desk.all("share:", as: Share.self) where share.on && share.app == desk.app {
            well = attempt { try collect(share, sweep: sweep) } && well
        }
        if sweep, well { sweptAt = now() }
        for person in try desk.all("person:", as: Note.self) where person.app == desk.app {
            if person.state == "allowing" || person.state == "declining" { _ = attempt { try answer(person) } }
        }
    }

    /// Pay for the places the next requests will use.
    private func prepare(_ share: inout Share, free: Int = Owner.free, few: Int = .max) throws {
        var left = few
        let from = Place.epoch(at: now())
        let oldest = Place.epoch(at: now() - Self.kept)
        share.taken = share.taken.filter { UInt64($0.key)! >= oldest }
        share.paid = share.paid.filter { UInt64($0.key)! >= from }
        for epoch in from...from + Self.ahead {
            let want = min(Place.most, (share.taken["\(epoch)"] ?? 0) + free)
            var place = share.paid["\(epoch)"] ?? 0
            while place < want {
                if left == 0 { return }
                left -= 1
                do {
                    try desk.db.node.mailboxRegisterVoucher(
                        address: Place.address(share.secret, epoch, place),
                        voucher: Place.voucher(share.secret, epoch, place), endsAtMs: now() + dayMs - 60000
                    )
                } catch {
                    if error.noVouchers { return }
                    if error.says("paid", "payment") { throw PeopleError.needsPlan }
                    throw error
                }
                place += 1
                share.paid["\(epoch)"] = place
            }
        }
    }

    /// Take in the requests that arrived.
    private func collect(_ saved: Share, sweep: Bool) throws -> Bool {
        var share = saved
        defer { if share != saved { try? desk.write(shareNote(share.database), share) } }
        let current = Place.epoch(at: now())
        var came = false
        let first = sweep ? Place.epoch(at: now() - Self.kept) : current - 1
        for epoch in first...(sweep ? current + 1 : current) {
            for place in (share.taken["\(epoch)"] ?? 0)..<Place.most {
                guard let object = try desk.db.node.mailboxGet(address: Place.address(share.secret, epoch, place)) else { break }
                try take(share, object)
                share.taken["\(epoch)"] = place + 1
                came = true
            }
        }
        // The owner sees who asked first. The next turn pays for more places.
        if !came { try prepare(&share, few: Self.few) }
        return false
    }

    private func take(_ share: Share, _ object: Data) throws {
        // What does not open is not a request sealed for this owner.
        guard let opened = try? desk.db.node.mailboxOpen(app: desk.app, object: object),
              opened.purpose == AskPayload.purpose, opened.signer != desk.key,
              let ask = try? JSONDecoder().decode(AskPayload.self, from: Data(opened.payloadJson.utf8)),
              ask.database == share.database
        else { return }
        let known: Note? = try desk.read(personNote(share.database, opened.signer))
        if let known, known.slot == ask.slot { return }
        // A person the owner let in before, and who lost the answer, does not wait for the owner again.
        let inside = known?.state == "allowed" || known?.state == "allowing"
        try desk.write(personNote(share.database, opened.signer), Note(
            app: desk.app, database: share.database, key: opened.signer,
            role: inside ? known?.role : share.role, accessMs: share.accessMs,
            name: short(ask.name, 40), note: short(ask.note, 160), askedAt: now(),
            slot: ask.slot, state: inside ? "allowing" : "asking"
        ))
    }

    func answer(_ decided: Note) throws -> Bool {
        var person = decided
        let node = desk.db.node
        let ok = person.state == "allowing"
        var payload = AnswerPayload(database: person.database, ok: ok)
        if ok {
            payload.role = person.role ?? "write"
            _ = try node.grantRenewing(
                database: person.database, granteeNodeKey: person.key, role: payload.role!,
                periodMs: person.accessMs ?? Self.access, renewUntilMs: now() + Self.renew
            )
            payload.link = try node.shareLink(database: person.database)
        }
        let address = try node.contactAddress(contactNodeKey: person.key, slot: person.slot ?? 0)
        let object = try node.mailboxSeal(
            app: desk.app, purpose: AnswerPayload.purpose, payloadJson: Desk.json(payload),
            recipientNodeKey: person.key, address: address
        )
        do {
            try node.mailboxPut(object: object)
        } catch {
            guard error.says("already_exists") else { throw error } // an earlier try got this far
        }
        person.state = ok ? "allowed" : "declined"
        try desk.write(personNote(person.database, person.key), person)
        return true
    }
}

func date(_ ms: UInt64) -> Date { Date(timeIntervalSince1970: Double(ms) / 1000) }
