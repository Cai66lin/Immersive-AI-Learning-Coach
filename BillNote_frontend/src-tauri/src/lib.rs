use tauri::{Manager, Emitter, State};
use tauri_plugin_shell::ShellExt;
use tauri_plugin_shell::process::{CommandChild, CommandEvent};
use std::env;
use std::collections::HashMap;
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::Path;
use std::sync::Mutex;
use std::time::{Duration, Instant, UNIX_EPOCH};
use serde::{Deserialize, Serialize};
mod startup_environment;
mod desktop_close_state;
mod desktop_close;
mod desktop_runtime;
mod project_diagnostics;
#[cfg(feature = "project-desktop")]
mod project_runtime;

// Sidecar 启动期内前端不该看到「加载中」无限转。
// 总等待上限 = 启动期 PyInstaller 解压 + uvicorn bind 时间的最坏估计，
// 实测 macOS / Windows 慢盘大概 5-20s，设 45s 留余量但不至于让用户绝望。
const BACKEND_STARTUP_TIMEOUT_SECS: u64 = 45;
const BACKEND_DEFAULT_PORT: u16 = if cfg!(feature = "project-desktop") { 8484 } else { 8483 };

fn backend_port() -> u16 {
    if cfg!(feature = "project-desktop") { return 8484; }
    env::var("BACKEND_PORT").ok().and_then(|value| value.parse().ok()).unwrap_or(BACKEND_DEFAULT_PORT)
}

// Sidecar 子进程句柄，用 Mutex 包裹方便 restart 时杀旧进程
struct SidecarHandle(Mutex<Option<CommandChild>>);

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_dialog::init())
        .setup(|app| {
            app.manage(desktop_close::DesktopClose(Mutex::new(desktop_close::Coordinator::default())));
            app.manage(desktop_close::BackendSession(Mutex::new(None)));
            if cfg!(debug_assertions) {
                app.handle().plugin(
                    tauri_plugin_log::Builder::default()
                        .level(log::LevelFilter::Info)
                        .build(),
                )?;
            }

            let exe_path = env::current_exe().expect("无法获取当前可执行文件路径");

            // 安装路径诊断：PyInstaller sidecar 在含非 ASCII / 空格的路径下经常炸（README 已警告但缺主动防御）
            // 命中时把诊断信息 emit 给前端，由顶端横幅展示，不阻断启动
            let diag = analyze_install_path(&exe_path);
            if diag.path_has_non_ascii || diag.path_has_space || !diag.parent_writable {
                let app_handle = app.handle().clone();
                // 等前端首屏挂载好 listener；setup 阶段 window 已存在但 React 还没 render
                // 用独立线程 + 标准 sleep，不引入 tokio 依赖
                std::thread::spawn(move || {
                    std::thread::sleep(std::time::Duration::from_millis(1500));
                    if let Some(window) = app_handle.get_webview_window("main") {
                        let _ = window.emit("backend-warning", &diag);
                    }
                });
            }

            // 媒体健康以后端异步验证为准，桌面启动不再重复同步启动 FFmpeg。

            // 启动 Sidecar 并把 child handle 存到 state，方便后续 restart_backend_sidecar 使用
            #[cfg(not(feature = "project-desktop"))]
            let runtime = desktop_runtime::DesktopRuntime::start(app.handle()).map_err(|e| {
                desktop_runtime::startup_error(&e);
                e
            })?;
            #[cfg(not(feature = "project-desktop"))]
            {
                app.manage(SidecarHandle(Mutex::new(None)));
                app.manage(desktop_runtime::DesktopHandle(Mutex::new(Some(runtime))));
                let config = app.config().app.windows.first().ok_or("应用窗口配置缺失")?;
                tauri::WebviewWindowBuilder::from_config(app.handle(), config)?
                    .data_directory(desktop_runtime::DesktopRuntime::webview_dir().map_err(std::io::Error::other)?)
                    .build()?;
                desktop_runtime::DesktopRuntime::watch(app.handle().clone());
            }
            #[cfg(feature = "project-desktop")]
            {
                let runtime = project_runtime::ProjectRuntime::start(app.handle()).map_err(std::io::Error::other)?;
                app.manage(SidecarHandle(Mutex::new(None)));
                app.manage(project_runtime::ProjectHandle(Mutex::new(Some(runtime))));
                let config = app.config().app.windows.first().ok_or("项目窗口配置缺失")?;
                tauri::WebviewWindowBuilder::from_config(app.handle(), config)?
                    .data_directory(project_runtime::webview_dir().map_err(std::io::Error::other)?)
                    .build()?;
                project_runtime::ProjectRuntime::watch(app.handle().clone());
            }

            // 启动 ready probe：异步轮询本地 BACKEND_PORT 是否在监听，
            // 解决前端 useCheckBackend 在 PyInstaller 解压期瞎猜后端起没起的问题。
            spawn_backend_ready_probe(app.handle().clone());

            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            get_system_env_vars,
            find_executable_path,
            run_command_with_env,
            test_ffmpeg_access,
            get_install_path_diagnostics,
            restart_backend_sidecar,
            save_markdown_export,
            save_markdown_batch,
            list_markdown_files,
            desktop_close::desktop_prepare_close,
            desktop_close::desktop_close_failed,
            desktop_close::desktop_cancel_close,
            desktop_close::desktop_retry_close,
            desktop_close::desktop_finish_close,
            project_diagnostics::project_diagnostic_snapshot
        ])
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                if !desktop_close::can_exit(window.app_handle()) {
                    api.prevent_close();
                    desktop_close::request_close(window.app_handle());
                }
            }
        })
        .build(tauri::generate_context!())
        .expect("error while building tauri application")
        // 用 build()+run() 拿到 RunEvent 流，关键诉求：app 退出前必须 kill 掉 PyInstaller
        // sidecar，否则它会变成持有 8483 端口的孤儿进程，下次启动 BiliNote 直接 bind 失败。
        // 之前漏掉这一步导致用户 PID 96739 那种「上次没关干净 → 这次起不来」的死循环。
        .run(|app_handle, event| {
            match event {
                // ExitRequested 在用户 Cmd-Q / 点关闭 / Dock 退出时触发，先于实际进程结束。
                // Exit 是兜底——任何走到 Tauri 主循环结束的路径都会经过它。
                tauri::RunEvent::ExitRequested { api, .. } => {
                    if !desktop_close::can_exit(app_handle) {
                        api.prevent_exit();
                        desktop_close::request_close(app_handle);
                    }
                }
                tauri::RunEvent::Exit => {
                    kill_backend_sidecar(app_handle);
                }
                _ => {}
            }
        });
}

