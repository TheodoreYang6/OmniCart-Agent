// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "OmniCart",
    platforms: [.iOS(.v17), .macOS(.v14)],
    products: [.executable(name: "OmniCartApp", targets: ["OmniCartApp"])],
    targets: [
        .target(name: "OmniCartCore"),
        .executableTarget(name: "OmniCartApp", dependencies: ["OmniCartCore"], resources: [.copy("Brand")]),
        .executableTarget(name: "OmniCartChecks", dependencies: ["OmniCartCore"], path: "Checks")
    ]
)
