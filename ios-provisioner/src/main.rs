//! Local-only Apple provisioning client. No app signing or installation.
use isideload::{
    anisette::remote_v3::RemoteV3AnisetteProvider,
    auth::apple_account::{AppleAccount, TwoFactorCallbackParams, TwoFactorCallbackResponse},
    dev::{app_ids::AppIdsApi, certificates::{CertificatesApi, DevelopmentCertificate},
        developer_session::DeveloperSession, device_type::DeveloperDeviceType, devices::DevicesApi,
        teams::TeamsApi},
    util::{keyring_storage::KeyringStorage, storage::SideloadingStorage},
};
use std::{fs, io::{self, Write, IsTerminal}, path::Path, sync::atomic::{AtomicBool, Ordering}};
use sha2::{Digest, Sha256};
use x509_cert::{Certificate, der::{Decode, Encode}};

const MACHINE: &str = "Harness FIFA Provisioner";
const TEAM: &str = "5Y369ZA474";
const BUNDLE: &str = "store.ipa.ios.fifaworld.5Y369ZA474";
type R<T> = Result<T, String>;
fn matching(certs: &[DevelopmentCertificate], public_der: &[u8]) -> R<Option<Vec<u8>>> {
    for c in certs {
        if let Some(raw) = &c.cert_content {
            let cert = Certificate::from_der(raw.as_ref()).map_err(|_| "Certificate parse failed")?;
            let pub_der = cert.tbs_certificate.subject_public_key_info.to_der()
                .map_err(|_| "Public key parse failed")?;
            if pub_der == public_der {
                return Ok(Some(raw.as_ref().to_vec()));
            }
        }
    }
    Ok(None)
}
static CODE_USED: AtomicBool = AtomicBool::new(false);
async fn code(_: TwoFactorCallbackParams) -> Result<TwoFactorCallbackResponse, rootcause::Report> {
    if CODE_USED.swap(true, Ordering::SeqCst) {
        return Err(rootcause::report!("2FA retry refused"));
    }
    let c = rpassword::prompt_password("Apple verification code: ")
        .map_err(|_| rootcause::report!("No local verification code"))?;
    if c.len() != 6 || !c.bytes().all(|b| b.is_ascii_digit()) {
        return Err(rootcause::report!("Invalid verification code"));
    }
    Ok(TwoFactorCallbackResponse::SubmitCode(c))
}
// Never display a Report, attachment, server message, URL, or credential.
// The pinned isideload library exposes these typed error contexts.
fn login_failure(report: rootcause::Report) -> String {
    let mut stage = "unknown";
    let mut rate_limited = false;
    let mut detail = "unspecified";
    let mut apple_code = None;
    let mut http_status = None;
    let mut transport = "unspecified";
    for cause in report.iter_reports() {
        if let Some(err) = cause.downcast_current_context::<reqwest::Error>() {
            if let Some(status) = err.status() { http_status = Some(status.as_u16()); }
            else if err.is_timeout() { transport = "timeout"; }
            else if err.is_connect() { transport = "connect"; }
            else if err.is_decode() { transport = "decode"; }
            else if err.is_request() { transport = "request"; }
        }
        if let Some(isideload::SideloadError::AuthWithMessage(code, _)) =
            cause.downcast_current_context::<isideload::SideloadError>()
        {
            apple_code = Some(*code);
        }
        let context = cause.downcast_current_context::<&'static str>().copied()
            .or_else(|| cause.downcast_current_context::<String>().map(String::as_str));
        match context {
            Some("Received 429 Too Many Requests, no retries left") => rate_limited = true,
            Some("Failed to request /v3/client_info from anisette server") => detail = "client_info_transport",
            Some("anisette server returned an error for /v3/client_info") => detail = "client_info_http",
            Some("Failed to parse /v3/client_info response") => detail = "client_info_schema",
            Some("Timed out connecting to provisioning socket. Try a different anisette server.") => detail = "websocket_connect",
            Some("Provisioning socket closed unexpectedly") => detail = "websocket_closed",
            Some("Failed to send start provisioning request") => detail = "apple_provision_start",
            Some("Failed to send end provisioning request") => detail = "apple_provision_end",
            Some("Start provisioning response missing spim") => detail = "apple_provision_start_response",
            Some("End provisioning response missing ptm" | "End provisioning response missing tk") => detail = "apple_provision_end_response",
            Some("Anisette provisioning failed: start provisioning error") => detail = "provider_start",
            Some("Anisette provisioning failed: end provisioning error") => detail = "provider_end",
            Some("Anisette provisioning failed: invalid identifier") => detail = "provider_identifier",
            Some("Anisette provisioning timed out") => {stage = "anisette"; detail = "provider_timeout";},
            Some("Max anisette provisioning attempts reached") => detail = "provider_provisioning_exhausted",
            Some("Failed to get anisette headers") => {stage = "anisette"; detail = "provider_headers";},
            Some("Failed to get anisette client info" | "Failed to get anisette data for login" |
                 "Failed to get anisette data for 2FA" |
                 "Failed to provision" | "Failed to connect to provisioning socket" |
                 "Anisette resync failed") => stage = "anisette",
            Some("Failed to fetch URL Bag" | "Failed to parse URL Bag plist") => stage = "url_bag",
            Some("GrandSlam error during initial login request" | "Failed to send initial login request") => stage = "srp_initial",
            Some("GrandSlam error during proof login request" | "Failed to send proof login request") => stage = "srp_proof",
            Some("Failed to complete trusted device 2FA" | "Failed to complete SMS 2FA" |
                 "Failed to verify trusted device 2FA" | "Trusted device 2FA rejected" |
                 "2FA retry refused" | "Invalid verification code" | "No local verification code") => stage = "two_factor",
            _ => {}
        }
    }
    if rate_limited || http_status == Some(429) {
        return "Apple authentication rate limited (HTTP 429); stop until server permits; no automatic retry".into();
    }
    let code = apple_code.map(|v| format!("Apple error code={v}")).unwrap_or_else(|| "no typed Apple error code".into());
    let http = http_status.map(|v| format!("HTTP {v}")).unwrap_or_else(|| format!("transport={transport}"));
    format!("Apple authentication failed; stage={stage}; detail={detail}; {http}; {code}; no automatic retry")
}