/// 仅在保存或明确放弃已被接受后清理，覆盖不触发最终Exit回调的退出路径。
pub(crate) fn finish_accepted_exit(app_handle: &tauri::AppHandle) {
    if !desktop_close::can_exit(app_handle) { return; }
    kill_backend_sidecar(app_handle);
    if desktop_close::restart_after_save(app_handle) { app_handle.request_restart(); return; }
    app_handle.exit(0);
}

// 关闭期统一清理持有的后端句柄，take() 防止最终Exit兜底重复终止。
fn kill_backend_sidecar(app_handle: &tauri::AppHandle) {
    if let Some(state) = app_handle.try_state::<desktop_runtime::DesktopHandle>() {
        if let Ok(mut guard) = state.0.lock() {
            if let Some(mut runtime) = guard.take() { runtime.stop(app_handle); }
        }
    }
    #[cfg(feature = "project-desktop")]
    if let Some(state) = app_handle.try_state::<project_runtime::ProjectHandle>() {
        if let Ok(mut guard) = state.0.lock() {
            if let Some(mut runtime) = guard.take() { runtime.stop(app_handle); }
        }
    }
    if let Some(state) = app_handle.try_state::<SidecarHandle>() {
        if let Ok(mut guard) = state.0.lock() {
            if let Some(child) = guard.take() {
                eprintln!("[退出清理] 正在终止当前持有的后端侧车");
                if child.kill().is_err() {
                    eprintln!("[退出清理] 后端终止请求失败，尚未确认进程退出");
                }
            }
        } else {
            eprintln!("[退出清理] 后端句柄锁不可用，尚未确认清理");
        }
    }
}

// 获取额外的二进制路径
fn get_additional_binary_paths() -> Vec<String> {
    if cfg!(target_os = "windows") {
        vec![
            "C:\\ffmpeg\\bin".to_string(),
            "C:\\Program Files\\ffmpeg\\bin".to_string(),
            "C:\\Program Files (x86)\\ffmpeg\\bin".to_string(),
            "C:\\tools\\ffmpeg\\bin".to_string(),
            "C:\\ProgramData\\chocolatey\\bin".to_string(),
        ]
    } else if cfg!(target_os = "macos") {
        vec![
            "/usr/local/bin".to_string(),
            "/opt/homebrew/bin".to_string(),
            "/usr/bin".to_string(),
            "/bin".to_string(),
            "/opt/local/bin".to_string(), // MacPorts
        ]
    } else {
        vec![
            "/usr/local/bin".to_string(),
            "/usr/bin".to_string(),
            "/bin".to_string(),
            "/snap/bin".to_string(),
            "/opt/bin".to_string(),
            "/usr/local/sbin".to_string(),
        ]
    }
}

