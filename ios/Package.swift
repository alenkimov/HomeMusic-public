// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "HomeMusic",
    platforms: [
        .iOS(.v16),
    ],
    products: [
        .library(
            name: "HomeMusic",
            targets: ["HomeMusic"]
        ),
    ],
    targets: [
        .target(
            name: "HomeMusic",
            path: "Sources"
        ),
    ],
    swiftLanguageModes: [.v5]
)
