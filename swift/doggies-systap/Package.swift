// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "doggies-systap",
    platforms: [.macOS(.v13)],
    targets: [
        .executableTarget(
            name: "doggies-systap",
            path: "Sources"
        ),
    ]
)
