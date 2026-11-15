//! 桌面退出协调：私有会话只在本进程与侧车环境，保存确认前不终止侧车。
use crate::desktop_close_state::{CloseState, Phase};
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::sync::Mutex;
use std::time::Duration;
use tauri::{Emitter, Manager};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons};

#[derive(Default)]
pub struct Coordinator {
    pub state: CloseState,
    prepared: Option<(u64, String)>,
    native_open: bool,
}
pub struct DesktopClose(pub Mutex<Coordinator>);
pub struct BackendSession(pub Mutex<Option<String>>);

pub fn new_session_key() -> Result<String, String> {
    let mut bytes = [0u8; 32];
    #[cfg(windows)]
    {
        #[link(name = "bcrypt")]
        extern "system" { fn BCryptGenRandom(handle: *mut std::ffi::c_void, bytes: *mut u8, length: u32, flags: u32) -> i32; }
        // 使用系统加密随机源，不用时间戳或进程号作为会话凭据。
        let code = unsafe { BCryptGenRandom(std::ptr::null_mut(), bytes.as_mut_ptr(), bytes.len() as u32, 2) };
        if code < 0 { return Err("无法创建桌面私有会话，未启动侧车".into()); }
    }
    #[cfg(not(windows))]
    std::fs::File::open("/dev/urandom").and_then(|mut file| file.read_exact(&mut bytes))
        .map_err(|_| "无法创建桌面私有会话，未启动侧车".to_string())?;
    Ok(bytes.iter().map(|byte| format!("{byte:02x}")).collect())
}
pub fn session(app: &tauri::AppHandle) -> Result<Option<String>, String> {
    app.state::<BackendSession>().0.lock().map(|value| value.clone()).map_err(|_| "侧车会话状态不可读取".into())
}
pub fn set_session(app: &tauri::AppHandle, value: String) {
    if let Ok(mut stored) = app.state::<BackendSession>().0.lock() { *stored = Some(value); }
}
pub fn clear_session(app: &tauri::AppHandle, expected: &str) {
    if let Ok(mut stored) = app.state::<BackendSession>().0.lock() {
        if stored.as_deref() == Some(expected) { *stored = None; }
    }
}
fn allowed(app: &tauri::AppHandle) -> bool {
    app.state::<DesktopClose>().0.lock().map(|state| state.state.allowed()).unwrap_or(false)
}
pub fn can_exit(app: &tauri::AppHandle) -> bool { allowed(app) }
pub fn restart_after_save(app: &tauri::AppHandle) -> bool {
    app.state::<DesktopClose>().0.lock().map(|state| state.state.restart_after_save()).unwrap_or(false)
}

fn gate_rpc(app: &tauri::AppHandle, action: &str, attempt: u64) -> Result<Option<String>, String> {
    let key = match session(app)? {
        Some(key) => key,
        None if action == "cancel" => return Ok(None),
        None => return Err("后端尚未就绪，请检查服务状态。".into()),
    };
    let port = crate::backend_port();
    let address: SocketAddr = format!("127.0.0.1:{port}").parse().map_err(|_| "后端地址无效")?;
    let mut stream = TcpStream::connect_timeout(&address, Duration::from_secs(2)).map_err(|_| "后端连接失败，请重试。")?;
    stream.set_read_timeout(Some(Duration::from_secs(2))).map_err(|_| "无法限制退出协调读取时间")?;
    stream.set_write_timeout(Some(Duration::from_secs(2))).map_err(|_| "无法限制退出协调写入时间")?;
    let body = serde_json::json!({ "action": action, "attempt": attempt }).to_string();
    let request = format!("POST /api/desktop/exit_gate HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nX-BiliNote-Desktop-Session: {key}\r\nConnection: close\r\n\r\n{body}", body.len());
    stream.write_all(request.as_bytes()).map_err(|_| "退出协调请求未送达")?;
    let mut response = String::new();
    stream.take(8192).read_to_string(&mut response).map_err(|_| "退出协调响应未完成")?;
    let (head, text) = response.split_once("\r\n\r\n").ok_or("退出协调响应无效")?;
    if !head.starts_with("HTTP/1.1 200") && !head.starts_with("HTTP/1.0 200") { return Err("退出准备失败，请重试或返回应用。".into()); }
    let result: serde_json::Value = serde_json::from_str(text).map_err(|_| "退出协调响应不可解析")?;
    if result["code"] != 0 || result["data"]["attempt"].as_u64() != Some(attempt) || result["data"]["preparing"].as_bool() != Some(action == "prepare") {
        return Err("退出准备待确认，请重试。".into());
    }
    if session(app)?.as_deref() != Some(&key) { return Err("协调期间后端已换代，请重新核对退出".into()); }
    Ok(Some(key))
}

