use rustls::crypto::ring;
use tokio_tungstenite::connect_async;

#[tokio::test]
async fn loopback_anisette_validates_https_and_wss() {
    ring::default_provider().install_default().unwrap();
    let response = reqwest::Client::builder().no_proxy().build().unwrap()
        .get("https://127.0.0.1:16969/v3/client_info")
        .send().await.unwrap().error_for_status().unwrap();
    let info: serde_json::Value = response.json().await.unwrap();
    assert!(info["client_info"].is_string());
    assert!(info["user_agent"].is_string());
    let (mut session, response) = connect_async("wss://127.0.0.1:16969/v3/provisioning_session").await.unwrap();
    assert_eq!(response.status().as_u16(), 101);
    session.close(None).await.unwrap();
}