#[tokio::main]
async fn main() {
    if let Err(e) = run().await { eprintln!("Provisioning stopped: {e}"); std::process::exit(1); }
}
async fn run() -> R<()> {
    let args: Vec<_> = std::env::args().collect();
    if args.len() != 6 { return Err("Usage: harness-ios-provisioner <private-stage> <registered-udid> <approved-https-anisette-url> <account-label> <renew|login>".into()); }
    let mode = args[5].as_str();
    if !matches!(mode, "renew" | "login") || (mode == "login" && !io::stdin().is_terminal()) { return Err("Explicit local login or session-only renewal required".into()); }
    let dir = Path::new(&args[1]);
    let udid = &args[2];
    let url = &args[3];
    if !url.starts_with("https://") || url.contains('@') || url.contains('?') || url.contains('#') {
        return Err("Explicit trusted HTTPS anisette service required".into());
    }
    if !(24..=40).contains(&udid.len()) || !udid.bytes().all(|b| b.is_ascii_hexdigit() || b == b'-') {
        return Err("Invalid device identifier".into());
    }
    let csr = fs::read_to_string(dir.join("request.csr")).map_err(|_| "Missing CSR")?;
    let public = fs::read(dir.join("public.der")).map_err(|_| "Missing public key")?;
    for name in ["cert.der", "profile.mobileprovision"] {
        if dir.join(name).exists() { return Err("Output already exists".into()); }
    }
    rustls::crypto::ring::default_provider().install_default().map_err(|_| "TLS provider setup failed")?;
    // No debug logger, no passwords in args, no default public anisette endpoint.
    let email = args[4].trim();
    if email.is_empty() || !email.contains('@') || email.len() > 254 {
        return Err("Invalid local account label".into());
    }
    let scope = hex::encode(Sha256::digest(format!("{email}\0{url}\0{TEAM}").as_bytes()));
    let storage = KeyringStorage::new("harness-ios-session".to_string());
    let anisette = RemoteV3AnisetteProvider::new(url, Box::new(KeyringStorage::new(format!("harness-ios-anisette-{scope}"))), "harness-fifa".to_string())
        .map_err(|_| "Anisette setup failed")?;
    let builder = AppleAccount::builder(email).anisette_provider(anisette).err_429_retries(Some(0));
    let mut account = if mode == "login" {
        // Use the exact same account/provider instance for preflight and login.
        // No password prompt, SRP request, or 2FA until real headers exist.
        let mut account = builder.build().await.map_err(login_failure)?;
        account.anisette_generator.get_anisette_data(account.grandslam_client.clone())
            .await.map_err(login_failure)?;
        println!("Anisette preflight passed (verified headers; values not printed).");
        let password = rpassword::prompt_password("Apple ID password: ").map_err(|_| "Password prompt failed")?;
        account.login(&password, code).await.map_err(login_failure)?;
        account
    } else {
        let saved = storage.retrieve_data(&scope).map_err(|_| "OS keyring unavailable")?
            .ok_or("No cached session; explicit local login required")?;
        if saved.len() > 131072 { return Err("Invalid cached session".into()); }
        let mut account = builder.build().await.map_err(|_| "Session initialization failed")?;
        account.spd = Some(plist::from_bytes(&saved).map_err(|_| "Invalid cached session")?);
        account
    };
    // Session renewal never falls back to password login; failure stops here.
    let mut dev = DeveloperSession::from_account(&mut account).await
        .map_err(|_| "Developer session rejected; explicit local login may be required")?;
    let team = dev.list_teams().await.map_err(|_| "Team lookup failed")?.into_iter()
        .find(|t| t.team_id == TEAM).ok_or("Existing FIFA signing team not found")?;
    let apps = dev.list_app_ids(&team, DeveloperDeviceType::Ios).await.map_err(|_| "App ID lookup failed")?;
    let app = apps.app_ids.into_iter().find(|a| a.identifier == BUNDLE)
        .ok_or("Existing FIFA App ID not found; no new App ID created")?;
    let devices = dev.list_devices(&team, DeveloperDeviceType::Ios).await.map_err(|_| "Device lookup failed")?;
    if !devices.iter().any(|d| d.device_number.eq_ignore_ascii_case(udid)) {
        return Err("Device not registered; no automatic registration".into());
    }
    let certs = dev.list_ios_certs(&team).await.map_err(|_| "Certificate lookup failed")?;
    let cert = match matching(&certs, &public)? {
        Some(raw) => raw,
        None => {
            if mode != "login" { return Err("No matching certificate; explicit local issuance required".into()); }
            print!("Issue one new development certificate? [yes/no]: ");
            io::stdout().flush().map_err(|_| "Prompt failed")?;
            let mut answer = String::new(); io::stdin().read_line(&mut answer).map_err(|_| "Prompt failed")?;
            if answer.trim() != "yes" { return Err("Certificate creation declined".into()); }
            // Never revoke or retry; Apple enforces account certificate quotas.
            dev.submit_development_csr(&team, csr, MACHINE.to_string(), DeveloperDeviceType::Ios)
                .await.map_err(|_| "CSR rejected; existing certificates untouched")?;
            matching(&dev.list_ios_certs(&team).await.map_err(|_| "Certificate lookup failed")?, &public)?
                .ok_or("Issued certificate not found for exact local key")?
        }
    };
    let profile = dev.download_team_provisioning_profile(&team, &app, DeveloperDeviceType::Ios)
        .await.map_err(|_| "Profile download failed")?;
    let mut saved = Vec::new();
    let spd = account.spd.as_ref().ok_or("Apple session missing")?;
    let mut minimal = plist::Dictionary::new();
    for field in ["adsid", "GsIdmsToken", "sk", "c"] {
        minimal.insert(field.to_string(), spd.get(field).ok_or("Incomplete Apple session")?.clone());
    }
    plist::to_writer_binary(&mut saved, &minimal).map_err(|_| "Session encoding failed")?;
    storage.store_data(&scope, &saved).map_err(|_| "OS keyring storage failed; refusing plaintext fallback")?;
    fs::write(dir.join("cert.der"), cert).map_err(|_| "Certificate output failed")?;
    fs::write(dir.join("profile.mobileprovision"), profile.encoded_profile.as_ref()).map_err(|_| "Profile output failed")?;
    println!("Provisioning received. Local cryptographic validation is required before zsign.");
    Ok(())
}