fn start_attempt(app: &tauri::AppHandle, attempt: u64) {
    let _ = app.emit("desktop-close-requested", attempt);
    let handle = app.clone();
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_secs(10));
        let acquired = handle.state::<DesktopClose>().0.lock().map(|mut value| value.state.native_prompt(attempt)).unwrap_or(false);
        if acquired { show_native_confirmation(&handle, attempt); }
    });
}
pub fn request_close(app: &tauri::AppHandle) {
    let (new, existing) = match app.state::<DesktopClose>().0.lock() {
        Ok(mut value) => (value.state.request(), match value.state.phase { Phase::NativePrompt(id) if !value.native_open => Some(id), _ => None }),
        Err(_) => return,
    };
    if let Some(attempt) = new { start_attempt(app, attempt); }
    else if let Some(attempt) = existing { show_native_confirmation(app, attempt); }
}
pub fn request_restart(app: &tauri::AppHandle) -> Result<(), String> {
    let attempt = app.state::<DesktopClose>().0.lock().map_err(|_| "保存状态不可读取")?
        .state.request_restart().ok_or("正在保存或处理退出，请完成当前操作")?;
    start_attempt(app, attempt);
    Ok(())
}
fn cancel_attempt(app: &tauri::AppHandle, attempt: u64) -> Result<(), String> {
    if !app.state::<DesktopClose>().0.lock().map_err(|_| "退出状态不可读取")?.state.matches(attempt) { return Err("退出尝试已经失效".into()); }
    gate_rpc(app, "cancel", attempt)?;
    let changed = app.state::<DesktopClose>().0.lock().map_err(|_| "退出状态不可修改")?.state.cancel(attempt);
    if !changed { return Err("取消响应已过期，未覆盖新退出尝试".into()); }
    let _ = app.emit("desktop-close-cancelled", attempt);
    Ok(())
}
fn show_native_confirmation(app: &tauri::AppHandle, attempt: u64) {
    {
        let state = app.state::<DesktopClose>();
        let Ok(mut value) = state.0.lock() else { return; };
        if value.state.phase != Phase::NativePrompt(attempt) || value.native_open { return; }
        value.native_open = true;
    }
    let handle = app.clone();
    app.dialog().message("保存等待已超时。继续退出将放弃待保存的改动，并中断运行中的任务。")
        .title("尚未确认保存，是否退出？")
        .buttons(MessageDialogButtons::OkCancelCustom("放弃未保存并退出".into(), "取消退出".into()))
        .show(move |discard| {
            if let Ok(mut value) = handle.state::<DesktopClose>().0.lock() { value.native_open = false; }
            if discard {
                let changed = handle.state::<DesktopClose>().0.lock().map(|mut value| value.state.discard(attempt)).unwrap_or(false);
                if changed { crate::finish_accepted_exit(&handle); }
            } else {
                std::thread::spawn(move || {
                    if let Err(error) = cancel_attempt(&handle, attempt) {
                        handle.dialog().message(format!("取消退出失败：{error}。请检查服务连接后重试。"))
                            .title("退出协调未恢复").show(|_| {});
                    }
                });
            }
        });
}

