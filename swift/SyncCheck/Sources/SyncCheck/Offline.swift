import Foundation
import LastDBPeople

/// What Ana does without a network.
let writtenOffline = ["on-a-train": "one", "owner-2": "changed on a train"]
let droppedOffline = "owner-3"

/// Ana's app in a process of its own, whose relay is an address that nobody answers. One process
/// uses one relay on this machine, so the others cannot be in it.
@MainActor func writeElsewhere(as ana: Member, scratch: URL, database: String) async throws {
    let app = Process()
    app.executableURL = URL(fileURLWithPath: CommandLine.arguments[0])
    app.arguments = ["http://127.0.0.1:9", scratch.path, "offline", database]
    let input = Pipe()
    app.standardInput = input
    let ended = AsyncStream<Int32> { stream in
        app.terminationHandler = { stream.yield($0.terminationStatus); stream.finish() }
    }
    try app.run()
    try input.fileHandleForWriting.write(contentsOf: ana.seed() ?? Data())
    try input.fileHandleForWriting.close()
    for await status in ended where status != 0 { throw Failed("the app without a network stopped") }
}

/// The other side of ``writeElsewhere``.
@MainActor func writeOffline(relay: String, scratch: URL, database: String) async throws {
    let watch = Watch("writing without a network")
    defer { watch.done() }
    let ana = Member("Ana", in: scratch, seed: try FileHandle.standardInput.readToEnd())
    try await ana.open(relay)
    try await ana.put(database, writtenOffline)
    try await ana.drop(database, droppedOffline)
    try await ana.close()
}