// Tauri 命令：获取系统环境变量
#[tauri::command]
fn get_system_env_vars() -> HashMap<String, String> {
    env::vars().collect()
}

// Tauri 命令：查找可执行文件路径
#[tauri::command]
fn find_executable_path(executable_name: String) -> Option<String> {
    use std::process::Command;

    // 首先尝试直接执行
    if Command::new(&executable_name).arg("--version").output().is_ok() {
        return Some(executable_name);
    }

    // 使用 which/where 命令查找
    let which_cmd = if cfg!(target_os = "windows") { "where" } else { "which" };

    if let Ok(output) = Command::new(which_cmd).arg(&executable_name).output() {
        if output.status.success() {
            let path = String::from_utf8_lossy(&output.stdout).trim().to_string();
            if !path.is_empty() {
                return Some(path);
            }
        }
    }

    // 在常见路径中搜索
    let common_paths = get_additional_binary_paths();
    for base_path in common_paths {
        let executable_path = if cfg!(target_os = "windows") {
            format!("{}\\{}.exe", base_path, executable_name)
        } else {
            format!("{}/{}", base_path, executable_name)
        };

        if std::path::Path::new(&executable_path).exists() {
            return Some(executable_path);
        }
    }

    None
}

// Tauri 命令：使用完整环境变量运行命令
#[tauri::command]
async fn run_command_with_env(
    program: String,
    args: Vec<String>
) -> Result<String, String> {
    use std::process::Command;

    let mut cmd = Command::new(&program);
    cmd.args(&args);

    // 其他变量原生继承；规范 Path 只覆盖一次。
    let additional_paths = get_additional_binary_paths();
    let enhanced_path = startup_environment::inherited_path(&additional_paths)?;
    cmd.env("PATH", enhanced_path);

    match cmd.output() {
        Ok(output) => {
            if output.status.success() {
                Ok(String::from_utf8_lossy(&output.stdout).to_string())
            } else {
                Err(String::from_utf8_lossy(&output.stderr).to_string())
            }
        }
        Err(e) => Err(format!("无法执行 {}：{}", program, e))
    }
}

// Tauri 命令：测试 ffmpeg 访问
#[tauri::command]
async fn test_ffmpeg_access() -> Result<String, String> {
    run_command_with_env("ffmpeg".to_string(), vec!["-version".to_string()]).await
}

// 启动后端 Sidecar：负责装环境变量、spawn、挂 stdout/stderr/terminated 监听并 emit 给前端。
// 第一次启动 + restart_backend_sidecar 都走这里，保持单一启动路径。
fn spawn_backend_sidecar(app_handle: &tauri::AppHandle) -> Result<CommandChild, String> {
    let exe_path = env::current_exe().map_err(|e| format!("无法获取可执行文件路径: {}", e))?;
    let sidecar_dir = exe_path
        .parent()
        .ok_or("无法获取可执行文件父目录")?
        .to_path_buf();

    // 不复制大小写别名映射，其他环境正常继承，Path 只设置一次。
    let additional_paths = get_additional_binary_paths();

    let sidecar_command = app_handle
        .shell()
        .sidecar("BiliNoteBackend")
        .map_err(|e| format!("找不到 BiliNoteBackend sidecar: {}", e))?;
    let sidecar_command = startup_environment::configure_sidecar(sidecar_command, &additional_paths)?;
    let session_key = desktop_close::new_session_key()?;

    let (mut rx, child) = sidecar_command
        .env("BILINOTE_DESKTOP_SESSION", &session_key)
        .current_dir(sidecar_dir)
        .spawn()
        .map_err(|e| format!("spawn sidecar 失败: {}", e))?;
    desktop_close::set_session(app_handle, session_key.clone());

    // 异步监听 stdout / stderr / terminated 事件，转发到前端 webview
    let app_handle_for_listener = app_handle.clone();
    tauri::async_runtime::spawn(async move {
        while let Some(event) = rx.recv().await {
            // window 句柄每次重新取，允许窗口关闭重开
            let window = app_handle_for_listener.get_webview_window("main");
            match event {
                CommandEvent::Stdout(line) => {
                    let output = String::from_utf8_lossy(&line).to_string();
                    println!("Backend stdout: {}", output);
                    if let Some(w) = window {
                        let _ = w.emit("backend-message", Some(output));
                    }
                }
                CommandEvent::Stderr(line) => {
                    let error = String::from_utf8_lossy(&line).to_string();
                    eprintln!("Backend stderr: {}", error);
                    if let Some(w) = window {
                        let _ = w.emit("backend-error", Some(error));
                    }
                }
                CommandEvent::Terminated(payload) => {
                    desktop_close::clear_session(&app_handle_for_listener, &session_key);
                    println!("Backend terminated with code: {:?}", payload.code);
                    if let Some(w) = window {
                        let _ = w.emit("backend-terminated", Some(payload.code));
                    }
                    break;
                }
                _ => {
                    println!("Backend event: {:?}", event);
                }
            }
        }
    });

    Ok(child)
}

