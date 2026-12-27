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
            path: "Sources",
            linkerSettings: [
                .unsafeFlags([
                    "-Xlinker", "-platform_version",
                    "-Xlinker", "ios",
                    "-Xlinker", "16.0.0",
                    "-Xlinker", "26.0.0",
                ]),
            ]
        ),
    ],
    swiftLanguageModes: [.v5]
)
