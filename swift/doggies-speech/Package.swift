// swift-tools-version: 6.2
import PackageDescription

let package = Package(
    name: "doggies-speech",
    platforms: [.macOS(.v26)],
    targets: [
        .executableTarget(
            name: "doggies-speech",
            path: "Sources"
        ),
    ]
)