// 重启 sidecar：杀旧 child，spawn 新 child，回写到 state。
#[tauri::command]
fn restart_backend_sidecar(
    state: State<'_, SidecarHandle>,
    app: tauri::AppHandle,
) -> Result<(), String> {
    #[cfg(feature = "project-desktop")]
    {
        let _ = (state, app);
        return Err("请先保存并正常关闭项目，再从项目入口重开。".into());
    }
    #[cfg(not(feature = "project-desktop"))]
    {
    if app.try_state::<desktop_runtime::DesktopHandle>().is_some() {
        return desktop_close::request_restart(&app);
    }
    // 0. 先告诉前端「我们要重启了」。前端可以借此忽略接下来 N 秒内的 backend-terminated
    //    事件——那是我们主动 kill 老 sidecar 的副作用，不是真异常。否则会出现：
    //    terminated 事件延迟到达 → 覆盖掉 'running' 状态 → 面板永远显示「已退出」。
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.emit("backend-restarting", ());
    }
    // 1. 拿出旧 child 并 kill（kill 失败也继续，可能进程已经退了）
    {
        let mut guard = state.0.lock().map_err(|e| format!("锁 sidecar state 失败: {}", e))?;
        if let Some(child) = guard.take() {
            let _ = child.kill();
        }
    }
    // 2. 重新 spawn
    let new_child = spawn_backend_sidecar(&app)?;
    {
        let mut guard = state.0.lock().map_err(|e| format!("锁 sidecar state 失败: {}", e))?;
        *guard = Some(new_child);
    }
    // 3. emit 一个事件让前端知道已重启
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.emit("backend-restarted", ());
    }
    // 4. 重启后同样起一次 ready probe，让前端能及时退出失败态
    spawn_backend_ready_probe(app);
    Ok(())
    }
}

// 后端就绪探测：异步轮询 GET /api/sys_check，要求 HTTP 200 才算就绪。
//
// 旧实现只做 TcpStream::connect_timeout——但端口被另一个孤儿 sidecar 占着时也会
// 连得通，导致 emit('backend-ready') 误判：前端进入主界面，但真正的新 sidecar
// 没 bind 上立刻就死，banner 永远停在「后端进程已退出」。
//
// 真发一个 HTTP 请求拿 200 才算「这是我们的后端在响应」。
fn spawn_backend_ready_probe(app: tauri::AppHandle) {
    let port = backend_port();
    let addr: SocketAddr = format!("127.0.0.1:{}", port).parse().expect("invalid backend addr");
    let timeout = Duration::from_secs(BACKEND_STARTUP_TIMEOUT_SECS);

    std::thread::spawn(move || {
        let start = Instant::now();
        let probe_interval = Duration::from_millis(500);
        loop {
            if probe_sys_check(&addr) {
                if let Some(window) = app.get_webview_window("main") {
                    let _ = window.emit("backend-ready", port);
                    println!("Backend ready on port {} after {:?}", port, start.elapsed());
                }
                return;
            }
            if start.elapsed() >= timeout {
                if let Some(window) = app.get_webview_window("main") {
                    let payload = format!(
                        "后端在 {}s 内 /api/sys_check 未返回 200，疑似启动失败或端口 {} 被其他进程占用",
                        timeout.as_secs(),
                        port
                    );
                    let _ = window.emit("backend-startup-timeout", payload);
                    eprintln!(
                        "Backend startup timeout: /api/sys_check did not return 200 on 127.0.0.1:{} after {:?}",
                        port,
                        start.elapsed()
                    );
                }
                return;
            }
            std::thread::sleep(probe_interval);
        }
    });
}

// 极简 HTTP/1.0 GET /api/sys_check —— 用 std::net 手写避免引 reqwest/ureq 的重依赖。
// 任何错都视为「还没就绪」，下次 tick 再试。
fn probe_sys_check(addr: &SocketAddr) -> bool {
    let connect_timeout = Duration::from_millis(800);
    let rw_timeout = Duration::from_millis(1500);
    let mut stream = match TcpStream::connect_timeout(addr, connect_timeout) {
        Ok(s) => s,
        Err(_) => return false,
    };
    let _ = stream.set_read_timeout(Some(rw_timeout));
    let _ = stream.set_write_timeout(Some(rw_timeout));
    // HTTP/1.0 + Connection: close 让服务端发完响应就关，免去 chunked / keep-alive 解析
    let req = format!(
        "GET /api/sys_check HTTP/1.0\r\nHost: 127.0.0.1:{}\r\nConnection: close\r\n\r\n",
        addr.port()
    );
    if stream.write_all(req.as_bytes()).is_err() {
        return false;
    }
    // 只要 status line，64 字节够了
    let mut buf = [0u8; 64];
    let n = match stream.read(&mut buf) {
        Ok(n) => n,
        Err(_) => return false,
    };
    let head = std::str::from_utf8(&buf[..n]).unwrap_or("");
    // 兼容 HTTP/1.0 / 1.1 起始行
    head.starts_with("HTTP/1.1 200") || head.starts_with("HTTP/1.0 200")
}