#[cfg(test)]
mod auth_diagnostic_tests {
    use super::*;
    #[test]
    fn typed_apple_code_does_not_disclose_server_message() {
        let report = rootcause::report!(isideload::SideloadError::AuthWithMessage(-21669, "PRIVATE RESPONSE".into()));
        let result = login_failure(report.into());
        assert!(result.contains("Apple error code=-21669"), "{result}");
        assert!(!result.contains("PRIVATE RESPONSE"));
    }
    #[tokio::test]
    async fn http_status_report_excludes_url_and_body() {
        let _ = rustls::crypto::ring::default_provider().install_default();
        let listener = std::net::TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let addr = listener.local_addr().unwrap();
        let worker = std::thread::spawn(move || {
            use std::io::{Read, Write};
            let (mut stream, _) = listener.accept().unwrap();
            stream.set_read_timeout(Some(std::time::Duration::from_secs(5))).unwrap();
            let mut buffer = [0; 4096];
            let _ = stream.read(&mut buffer);
            stream.write_all(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 12\r\nConnection: close\r\n\r\nPRIVATE BODY").unwrap();
        });
        let response = reqwest::Client::builder().no_proxy().timeout(std::time::Duration::from_secs(5)).build().unwrap()
            .get(format!("http://{addr}/PRIVATE_PATH")).send().await.unwrap();
        let err = response.error_for_status().unwrap_err();
        worker.join().unwrap();
        let result = login_failure(rootcause::report!(err));
        assert!(result.contains("HTTP 401"), "{result}");
        assert!(!result.contains("PRIVATE"));
    }
    #[test]
    fn rate_limit_stops() {
        let result = login_failure(rootcause::report!("Received 429 Too Many Requests, no retries left"));
        assert!(result.contains("HTTP 429"), "{result}");
    }
    #[test]
    fn stage_is_allowlisted() {
        let result = login_failure(rootcause::report!("Failed to get anisette data for login"));
        assert!(result.contains("stage=anisette"), "{result}");
        let result = login_failure(rootcause::report!("PRIVATE RESPONSE"));
        assert!(!result.contains("PRIVATE RESPONSE"));
        assert!(result.contains("stage=unknown"));
    }
}
