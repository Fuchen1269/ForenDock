#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
use forendock_bridge::{Bridge, Result};
use serde_json::Value;
use tauri::{ipc::Response, State};

async fn blocking<T: Send + 'static>(
    state: State<'_, Bridge>,
    request: Value,
    call: fn(&Bridge, &Value) -> Result<T>,
) -> Result<T> {
    let bridge = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || call(&bridge, &request))
        .await
        .map_err(|_| "桌面任务中断".to_string())?
}

#[tauri::command]
async fn rpc(state: State<'_, Bridge>, request: Value) -> Result<Value> {
    blocking(state, request, Bridge::control).await
}

#[tauri::command]
async fn window(state: State<'_, Bridge>, request: Value) -> Result<Response> {
    blocking(state, request, Bridge::read_window)
        .await
        .map(Response::new)
}

#[tauri::command]
async fn image(state: State<'_, Bridge>, request: Value) -> Result<Response> {
    let (_, bytes) = blocking(state, request, Bridge::image).await?;
    Ok(Response::new(bytes))
}

#[tauri::command]
async fn locate(state: State<'_, Bridge>, request: Value) -> Result<Value> {
    blocking(state, request, Bridge::locate).await
}

#[tauri::command]
async fn table(state: State<'_, Bridge>, request: Value) -> Result<Value> {
    blocking(state, request, Bridge::table).await
}

fn main() {
    let root = std::env::var_os("FDOCK_WORKSPACE").unwrap_or_else(|| "workspace".into());
    let bridge = Bridge::new(root).expect("请通过启动器指定本地工作区");
    tauri::Builder::default()
        .manage(bridge)
        .invoke_handler(tauri::generate_handler![rpc, window, image, table, locate])
        .run(tauri::generate_context!())
        .expect("无法初始化本机窗口");
}
