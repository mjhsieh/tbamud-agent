// swift-tools-version: 6.2
import PackageDescription

let package = Package(
    name: "MudAgent",
    platforms: [
        .macOS(.v26)
    ],
    targets: [
        .executableTarget(
            name: "MudAgent"
        )
    ]
)