#[tauri::command]
pub async fn desktop_prepare_close(app: tauri::AppHandle, attempt: u64) -> Result<(), String> {
    let handle = app.clone();
    tauri::async_runtime::spawn_blocking(move || {
        if !handle.state::<DesktopClose>().0.lock().map_err(|_| "退出状态不可读取")?.state.waiting(attempt) { return Err("退出尝试已失效".into()); }
        let key = gate_rpc(&handle, "prepare", attempt)?.ok_or("未确认侧车会话")?;
        let state = handle.state::<DesktopClose>();
        let mut value = state.0.lock().map_err(|_| "退出状态不可修改")?;
        if !value.state.waiting(attempt) { return Err("退出准备响应已过期".into()); }
        value.prepared = Some((attempt, key));
        Ok(())
    }).await.map_err(|_| "退出准备线程未完成".to_string())?
}
#[tauri::command]
pub fn desktop_close_failed(app: tauri::AppHandle, attempt: u64) -> Result<bool, String> {
    if cfg!(feature="project-desktop") || app.try_state::<crate::desktop_runtime::DesktopHandle>().is_some() {
        crate::project_diagnostics::push(&app,"backend","close_failed","operation_failed",None);
    }
    Ok(app.state::<DesktopClose>().0.lock().map_err(|_| "退出状态不可读取")?.state.front_prompt(attempt))
}
#[tauri::command]
pub async fn desktop_cancel_close(app: tauri::AppHandle, attempt: u64) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || cancel_attempt(&app, attempt)).await.map_err(|_| "退出取消线程未完成".to_string())?
}
#[tauri::command]
pub fn desktop_retry_close(app: tauri::AppHandle, attempt: u64) -> Result<(), String> {
    let new = app.state::<DesktopClose>().0.lock().map_err(|_| "退出状态不可读取")?.state.retry(attempt).ok_or("旧确认已失效")?;
    start_attempt(&app, new);
    Ok(())
}
#[tauri::command]
pub fn desktop_finish_close(app: tauri::AppHandle, attempt: u64, discard: bool) -> Result<bool, String> {
    if !discard { desktop_ready_rpc(&app, attempt)?; }
    let current_session = session(&app)?;
    let accepted = {
        let state = app.state::<DesktopClose>();
        let mut value = state.0.lock().map_err(|_| "退出状态不可修改")?;
        if !discard && value.prepared.as_ref().map(|(id, key)| *id == attempt && current_session.as_deref() == Some(key.as_str())) != Some(true) {
            return Err("服务连接已变化，保存结果待确认，请重试。".into());
        }
        if discard { value.state.discard(attempt) } else { value.state.saved(attempt) }
    };
    if accepted { crate::finish_accepted_exit(&app); }
    Ok(accepted)
}

fn desktop_ready_rpc(app: &tauri::AppHandle, attempt: u64) -> Result<(), String> {
    let key = session(app)?.ok_or("桌面会话未就绪")?;
    let port = crate::backend_port();
    let address: SocketAddr = format!("127.0.0.1:{port}").parse().unwrap();
    let mut stream = TcpStream::connect_timeout(&address, Duration::from_secs(2)).map_err(|_| "收尾核对未连接")?;
    stream.set_read_timeout(Some(Duration::from_secs(2))).map_err(|_| "收尾读取限时未设置")?;
    stream.set_write_timeout(Some(Duration::from_secs(2))).map_err(|_| "收尾写入限时未设置")?;
    let body = serde_json::json!({"attempt": attempt}).to_string();
    let request = format!("POST /api/project-data/close-ready HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nX-BiliNote-Desktop-Session: {key}\r\nConnection: close\r\n\r\n{body}", body.len());
    stream.write_all(request.as_bytes()).map_err(|_| "项目收尾请求未送达")?;
    let mut response = String::new();
    stream.take(8192).read_to_string(&mut response).map_err(|_| "项目收尾核对超时")?;
    let (head, body) = response.split_once("\r\n\r\n").ok_or("项目收尾响应无效")?;
    if !head.starts_with("HTTP/1.1 200") && !head.starts_with("HTTP/1.0 200") { return Err("Agent仍未确认收尾，项目窗口保留".into()); }
    let value: serde_json::Value = serde_json::from_str(body).map_err(|_| "项目收尾响应无效")?;
    if value["code"] != 0 || value["data"]["ready"] != true || value["data"]["attempt"].as_u64() != Some(attempt) { return Err("收尾核对未通过".into()); }
    Ok(())
}
