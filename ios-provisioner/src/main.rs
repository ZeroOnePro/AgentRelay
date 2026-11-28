//! Local-only Apple provisioning client. No app signing or installation.
use isideload::{
    anisette::remote_v3::RemoteV3AnisetteProvider,
    auth::apple_account::{AppleAccount, TwoFactorCallbackParams, TwoFactorCallbackResponse},
    dev::{app_ids::AppIdsApi, certificates::{CertificatesApi, DevelopmentCertificate},
        developer_session::DeveloperSession, device_type::DeveloperDeviceType, devices::DevicesApi,
        teams::TeamsApi},
    util::keyring_storage::KeyringStorage,
};
use std::{fs, io::{self, Write, IsTerminal}, path::Path, sync::atomic::{AtomicBool, Ordering}};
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
#[tokio::main]
async fn main() {
    if let Err(e) = run().await { eprintln!("Provisioning stopped: {e}"); std::process::exit(1); }
}
async fn run() -> R<()> {
    if !io::stdin().is_terminal() { return Err("Local interactive session required".into()); }
    let args: Vec<_> = std::env::args().collect();
    if args.len() != 4 { return Err("Usage: harness-ios-provisioner <private-stage> <registered-udid> <approved-https-anisette-url>".into()); }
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
    print!("Apple ID: "); io::stdout().flush().map_err(|_| "Prompt failed")?;
    let mut email = String::new();
    io::stdin().read_line(&mut email).map_err(|_| "Prompt failed")?;
    let password = rpassword::prompt_password("Apple ID password: ").map_err(|_| "Password prompt failed")?;
    let anisette = RemoteV3AnisetteProvider::new(url, Box::new(KeyringStorage::new("harness-ios-anisette".to_string())), "harness-fifa".to_string())
        .map_err(|_| "Anisette setup failed")?;
    let mut account = AppleAccount::builder(email.trim())
        .anisette_provider(anisette).err_429_retries(Some(0))
        .login(&password, code).await.map_err(|_| "Apple authentication failed; no automatic retry")?;
    drop(password);
    let mut dev = DeveloperSession::from_account(&mut account).await.map_err(|_| "Developer session failed")?;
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
    fs::write(dir.join("cert.der"), cert).map_err(|_| "Certificate output failed")?;
    fs::write(dir.join("profile.mobileprovision"), profile.encoded_profile.as_ref()).map_err(|_| "Profile output failed")?;
    println!("Provisioning received. Local cryptographic validation is required before zsign.");
    Ok(())
}
