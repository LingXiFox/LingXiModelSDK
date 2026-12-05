// swift-tools-version:6.0
import PackageDescription

let package = Package(
    name: "Consumer",
    platforms: [.macOS(.v13)],
    dependencies: [
        .package(path: "REPO")
    ],
    targets: [
        .executableTarget(
            name: "Consumer",
            dependencies: [
                .product(name: "LingXiModelSDK", package: "LingXiModelSDK"),
                .product(name: "LingXiProviderRegistry", package: "LingXiModelSDK"),
                .product(name: "LingXiNativeProvider", package: "LingXiModelSDK"),
                .product(name: "LingXiUnifiedProvider", package: "LingXiModelSDK"),
            ]
        )
    ]
)