// 安装路径诊断：PyInstaller 在含非 ASCII / 空格的路径下加载 _internal/* 经常炸；
// 父目录不可写时模型 / 配置 / 日志也无法落盘
#[derive(Serialize, Clone)]
struct InstallPathDiagnostics {
    exe_path: String,
    path_has_non_ascii: bool,
    path_has_space: bool,
    parent_writable: bool,
    platform: String,
}

fn analyze_install_path(exe_path: &Path) -> InstallPathDiagnostics {
    let path_str = exe_path.to_string_lossy().to_string();
    // 不在 ASCII 范围内的字符（中文 / 日文 / 西里尔等都会命中 PyInstaller 路径解析坑）
    let has_non_ascii = path_str.chars().any(|c| !c.is_ascii());
    // 空格本身在 Windows shell 引号场景偶尔出问题，且 macOS path 里也偶尔触发 sidecar 启动失败
    let has_space = path_str.contains(' ');
    // 正式版仅在data核可写性，固定探针已存在时保留其原字节。
    let parent = exe_path.parent();
    let parent_writable = parent
        .and_then(|p| {
            let directory = if cfg!(feature="project-desktop") {p.to_path_buf()} else {
                let data=desktop_runtime::checked(p,&p.join("data")).ok()?;
                std::fs::create_dir_all(&data).ok()?;
                data
            };
            let probe = directory.join(".bilinote_write_probe");
            match std::fs::OpenOptions::new().write(true).create_new(true).open(&probe) {
                Ok(file) => {
                    drop(file);
                    let _ = std::fs::remove_file(&probe);
                    Some(true)
                }
                Err(_) => Some(false),
            }
        })
        .unwrap_or(false);

    InstallPathDiagnostics {
        exe_path: path_str,
        path_has_non_ascii: has_non_ascii,
        path_has_space: has_space,
        parent_writable,
        platform: std::env::consts::OS.to_string(),
    }
}

// Tauri 命令：让前端按需重新查询诊断结果（比如用户卸载到新目录后重启）
#[tauri::command]
fn get_install_path_diagnostics() -> InstallPathDiagnostics {
    let exe_path = env::current_exe().unwrap_or_default();
    analyze_install_path(&exe_path)
}

// 可选：添加一个函数来动态更新 sidecar 的环境变量
#[tauri::command]
async fn update_sidecar_environment(
    app_handle: tauri::AppHandle,
    additional_env_vars: HashMap<String, String>
) -> Result<(), String> {
    // 这个函数可以用来在运行时更新环境变量
    // 注意：这需要重启 sidecar 才能生效

    for (key, value) in additional_env_vars {
        env::set_var(key, value);
    }

    Ok(())
}

// ========== 导出 Markdown（桌面端）：让图片随 .md 一并保存到同一目录 ==========

// 前端传来的待落盘图片：文件名 + base64 编码的图片数据
#[derive(Deserialize, Clone)]
struct ExportImageInput {
    filename: String,
    data_base64: String,
}

// 单张图片写盘失败的信息，随成功结果一并返回给前端汇总提示
#[derive(Serialize)]
struct ExportImageFail {
    filename: String,
    reason: String,
}

// 命令返回结果：.md 实际保存路径 + 成功图片数 + 失败明细
#[derive(Serialize)]
struct MarkdownExportOutcome {
    md_path: String,
    saved_count: usize,
    failed: Vec<ExportImageFail>,
}

// 图片文件名白名单校验：只允许普通文件名，杜绝路径注入（如 ../、盘符、绝对路径）
fn is_valid_export_filename(name: &str) -> bool {
    !name.is_empty()
        && name != "."
        && name != ".."
        && !name.contains('/')
        && !name.contains('\\')
        && !name.contains(':')
}

// Markdown 导出时图片统一放入 md 所在目录下的这个子文件夹（多份 MD 共享）
const ASSETS_DIR_NAME: &str = "assets";

