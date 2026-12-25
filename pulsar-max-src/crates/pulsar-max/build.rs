use std::env;
use std::path::PathBuf;

fn main() {
    let target_os = env::var("CARGO_CFG_TARGET_OS").unwrap_or_default();
    if target_os != "android" {
        return;
    }
    let manifest_dir = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap());
    let mww_dir = manifest_dir
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .join("third_party")
        .join("mww");
    println!("cargo:rerun-if-changed={}", mww_dir.join("libmww.a").display());
    println!("cargo:rustc-link-search=native={}", mww_dir.display());
    println!("cargo:rustc-link-lib=static=mww");
}
