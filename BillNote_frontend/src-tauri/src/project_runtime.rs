//! 项目专用两个源码服务；只管理本次创建的进程树，不终止端口上的未知进程。

use std::fs::{File, OpenOptions};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tauri::{Emitter, Manager};

pub struct ProjectHandle(pub Mutex<Option<ProjectRuntime>>);
pub struct ProjectRuntime {
    backend: owned::Process,
    agent: owned::Process,
    _ownership: File,
}

pub fn root() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().parent().unwrap().to_path_buf()
}

pub fn checked(path: &Path) -> Result<PathBuf, String> {
    let project = root();
    if !path.starts_with(&project) || path.components().any(|part| matches!(part, std::path::Component::ParentDir)) {
        return Err("项目目录越界".into());
    }
    for parent in path.ancestors() {
        if let Ok(info) = std::fs::symlink_metadata(parent) {
            #[cfg(windows)]
            { use std::os::windows::fs::MetadataExt; if info.file_attributes() & 0x400 != 0 { return Err("项目目录包含重解析点".into()); } }
            if info.file_type().is_symlink() { return Err("项目目录包含符号链接".into()); }
        }
    }
    Ok(path.to_path_buf())
}

pub fn webview_dir() -> Result<PathBuf, String> {
    checked(&root().join(".local-data/development/webview"))
}

fn available(port: u16) -> bool {
    let address: SocketAddr = format!("127.0.0.1:{port}").parse().unwrap();
    TcpStream::connect_timeout(&address, Duration::from_millis(300)).is_err()
}

impl ProjectRuntime {
    pub fn start(app: &tauri::AppHandle) -> Result<Self, String> {
        let root = root();
        let data = checked(&root.join(".local-data/development"))?;
        let marker = checked(&data.join("profile.json"))?;
        let prepared = std::fs::read_to_string(marker).ok()
            .and_then(|text| serde_json::from_str::<serde_json::Value>(&text).ok())
            .map(|value| value["format"] == "bilinote-development-v1" && value["prepared"] == true)
            .unwrap_or(false);
        if !prepared {
            return Err("项目资料尚未准备，请先运行项目整合工具。".into());
        }
        if !available(8484) || !available(2024) { return Err("项目服务端口已占用，未终止任何现有进程".into()); }
        #[cfg(windows)]
        use std::os::windows::fs::OpenOptionsExt;
        let mut options = OpenOptions::new();
        options.read(true).write(true).create(true);
        #[cfg(windows)]
        options.share_mode(0);
        let ownership = options.open(checked(&data.join("runtime.lock"))?).map_err(|_| "另一个项目实例正在使用数据，不能同时写入")?;
        let diagnostic_root = checked(&data.join("diagnostics/desktop"))?;
        if crate::project_diagnostics::initialize(diagnostic_root).is_err() {
            crate::project_diagnostics::push(app, "backend", "request_failed", "diagnostic_unavailable", None);
        }
        let backend_dir = checked(&data.join("backend"))?;
        let agent_dir = checked(&data.join("learning-agent"))?;
        std::fs::create_dir_all(&backend_dir).map_err(|_| "项目后端目录不可写")?;
        std::fs::create_dir_all(&agent_dir).map_err(|_| "项目Agent目录不可写")?;
        let key = crate::desktop_close::new_session_key()?;
        let mut environment = vec![("BILINOTE_PROFILE", "development".to_string()),
            ("BILINOTE_DESKTOP_SESSION", key.clone()), ("BACKEND_PORT", "8484".into()),
            ("BACKEND_HOST", "127.0.0.1".into()), ("PYTHONUTF8", "1".into()),
            ("PYTHONIOENCODING", "utf-8".into()), ("PYTHONDONTWRITEBYTECODE", "1".into()),
            ("LANGSMITH_TRACING", "false".into()), ("LANGCHAIN_TRACING_V2", "false".into()),
            ("PYTHONASYNCIODEBUG", "".into())];
        environment.push(("BILINOTE_DESKTOP_DIAGNOSTICS", "1".into()));
        environment.push(("PYTHONUNBUFFERED", "1".into()));
        environment.push(("PYTHONPATH", root.join("backend").to_string_lossy().into()));
        let agent_python = Path::new(r"D:\software\BiliNoteLearningAgent\env\Scripts\python.exe");
        crate::project_diagnostics::push(app, "agent", "starting", "none", None);
        let agent = owned::Process::spawn(agent_python, &["-B".into(), "-X".into(), "utf8".into(),
            "-m".into(), "langgraph_cli".into(), "dev".into(), "--host".into(), "127.0.0.1".into(),
            "--port".into(), "2024".into(), "--no-browser".into(), "--no-reload".into(),
            "--allow-blocking".into(), "--config".into(), root.join("backend/langgraph.project.json").to_string_lossy().into()], &agent_dir, &environment, diagnostic_sink(app, "agent"))?;
        let backend_environment = backend_environment(&environment);
        crate::project_diagnostics::push(app, "backend", "starting", "none", None);
        let backend = owned::Process::spawn(&root.join("backend/.venv/Scripts/python.exe"),
            &["-B".into(), "-X".into(), "utf8".into(), root.join("backend/main.py").to_string_lossy().into()], &backend_dir, &backend_environment, diagnostic_sink(app, "backend"))?;
        crate::desktop_close::set_session(app, key);
        Ok(Self { backend, agent, _ownership: ownership })
    }