// 把一组图片写进 {md_dir}/assets/（写盘前 assets 目录已确保存在）。
// used_assets 跨 doc 共享：同名同字节的图片只写一次并复用；
// 同名但字节不同则保留先到者、把后到者记入 failed，避免覆盖失真。
fn write_assets_into(
    md_dir: &Path,
    images: &[ExportImageInput],
    used_assets: &mut HashMap<String, Vec<u8>>,
) -> (usize, Vec<ExportImageFail>) {
    use base64::Engine;

    let assets_dir = md_dir.join(ASSETS_DIR_NAME);
    if let Err(e) = std::fs::create_dir_all(&assets_dir) {
        let reason = format!("创建图片目录失败: {}", e);
        return (
            0,
            images
                .iter()
                .map(|i| ExportImageFail {
                    filename: i.filename.clone(),
                    reason: reason.clone(),
                })
                .collect(),
        );
    }

    let mut saved_count = 0usize;
    let mut failed: Vec<ExportImageFail> = Vec::new();

    for img in images {
        if !is_valid_export_filename(&img.filename) {
            failed.push(ExportImageFail {
                filename: img.filename.clone(),
                reason: "非法的图片文件名".to_string(),
            });
            continue;
        }
        let bytes = match base64::engine::general_purpose::STANDARD.decode(&img.data_base64) {
            Ok(b) => b,
            Err(e) => {
                failed.push(ExportImageFail {
                    filename: img.filename.clone(),
                    reason: format!("base64 解码失败: {}", e),
                });
                continue;
            }
        };

        if let Some(prev) = used_assets.get(&img.filename) {
            if *prev == bytes {
                // 相同图片已写过，复用，不重复落盘
                saved_count += 1;
            } else {
                failed.push(ExportImageFail {
                    filename: img.filename.clone(),
                    reason: "存在同名但内容不同的图片，已保留首次写入的版本".to_string(),
                });
            }
            continue;
        }

        let dest = assets_dir.join(&img.filename);
        if let Err(e) = std::fs::write(&dest, &bytes) {
            failed.push(ExportImageFail {
                filename: img.filename.clone(),
                reason: format!("写入失败: {}", e),
            });
            continue;
        }
        used_assets.insert(img.filename.clone(), bytes);
        saved_count += 1;
    }

    (saved_count, failed)
}

// Tauri 命令：把一份 Markdown 文本 + 若干图片写入用户所选 .md。
// 图片统一保存到 {md 所在目录}/assets/ 子文件夹，markdown 内引用 assets/xxx；
// 图片数据从前端以 base64 传入（由前端负责下载/编码）。
// 单张图片失败不中断整体导出，仅记入 failed；.md 写盘失败直接返回 Err。
#[tauri::command]
fn save_markdown_export(
    md_path: String,
    markdown: String,
    images: Vec<ExportImageInput>,
) -> Result<MarkdownExportOutcome, String> {
    // 目标 .md：没带扩展名补 .md；取用户所选路径的文件名部分并做安全校验
    let mut md_file = Path::new(&md_path).to_path_buf();
    if md_file.extension().is_none() {
        md_file.set_extension("md");
    }
    let md_name = md_file
        .file_name()
        .and_then(|n| n.to_str())
        .ok_or_else(|| "无法解析导出文件名".to_string())?
        .to_string();
    if !is_valid_export_filename(&md_name) {
        return Err("非法的导出文件名".to_string());
    }

    // 父目录（用户可能已删掉所选目录），确保存在
    let dir = md_file
        .parent()
        .ok_or_else(|| "无法解析导出目录".to_string())?
        .to_path_buf();
    std::fs::create_dir_all(&dir).map_err(|e| format!("创建导出目录失败: {}", e))?;

    let mut used_assets: HashMap<String, Vec<u8>> = HashMap::new();
    let (saved_count, failed) = write_assets_into(&dir, &images, &mut used_assets);

    // 写入 .md（UTF-8 字节），失败即整体报错
    std::fs::write(&md_file, markdown.as_bytes())
        .map_err(|e| format!("写入 Markdown 文件失败: {}", e))?;

    Ok(MarkdownExportOutcome {
        md_path: md_file.to_string_lossy().into_owned(),
        saved_count,
        failed,
    })
}

// 批量导出的一“份”Markdown：文件名 + 正文 + 它引用的图片
#[derive(Deserialize)]
struct MarkdownExportDoc {
    md_name: String,
    markdown: String,
    images: Vec<ExportImageInput>,
}

// 批量导出中单份 MD 的结果（md 写盘失败时 error 有值、md_path 为空）
#[derive(Serialize)]
struct BatchDocResult {
    md_name: String,
    md_path: Option<String>,
    error: Option<String>,
    saved_count: usize,
    failed: Vec<ExportImageFail>,
}

