import Foundation

/// The parts of a share link. The link names the owner's node, the database and a secret.
public struct ShareCode: Sendable, Equatable {
    public let owner: String
    public let database: String
    let secret: String

    init(owner: String, database: String, secret: String) {
        self.owner = owner
        self.database = database
        self.secret = secret
    }

    /// Reads the link from any text that has it. Nil when there is none.
    public init?(_ text: String) {
        let word = #/lastdb-people-v1\.([A-Za-z0-9_-]{128})(?![A-Za-z0-9_-])/#
        guard let found = text.firstMatch(of: word),
              let bytes = Data(base64Encoded: String(found.1).replacing("-", with: "+").replacing("_", with: "/")),
              bytes.count == 96
        else { return nil }
        let all = bytes.hex
        owner = String(all.prefix(64))
        database = String(all.dropFirst(64).prefix(64))
        secret = String(all.suffix(64))
    }

    /// The code by itself, or in the address of the app's page.
    func text(page: URL?) -> String {
        let all = Array((owner + database + secret).utf8)
        let bytes = Data(stride(from: 0, to: all.count, by: 2).map { UInt8(String(decoding: all[$0..<$0 + 2], as: UTF8.self), radix: 16)! })
        let code = "lastdb-people-v1." + bytes.base64EncodedString()
            .replacing("+", with: "-").replacing("/", with: "_").replacing("=", with: "")
        guard let page, var parts = URLComponents(url: page, resolvingAgainstBaseURL: true) else { return code }
        parts.fragment = "join=\(code)"
        return parts.string ?? code
    }
}
