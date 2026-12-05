# Migrating from the Swift 0.1.x catalog package to 2.0

`0.1.x` was a Foundation-only Swift Package Manager library for the public model
catalog. `2.0.0-alpha.1` keeps that library and adds three more products beside
it. Nothing in the catalog API had to change for 2.0.

## What stays the same

- The `LingXiModelSDK` product, its module name and its public catalog API:
  `LingXiModelCatalog.load()`, `LingXiModelCatalog.decoded(from:)`,
  `model(provider:id:)`, `model(id:)`, `models(matching:)`, `search(_:limit:)`,
  `sortedProviders(featured:)` and the `ModelFilter` / `CatalogModel` types.
- Platform minimums for the catalog target: macOS 13, iOS 16, tvOS 16,
  watchOS 9.
- The catalog remains Foundation-only and needs no API key, no inference
  runtime and no Rust core.

## What changed

| | 0.1.x | 2.0.0-alpha.1 |
| --- | --- | --- |
| Products | `LingXiModelSDK` | `LingXiModelSDK`, `LingXiProviderRegistry`, `LingXiNativeProvider`, `LingXiUnifiedProvider` |
| Version requirement | `from: "0.1.0"` | `from: "2.0.0-alpha.1"` (prerelease) |
| Provider registry | — | 327 providers, declarative, no protocol inference from npm names |
| Inference | — | Native Provider (nine protocols) and Unified Provider (LMP) |
| Rust core | not needed | required only by `LingXiNativeProvider` and `LingXiUnifiedProvider` |

## Upgrade steps

1. Bump the package requirement and keep the existing dependency:

```swift
dependencies: [
    .package(url: "https://github.com/LingXiFox/LingXiModelSDK.git", from: "2.0.0-alpha.1")
]
```

Because `2.0.0-alpha.1` is a prerelease, SwiftPM will not resolve it from a
`from:` requirement unless you allow prereleases for that dependency:

```swift
.package(url: "https://github.com/LingXiFox/LingXiModelSDK.git",
         from: "2.0.0-alpha.1")
```

If resolution still picks 0.1.x, depend on the exact version
(`.exact("2.0.0-alpha.1")`) or on the `rewrite/2.0` branch until the first
stable tag exists.

2. Leave catalog call sites untouched. The catalog target did not change.

3. Only if you want inference, add the products you need:

```swift
.target(
    name: "MyApp",
    dependencies: [
        .product(name: "LingXiModelSDK", package: "LingXiModelSDK"),
        .product(name: "LingXiProviderRegistry", package: "LingXiModelSDK"),
        .product(name: "LingXiNativeProvider", package: "LingXiModelSDK"),
        .product(name: "LingXiUnifiedProvider", package: "LingXiModelSDK"),
    ]
)
```

4. If you added `LingXiNativeProvider` or `LingXiUnifiedProvider`, you must
   also supply the Rust core. Build it once and point the binding at it:

```sh
cargo build --release --manifest-path core/Cargo.toml
export LINGXI_CORE_LIB="$PWD/core/target/release/liblingxi_core.dylib"
```

Without that variable the binding searches the repository-relative
`core/target/{debug,release}` paths and then fails with an explicit
"unavailable" error; it never silently falls back.

## Behavioural notes

- Unknown catalog fields are preserved rather than dropped.
- Three-state semantics are unchanged: `null`/absent means unknown, `0` means
  free, `false` means unsupported.
- A catalog document with an unsupported `schemaVersion` is refused instead of
  being half-read.