#[derive(Serialize)]
struct BatchExportOutcome {
    docs: Vec<BatchDocResult>,
}

// Tauri 命令：一次把多份 Markdown 及其图片写入同一目标目录。
// 所有图片进入 {target_dir}/assets/（多份 MD 共享）；跨 doc 同名同字节图片只写一次。
// 单份 MD 写盘失败不影响其余；其结果以 error 字段返回给前端汇总。
#[tauri::command]
fn save_markdown_batch(
    target_dir: String,
    docs: Vec<MarkdownExportDoc>,
) -> Result<BatchExportOutcome, String> {
    let dir = Path::new(&target_dir).to_path_buf();
    std::fs::create_dir_all(&dir).map_err(|e| format!("创建导出目录失败: {}", e))?;

    let mut used_assets: HashMap<String, Vec<u8>> = HashMap::new();
    let mut results: Vec<BatchDocResult> = Vec::new();

    for doc in docs {
        let doc_name = doc.md_name.clone();
        if !is_valid_export_filename(&doc_name) {
            results.push(BatchDocResult {
                md_name: doc_name,
                md_path: None,
                error: Some("非法的导出文件名".to_string()),
                saved_count: 0,
                failed: Vec::new(),
            });
            continue;
        }
        let mut md_file = dir.join(&doc_name);
        if md_file.extension().is_none() {
            md_file.set_extension("md");
        }

        let (saved_count, failed) = write_assets_into(&dir, &doc.images, &mut used_assets);

        match std::fs::write(&md_file, doc.markdown.as_bytes()) {
            Ok(_) => results.push(BatchDocResult {
                md_name: doc_name,
                md_path: Some(md_file.to_string_lossy().into_owned()),
                error: None,
                saved_count,
                failed,
            }),
            Err(e) => results.push(BatchDocResult {
                md_name: doc_name,
                md_path: None,
                error: Some(format!("写入 Markdown 文件失败: {}", e)),
                saved_count: 0,
                failed,
            }),
        }
    }

    Ok(BatchExportOutcome { docs: results })
}

// 目标目录里已存在的 .md 文件信息（供前端做“同名覆盖确认”前的对比）
#[derive(Serialize)]
struct ExistingMd {
    name: String,
    size: u64,
    modified: u64, // 毫秒时间戳
}

// Tauri 命令（只读）：列出 target_dir 下所有 .md/.MD 文件名与大小/修改时间。
// 目录不存在时返回空列表（不报错），方便前端先探测再决定是否提示覆盖。
#[tauri::command]
fn list_markdown_files(target_dir: String) -> Result<Vec<ExistingMd>, String> {
    let dir = Path::new(&target_dir);
    if !dir.is_dir() {
        return Ok(Vec::new());
    }

    let mut files: Vec<ExistingMd> = Vec::new();
    let entries = std::fs::read_dir(dir).map_err(|e| format!("读取目录失败: {}", e))?;
    for entry in entries.flatten() {
        let path = entry.path();
        let is_md = path
            .extension()
            .and_then(|e| e.to_str())
            .map(|e| e.eq_ignore_ascii_case("md"))
            == Some(true);
        if !is_md {
            continue;
        }
        let meta = match std::fs::metadata(&path) {
            Ok(m) => m,
            Err(_) => continue,
        };
        if !meta.is_file() {
            continue;
        }
        let modified = meta
            .modified()
            .ok()
            .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0);
        let name = path
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default();
        files.push(ExistingMd {
            name,
            size: meta.len(),
            modified,
        });
    }
    Ok(files)
}

// 导出命令的写盘行为测试（无需启动完整 Tauri 应用）
#[cfg(test)]
mod export_tests {
    use super::{
        list_markdown_files, save_markdown_batch, save_markdown_export, ExportImageInput,
        MarkdownExportDoc,
    };
    use std::time::{SystemTime, UNIX_EPOCH};

    // 每个用例一个唯一临时目录，避免并行测试互相冲突
    fn temp_dir() -> std::path::PathBuf {
        let nano = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("clock error")
            .as_nanos();
        std::env::temp_dir().join(format!("bilinote_export_test_{}", nano))
    }