    pub fn stop(&mut self, app: &tauri::AppHandle) {
        if !self.backend.exited() { crate::project_diagnostics::push(app,"backend","stopping","none",None); }
        if !self.agent.exited() { crate::project_diagnostics::push(app,"agent","stopping","none",None); }
        self.backend.interrupt();
        self.agent.interrupt();
        let deadline = Instant::now() + Duration::from_secs(15);
        while Instant::now() < deadline && (!self.backend.exited() || !self.agent.exited()) {
            std::thread::sleep(Duration::from_millis(30));
        }
        if !self.backend.exited() || !self.agent.exited() {
            eprintln!("[项目退出] 正常退出尚未完成，仅回收本次持有的进程树；不宣称未保存内容已落盘");
        }
        if let Some(code) = self.backend.exit_code() { crate::project_diagnostics::push(app,"backend","exited","none",Some(code)); }
        if let Some(code) = self.agent.exit_code() { crate::project_diagnostics::push(app,"agent","exited","none",Some(code)); }
    }

    pub fn watch(app: tauri::AppHandle) {
        std::thread::spawn(move || {
          let mut backend_logged = false;
          let mut agent_logged = false;
          loop {
            std::thread::sleep(Duration::from_millis(500));
            let Some(state) = app.try_state::<ProjectHandle>() else { break; };
            let Ok(guard) = state.0.lock() else { break; };
            let Some(runtime) = guard.as_ref() else { break; };
            if !backend_logged {
                if let Some(code) = runtime.backend.exit_code() {
                    crate::project_diagnostics::push(&app,"backend","exited","none",Some(code));
                    let _ = app.emit("backend-terminated", Some(code));
                    backend_logged = true;
                }
            }
            if !agent_logged {
                if let Some(code) = runtime.agent.exit_code() {
                    crate::project_diagnostics::push(&app,"agent","exited","none",Some(code));
                    agent_logged = true;
                }
            }
            if backend_logged && agent_logged { break; }
          }
        });
    }
}

use crate::desktop_runtime::{owned, quote, DiagnosticSink};
fn diagnostic_sink(app: &tauri::AppHandle, service: &'static str) -> DiagnosticSink {
    let handle = app.clone();
    Arc::new(move |event, category| crate::project_diagnostics::push(&handle,service,event,category,None))
}

fn backend_environment<'a>(common: &[(&'a str, String)]) -> Vec<(&'a str, String)> {
    // 仅主后端固定新权威；不修改共用环境或Agent参数，也不依赖启动者的同名变量。
    let mut result: Vec<_> = common.iter()
        .filter(|(key, _)| !key.eq_ignore_ascii_case("BILINOTE_NOTE_STORAGE"))
        .cloned().collect();
    result.push(("BILINOTE_NOTE_STORAGE", "repository-v1".into()));
    result
}

