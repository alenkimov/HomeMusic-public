fn main() {
    println!("cargo:rerun-if-env-changed=HM_DEFAULT_SERVER_URL");
    println!("cargo:rerun-if-env-changed=HM_VERSION_NAME");
    println!("cargo:rerun-if-env-changed=HM_VERSION_CODE");
    tauri_build::build()
}
