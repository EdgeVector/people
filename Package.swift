// swift-tools-version: 5.9
import PackageDescription

/// Social sharing for iPhone and Mac apps: one person shares a database with other people
/// through one link. It brings the LastDB SDK along, so an app adds this one package.
let package = Package(
    name: "LastDBPeople",
    platforms: [.iOS(.v17), .macOS(.v14)],
    products: [.library(name: "LastDBPeople", targets: ["LastDBPeople"])],
    dependencies: [.package(url: "https://github.com/EdgeVector/lastdb", .upToNextMinor(from: "0.1.18"))],
    targets: [
        .target(
            name: "LastDBPeople",
            dependencies: [.product(name: "LastDB", package: "lastdb")],
            path: "swift/Sources/LastDBPeople"
        )
    ]
)