#[cfg(all(test,windows))]
mod diagnostic_child_tests {
    use super::*;
    #[test]
    fn 合成子进程先归属再运行且只交付安全诊断() {
        let base=PathBuf::from(std::env::var("NOTE_DESKTOP_TEST_ROOT").expect("必须指定合成根"));
        let expected=root().join(".planning/learning-agent-implementation-20261019-001/learning-teaching-acceptance-20261031-001/fixtures/production-250-synthetic-001");
        assert!(base.starts_with(expected) && !base.components().any(|v| matches!(v,std::path::Component::ParentDir)));
        std::fs::create_dir_all(&base).unwrap();
        let received=Arc::new(Mutex::new(Vec::<(String,String)>::new()));let copy=received.clone();
        let sink:DiagnosticSink=Arc::new(move |a,b|copy.lock().unwrap().push((a.into(),b.into())));
        let script="import ctypes,sys; k=ctypes.WinDLL('kernel32'); k.GetCurrentProcess.restype=ctypes.c_void_p; k.IsProcessInJob.argtypes=[ctypes.c_void_p,ctypes.c_void_p,ctypes.POINTER(ctypes.c_int)]; member=ctypes.c_int(); assert k.IsProcessInJob(k.GetCurrentProcess(),None,ctypes.byref(member)) and member.value; print('synthetic-private-body',flush=True); print('BILINOTE_DIAG_V1 {\"event\":\"ready\",\"category\":\"none\"}',flush=True); print('BILINOTE_DIAG_V1 {\"event\":\"request_failed\",\"category\":\"operation_failed\"}',file=sys.stderr,flush=True)";
        let child=owned::Process::spawn(&root().join("backend/.venv/Scripts/python.exe"),
            &["-I".into(),"-B".into(),"-X".into(),"utf8".into(),"-c".into(),script.into()],&base,&[],sink).unwrap();
        let deadline=Instant::now()+Duration::from_secs(8);
        while Instant::now()<deadline && (!child.exited() || received.lock().unwrap().len()<2) {std::thread::sleep(Duration::from_millis(10));}
        assert_eq!(child.exit_code(),Some(0));
        assert_eq!(*received.lock().unwrap(),vec![("ready".to_string(),"none".to_string()),("request_failed".to_string(),"operation_failed".to_string())]);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn 新仓库标记只进入主后端且不改共用环境() {
        let common = vec![("BILINOTE_PROFILE", "development".into()), ("BACKEND_PORT", "8484".into())];
        let original = common.clone();
        let backend = backend_environment(&common);
        assert_eq!(common, original);
        assert!(!common.iter().any(|(key, _)| *key == "BILINOTE_NOTE_STORAGE"));
        assert_eq!(backend.iter().filter(|(key, _)| *key == "BILINOTE_NOTE_STORAGE").count(), 1);
        assert!(backend.contains(&("BILINOTE_NOTE_STORAGE", "repository-v1".into())));
        assert!(backend.contains(&("BACKEND_PORT", "8484".into())));
    }
    #[test]
    fn 主后端标记不能被共用旧值或大小写变体覆盖() {
        let common = vec![("bilinote_note_storage", "legacy".into()), ("BILINOTE_NOTE_STORAGE", "unknown".into())];
        assert_eq!(backend_environment(&common), vec![("BILINOTE_NOTE_STORAGE", "repository-v1".into())]);
        assert_eq!(common[0].1, "legacy");
    }
    #[test]
    fn 参数边界不把空格引号反斜线拼成其他命令() {
        assert_eq!(quote("D:\\中文 路径\\python.exe"), "\"D:\\中文 路径\\python.exe\"");
        assert_eq!(quote("a\"b"), "\"a\\\"b\"");
        assert_eq!(quote("a\\"), "\"a\\\\\"");
    }
    #[test]
    fn 项目目录越界直接拒绝() {
        assert!(checked(&root().join(".local-data/development/../outside")).is_err());
        assert!(checked(Path::new(r"C:\\非项目目录")).is_err());
    }
}
