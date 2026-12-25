//! Tells tests/spec.rs whether the protocol spec is there. The public
//! repository does not include it, and the tests that read it are then
//! reported as ignored instead of failing.

fn main() {
    println!("cargo:rustc-check-cfg=cfg(has_protocol_spec)");
    println!("cargo:rerun-if-changed=build.rs");
    let manifest = std::path::PathBuf::from(std::env::var("CARGO_MANIFEST_DIR").unwrap());
    if manifest.ancestors().any(|d| d.join("protocol/freefall-protocol.v1.json").is_file()) {
        println!("cargo:rustc-cfg=has_protocol_spec");
    }
}
