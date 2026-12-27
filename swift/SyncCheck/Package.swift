// swift-tools-version: 5.9
import PackageDescription

/// The live check of the library: people who share a database through one link. It is a
/// package of its own so that an app that uses the library does not see it.
let package = Package(
    name: "SyncCheck",
    platforms: [.macOS(.v14)],
    dependencies: [.package(name: "LastDBPeople", path: "../..")],
    targets: [
        .executableTarget(
            name: "SyncCheck",
            dependencies: [.product(name: "LastDBPeople", package: "LastDBPeople")]
        )
    ]
)