    #[test]
    fn test_single_export_images_go_into_assets_dir() {
        let dir = temp_dir();
        let md_path = dir.join("note.md").to_string_lossy().into_owned();
        // 任意合法 base64（"hello"），这里只验证解码与落盘
        let img = ExportImageInput {
            filename: "shot.png".to_string(),
            data_base64: "aGVsbG8=".to_string(),
        };
        let content = "# 标题\n\n![截图](assets/shot.png)\n".to_string();

        let outcome =
            save_markdown_export(md_path.clone(), content, vec![img]).expect("单份导出应成功");
        assert_eq!(outcome.saved_count, 1, "图片应写盘成功");
        assert!(outcome.failed.is_empty(), "不应有失败项");

        let saved = std::path::PathBuf::from(&outcome.md_path);
        assert!(saved.exists(), ".md 文件应存在");
        assert!(
            dir.join("assets").join("shot.png").exists(),
            "图片应写入 assets 子目录"
        );

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_single_export_rejects_traversal_image_filename() {
        let dir = temp_dir();
        let md_path = dir.join("n.md").to_string_lossy().into_owned();
        let img = ExportImageInput {
            filename: "../evil.png".to_string(),
            data_base64: "aGVsbG8=".to_string(),
        };

        let outcome = save_markdown_export(md_path.clone(), "x".to_string(), vec![img])
            .expect("导出应成功（非法图仅记失败，不中断）");
        assert_eq!(outcome.saved_count, 0);
        assert_eq!(outcome.failed.len(), 1);
        assert!(!dir.join("..").join("evil.png").exists(), "不应越界写文件");

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_batch_export_shares_assets_across_docs() {
        let dir = temp_dir();
        let img_a = ExportImageInput {
            filename: "a.png".to_string(),
            data_base64: "aGVsbG8=".to_string(),
        };
        let doc1 = MarkdownExportDoc {
            md_name: "第1集.md".to_string(),
            markdown: "![1](assets/a.png)".to_string(),
            images: vec![img_a.clone()],
        };
        // 第二份引用同一张图（同 URL 同字节），应复用而不报失败
        let doc2 = MarkdownExportDoc {
            md_name: "第2集.md".to_string(),
            markdown: "![2](assets/a.png)".to_string(),
            images: vec![img_a],
        };

        let out =
            save_markdown_batch(dir.to_string_lossy().into_owned(), vec![doc1, doc2])
                .expect("批量导出应成功");
        assert_eq!(out.docs.len(), 2);
        assert!(out.docs.iter().all(|d| d.error.is_none()), "两份 MD 都应收盘成功");
        assert_eq!(out.docs[0].saved_count, 1);
        assert_eq!(out.docs[1].saved_count, 1, "跨 doc 同名同字节图片应复用");
        assert!(dir.join("第1集.md").exists());
        assert!(dir.join("第2集.md").exists());
        assert!(dir.join("assets").join("a.png").exists());

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_batch_rejects_bad_md_name_and_reports_image_failure() {
        let dir = temp_dir();
        // 1) md_name 路径穿越 → error
        let doc_bad_name = MarkdownExportDoc {
            md_name: "../x.md".to_string(),
            markdown: "x".to_string(),
            images: vec![],
        };
        // 2) 图文件名穿越 → 该 doc 图片失败但 md 照常写出
        let img_bad = ExportImageInput {
            filename: "../evil.png".to_string(),
            data_base64: "aGVsbG8=".to_string(),
        };
        let doc_ok = MarkdownExportDoc {
            md_name: "ok.md".to_string(),
            markdown: "y".to_string(),
            images: vec![img_bad],
        };

        let out = save_markdown_batch(
            dir.to_string_lossy().into_owned(),
            vec![doc_bad_name, doc_ok],
        )
        .expect("批量导出应成功（个别 doc 失败不影响整体）");

        assert!(out.docs[0].error.is_some(), "非法 md_name 应报错");
        assert!(out.docs[0].md_path.is_none());
        assert_eq!(out.docs[1].saved_count, 0);
        assert_eq!(out.docs[1].failed.len(), 1);
        assert!(out.docs[1].md_path.is_some(), "合法 doc 的 md 应照常写出");
        assert!(!dir.join("..").join("evil.png").exists(), "不应越界写图片");
        assert!(!dir.join("..").join("x.md").exists(), "不应越界写 md");
        assert!(dir.join("ok.md").exists());

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_list_markdown_files_filters_md_only() {
        let dir = temp_dir();
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("a.md"), "x").unwrap();
        std::fs::write(dir.join("b.MD"), "y").unwrap();
        std::fs::write(dir.join("c.txt"), "z").unwrap();

        let list = list_markdown_files(dir.to_string_lossy().into_owned()).expect("应成功");
        let mut names: Vec<String> = list.into_iter().map(|m| m.name).collect();
        names.sort();
        assert_eq!(names, vec!["a.md", "b.MD"], "应只收集 md/.MD 文件");

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_list_markdown_files_empty_when_dir_missing() {
        let dir = temp_dir(); // 该目录尚未创建
        let list = list_markdown_files(dir.to_string_lossy().into_owned())
            .expect("目录不存在时应返回空列表而非报错");
        assert!(list.is_empty());
    }
}
