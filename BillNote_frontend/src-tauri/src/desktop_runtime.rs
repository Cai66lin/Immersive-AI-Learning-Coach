//! 项目与安装版共用受控进程、原生中断和安全输出解析。
use std::fs::{File, OpenOptions};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tauri::{Emitter, Manager};
pub(crate) type DiagnosticSink = Arc<dyn Fn(&str, &str) + Send + Sync>;

pub(crate) fn safe_event(value: &str) -> bool { matches!(value, "starting" | "ready" | "request_failed" | "stopping" | "exited" | "close_failed" | "output_skipped") }
pub(crate) fn safe_category(value: &str) -> bool { matches!(value, "none" | "operation_failed" | "storage_unavailable" | "request_rejected" | "activity_not_settled" | "timeout" | "diagnostic_unavailable") }

#[derive(Default)]
pub struct SafeLines { pub(crate) bytes: Vec<u8>, overflow: bool }
impl SafeLines {
    pub fn feed(&mut self, input: &[u8], mut accept: impl FnMut(&str, &str)) {
        for &byte in input {
            if byte == b'\n' {
                if !self.overflow {
                    if let Ok(text) = std::str::from_utf8(&self.bytes) {
                        if let Some(payload) = text.trim_end_matches('\r').strip_prefix("BILINOTE_DIAG_V1 ") {
                            if let Ok(value) = serde_json::from_str::<serde_json::Value>(payload) {
                                if value.as_object().is_some_and(|v| v.len()==2 && v.contains_key("event") && v.contains_key("category")) {
                                    let code = value["event"].as_str().unwrap_or(""); let reason = value["category"].as_str().unwrap_or("");
                                    if safe_event(code) && code != "exited" && code != "output_skipped" && safe_category(reason) { accept(code, reason); }
                                }
                            }
                        }
                    }
                }
                self.bytes.clear(); self.overflow = false;
            } else if !self.overflow {
                if self.bytes.len() < 1024 { self.bytes.push(byte); }
                else { self.bytes.clear(); self.overflow = true; }
            }
        }
    }
    pub fn finish(&mut self, accept: impl FnMut(&str, &str)) { self.feed(b"\n", accept); }
}

pub(crate) fn quote(value: &str) -> String {
    let mut output = String::from("\"");
    let mut slashes = 0;
    for character in value.chars() {
        if character == '\\' { slashes += 1; continue; }
        if character == '"' { output.extend(std::iter::repeat('\\').take(slashes * 2 + 1)); }
        else { output.extend(std::iter::repeat('\\').take(slashes)); }
        slashes = 0;
        output.push(character);
    }
    output.extend(std::iter::repeat('\\').take(slashes * 2));
    output.push('"');
    output
}

#[cfg(windows)]
pub(crate) mod owned {
    use super::*;
    use std::collections::BTreeMap;
    use std::ffi::{c_void, OsString};
    use std::os::windows::ffi::OsStrExt;
    use std::os::windows::io::FromRawHandle;
    use std::io::Read;
    type Handle = *mut c_void;
    #[repr(C)]
    struct Startup { cb: u32, reserved: *mut u16, desktop: *mut u16, title: *mut u16,
        x: u32, y: u32, width: u32, height: u32, xchars: u32, ychars: u32, fill: u32,
        flags: u32, show: u16, reserved_bytes: u16, reserved_ptr: *mut u8, input: Handle, output: Handle, error: Handle }
    #[repr(C)]
    struct ProcessInfo { process: Handle, thread: Handle, pid: u32, tid: u32 }
    #[repr(C)]
    struct Security { size: u32, descriptor: *mut c_void, inherit: i32 }
    #[repr(C)]
    struct ExtendedStartup { startup: Startup, attributes: *mut c_void }
    #[repr(C)]
    #[derive(Default)]
    struct BasicLimit { process_time: i64, job_time: i64, flags: u32, min_working: usize,
        max_working: usize, active: u32, affinity: usize, priority: u32, scheduling: u32 }
    #[repr(C)]
    #[derive(Default)]
    struct JobLimit { basic: BasicLimit, io: [u64; 6], process_memory: usize, job_memory: usize,
        peak_process_memory: usize, peak_job_memory: usize }
    #[link(name = "kernel32")]
    extern "system" {
        fn CreateJobObjectW(attributes: *const c_void, name: *const u16) -> Handle;
        fn SetInformationJobObject(job: Handle, class: u32, info: *const c_void, size: u32) -> i32;
        fn AssignProcessToJobObject(job: Handle, process: Handle) -> i32;
        fn CreateProcessW(application: *const u16, command: *mut u16, process_attributes: *const c_void,
            thread_attributes: *const c_void, inherit: i32, flags: u32, environment: *const c_void,
            directory: *const u16, startup: *const Startup, info: *mut ProcessInfo) -> i32;
        fn ResumeThread(thread: Handle) -> u32;
        fn CloseHandle(handle: Handle) -> i32;
        fn TerminateProcess(process: Handle, code: u32) -> i32;
        fn GetExitCodeProcess(process: Handle, code: *mut u32) -> i32;
        fn WaitForSingleObject(handle: Handle, timeout: u32) -> u32;
        fn CreatePipe(read: *mut Handle, write: *mut Handle, attributes: *const Security, size: u32) -> i32;
        fn SetHandleInformation(handle: Handle, mask: u32, flags: u32) -> i32;
        fn CreateFileW(name: *const u16, access: u32, share: u32, attributes: *const Security, creation: u32, flags: u32, template: Handle) -> Handle;
        fn InitializeProcThreadAttributeList(list: *mut c_void, count: u32, flags: u32, size: *mut usize) -> i32;
        fn UpdateProcThreadAttribute(list: *mut c_void, flags: u32, attribute: usize, value: *const c_void, bytes: usize, previous: *mut c_void, returned: *mut usize) -> i32;
        fn DeleteProcThreadAttributeList(list: *mut c_void);
        fn FreeConsole() -> i32;
        fn AttachConsole(pid: u32) -> i32;
        fn SetConsoleCtrlHandler(handler: *const c_void, add: i32) -> i32;
        fn GetConsoleProcessList(processes: *mut u32, length: u32) -> u32;
        fn GetCurrentProcessId() -> u32;
        fn OpenProcess(access: u32, inherit: i32, pid: u32) -> Handle;
        fn IsProcessInJob(process: Handle, job: Handle, result: *mut i32) -> i32;
        fn GenerateConsoleCtrlEvent(event: u32, group: u32) -> i32;
    }
    struct Scoped(Handle);
    impl Drop for Scoped { fn drop(&mut self) { if !self.0.is_null() && self.0 as isize != -1 { unsafe { CloseHandle(self.0); } } } }
    struct Attributes { buffer: Vec<usize>, initialized: bool }
    impl Attributes {
        unsafe fn new(handles: &[Handle]) -> Result<Self,String> {
            let mut size = 0;
            InitializeProcThreadAttributeList(std::ptr::null_mut(),1,0,&mut size);
            if size == 0 { return Err("安全管道属性不可创建".into()); }
            let mut result = Self { buffer: vec![0;size.div_ceil(std::mem::size_of::<usize>())], initialized: false };
            let pointer = result.buffer.as_mut_ptr() as *mut c_void;
            if InitializeProcThreadAttributeList(pointer,1,0,&mut size)==0 { return Err("安全管道属性不可初始化".into()); }
            result.initialized = true;
            if UpdateProcThreadAttribute(pointer,0,0x20002,handles.as_ptr() as _,std::mem::size_of_val(handles),std::ptr::null_mut(),std::ptr::null_mut())==0 {
                return Err("安全管道继承范围不可设置".into());
            }
            Ok(result)
        }
    }
    impl Drop for Attributes { fn drop(&mut self) { if self.initialized { unsafe { DeleteProcThreadAttributeList(self.buffer.as_mut_ptr() as _); } } } }
    pub struct Process { job: Handle, process: Handle, pid: u32, reader: Option<std::thread::JoinHandle<()>> }
    // 句柄只在桌面运行时Mutex内访问，不让借用越过关闭边界。
    unsafe impl Send for Process {}
    impl Process {
        pub fn spawn(executable: &Path, args: &[String], directory: &Path, extra: &[(&str, String)], sink: DiagnosticSink) -> Result<Self, String> {
            if !executable.is_file() { return Err("运行组件缺失，请核对安装或项目环境。".into()); }
            let wide = |value: &std::ffi::OsStr| value.encode_wide().chain(Some(0)).collect::<Vec<u16>>();
            let application = wide(executable.as_os_str());
            let directory = wide(directory.as_os_str());
            let command = std::iter::once(executable.to_string_lossy().into_owned()).chain(args.iter().cloned())
                .map(|arg| quote(&arg)).collect::<Vec<_>>().join(" ");
            let mut command = wide(std::ffi::OsStr::new(&command));
            let mut environment: BTreeMap<OsString, OsString> = std::env::vars_os()
                .map(|(key, value)| (OsString::from(key.to_string_lossy().to_uppercase()), value)).collect();
            for key in ["LANGSMITH_API_KEY", "LANGCHAIN_API_KEY", "OPENAI_API_KEY", "LANGSMITH_PROJECT", "LANGCHAIN_PROJECT", "BILINOTE_INSTALL_ROOT"] { environment.remove(std::ffi::OsStr::new(key)); }
            for (key, value) in extra { environment.insert(OsString::from(key), OsString::from(value)); }
            let mut block = Vec::<u16>::new();
            for (key, value) in environment { block.extend(key.encode_wide()); block.push(61); block.extend(value.encode_wide()); block.push(0); }
            block.push(0);
            unsafe {
                let security = Security { size: std::mem::size_of::<Security>() as u32, descriptor: std::ptr::null_mut(), inherit: 1 };
                let (mut read,mut write) = (std::ptr::null_mut(),std::ptr::null_mut());
                if CreatePipe(&mut read,&mut write,&security,0)==0 { return Err("安全诊断管道不可创建".into()); }
                let read = Scoped(read); let write = Scoped(write);
                if SetHandleInformation(read.0,1,0)==0 { return Err("安全诊断读端不可隔离".into()); }
                let null_name: Vec<u16> = "NUL\0".encode_utf16().collect();
                let input = Scoped(CreateFileW(null_name.as_ptr(),0x80000000,3,&security,3,0x80,std::ptr::null_mut()));
                if input.0.is_null() || input.0 as isize == -1 { return Err("安全诊断标准输入不可创建".into()); }
                let handles = [write.0,input.0];
                let mut attributes = Attributes::new(&handles)?;
                let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
                if job.is_null() { return Err("项目进程树保护不可创建".into()); }
                let mut limit = JobLimit::default();
                limit.basic.flags = 0x2000; // 只设关闭回收，不附加物理内存上限。
                if SetInformationJobObject(job, 9, &limit as *const _ as _, std::mem::size_of::<JobLimit>() as u32) == 0 {
                    CloseHandle(job); return Err("项目进程树保护不可设置".into());
                }
                let mut startup: ExtendedStartup = std::mem::zeroed();
                startup.startup.cb = std::mem::size_of::<ExtendedStartup>() as u32;
                startup.startup.flags = 1 | 0x100; // 隐藏独立控制台；只继承明确列出的标准句柄。
                startup.startup.input = input.0;
                startup.startup.output = write.0;
                startup.startup.error = write.0;
                startup.attributes = attributes.buffer.as_mut_ptr() as _;
                let mut info: ProcessInfo = std::mem::zeroed();
                if CreateProcessW(application.as_ptr(), command.as_mut_ptr(), std::ptr::null(), std::ptr::null(),
                    1, 0x4 | 0x10 | 0x400 | 0x80000, block.as_ptr() as _, directory.as_ptr(), &startup.startup, &mut info) == 0 {
                    CloseHandle(job); return Err("项目源码服务创建失败".into());
                }
                // 先暂停创建并归属Job，再恢复，避免venv启动器的子进程逃出所有权。
                if AssignProcessToJobObject(job, info.process) == 0 || ResumeThread(info.thread) == u32::MAX {
                    TerminateProcess(info.process, 1); CloseHandle(info.thread); CloseHandle(info.process); CloseHandle(job);
                    return Err("项目源码服务归属未确认，已回收本次新建进程".into());
                }
                CloseHandle(info.thread);
                let mut stream = File::from_raw_handle(read.0);
                std::mem::forget(read);
                drop(write); drop(input);
                let reader = std::thread::Builder::new().name("desktop-safe-diagnostics".into()).spawn(move || {
                    let mut parser = super::SafeLines::default();
                    let mut bytes = [0;4096];
                    loop {
                        match stream.read(&mut bytes) {
                            Ok(0) => { parser.finish(|event,category| sink(event,category)); break; },
                            Ok(size) => parser.feed(&bytes[..size],|event,category| sink(event,category)),
                            Err(_) => { sink("request_failed","diagnostic_unavailable"); break; },
                        }
                    }
                }).map_err(|_| {
                    TerminateProcess(info.process,1); CloseHandle(info.process); CloseHandle(job);
                    "安全诊断读线程不可创建，已回收本次进程"
                })?;
                Ok(Self { job, process: info.process, pid: info.pid, reader: Some(reader) })
            }
        }
        pub fn exited(&self) -> bool {
            self.exit_code().is_some()
        }
        pub fn exit_code(&self) -> Option<u32> {
            let mut code = 0;
            unsafe { if WaitForSingleObject(self.process,0)==0 && GetExitCodeProcess(self.process,&mut code)!=0 { Some(code) } else { None } }
        }
        pub fn interrupt(&self) {
            if self.exited() { return; }
            unsafe {
                FreeConsole();
                if AttachConsole(self.pid) == 0 { return; }
                SetConsoleCtrlHandler(std::ptr::null(), 1);
                let mut ids = [0u32; 128];
                let count = GetConsoleProcessList(ids.as_mut_ptr(), ids.len() as u32) as usize;
                let mut owned = count > 0 && count <= ids.len();
                for pid in ids.iter().take(count.min(ids.len())) {
                    if *pid == GetCurrentProcessId() { continue; }
                    let handle = OpenProcess(0x1000, 0, *pid);
                    let mut member = 0;
                    if handle.is_null() || IsProcessInJob(handle, self.job, &mut member) == 0 || member == 0 { owned = false; }
                    if !handle.is_null() { CloseHandle(handle); }
                }
                if owned { GenerateConsoleCtrlEvent(0, 0); }
                FreeConsole();
            }
        }
    }
    impl Drop for Process {
        fn drop(&mut self) {
            unsafe { CloseHandle(self.job); CloseHandle(self.process); }
            if self.reader.as_ref().is_some_and(|reader| reader.is_finished()) {
                if let Some(reader) = self.reader.take() { let _ = reader.join(); }
            }
        }
    }
}

#[cfg(not(windows))]
pub(crate) mod owned {
    use super::*;
    pub struct Process;
    impl Process {
        pub fn spawn(_: &Path, _: &[String], _: &Path, _: &[(&str, String)], _: DiagnosticSink) -> Result<Self, String> { Err("本批项目运行仅准入Windows".into()) }
        pub fn interrupt(&self) {}
        pub fn exited(&self) -> bool { true }
        pub fn exit_code(&self) -> Option<u32> { Some(1) }
    }
}



#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct Component { path: String, version: String }
#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct FileIdentity { bytes: u64, sha256: String }
#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct RuntimeManifest {
    format: String, profile: String, app_version: String,
    components: std::collections::BTreeMap<String, Component>,
    files: std::collections::BTreeMap<String, FileIdentity>,
}
fn relative(value: &str) -> bool {
    !value.is_empty() && !value.contains(':') && !value.contains('\\') && value.split('/').all(|part| !matches!(part,""|"."|"..")) &&
        !matches!(value.split('/').next().unwrap_or("").to_ascii_lowercase().as_str(), "data"|"config"|"logs"|".local-data"|".planning")
}
pub(crate) fn checked(root: &Path, path: &Path) -> Result<PathBuf, String> {
    if !root.is_absolute() || !path.starts_with(root) || path.components().any(|part| matches!(part,std::path::Component::ParentDir)) {
        return Err("运行目录越界".into());
    }
    for parent in path.ancestors() {
        if let Ok(info) = std::fs::symlink_metadata(parent) {
            #[cfg(windows)] { use std::os::windows::fs::MetadataExt; if info.file_attributes() & 0x400 != 0 { return Err("运行目录包含重解析点".into()); } }
            if info.file_type().is_symlink() { return Err("运行目录包含符号链接".into()); }
        }
    }
    Ok(path.to_path_buf())
}
impl RuntimeManifest {
    fn load(root: &Path) -> Result<Self, String> {
        let path=checked(root,&root.join("runtime-manifest.json"))?;
        if std::fs::metadata(&path).map_err(|_|"运行清单缺失")?.len()>8*1024*1024 { return Err("运行清单过大".into()); }
        let value:Self=serde_json::from_slice(&std::fs::read(path).map_err(|_|"运行清单不可读")?).map_err(|_|"运行清单无效")?;
        let required=["python","agent_config","node","filesystem","webview2","e5","minilm","ffmpeg","ffprobe"];
        if value.format!="bilinote-runtime-v1" || value.profile!="production" || value.app_version!="2.5.0" ||
            value.components.len()!=required.len() || !required.iter().all(|name| value.components.contains_key(*name)) || value.files.is_empty() {
            return Err("运行组件身份不符".into());
        }
        let mut names=std::collections::BTreeSet::new();
        for (path,entry) in &value.files {
            if !relative(path) || !names.insert(path.to_ascii_lowercase()) || entry.sha256.len()!=64 ||
                !entry.sha256.chars().all(|c| c.is_ascii_digit() || ('a'..='f').contains(&c)) { return Err("运行文件清单无效".into()); }
            let source=checked(root,&root.join(path))?;
            if !source.is_file() || std::fs::metadata(&source).map_err(|_|"运行文件缺失")?.len()!=entry.bytes || hash_file(&source)?!=entry.sha256 {
                return Err("运行组件文件已变化".into());
            }
        }
        for item in value.components.values() {
            if !relative(&item.path) || item.version.is_empty() { return Err("运行组件路径无效".into()); }
        }
        Ok(value)
    }
    fn component(&self,root:&Path,name:&str)->Result<PathBuf,String> {
        let entry=self.components.get(name).ok_or("运行组件缺失")?;
        let path=checked(root,&root.join(&entry.path))?;
        let directory=matches!(name,"webview2"|"e5"|"minilm");
        let prefix=format!("{}/",entry.path);
        let files:Vec<_>=self.files.iter().filter(|(name,_)| if directory {name.starts_with(&prefix)} else {name.as_str()==entry.path.as_str()}).collect();
        if files.is_empty() || !(if directory {path.is_dir()} else {path.is_file()}) { return Err("运行组件不完整".into()); }
        Ok(path)
    }
}

#[cfg(windows)]
fn hash_file(path:&Path)->Result<String,String> {
    use std::ffi::c_void;
    use std::io::Read;
    #[link(name="bcrypt")]
    extern "system" {
        fn BCryptOpenAlgorithmProvider(handle:*mut *mut c_void,name:*const u16,implementation:*const u16,flags:u32)->i32;
        fn BCryptGetProperty(handle:*mut c_void,name:*const u16,output:*mut u8,bytes:u32,result:*mut u32,flags:u32)->i32;
        fn BCryptCreateHash(algorithm:*mut c_void,hash:*mut *mut c_void,object:*mut u8,bytes:u32,secret:*const u8,secret_bytes:u32,flags:u32)->i32;
        fn BCryptHashData(hash:*mut c_void,input:*const u8,bytes:u32,flags:u32)->i32;
        fn BCryptFinishHash(hash:*mut c_void,output:*mut u8,bytes:u32,flags:u32)->i32;
        fn BCryptDestroyHash(hash:*mut c_void)->i32;
        fn BCryptCloseAlgorithmProvider(handle:*mut c_void,flags:u32)->i32;
    }
    let wide=|value:&str| value.encode_utf16().chain(Some(0)).collect::<Vec<u16>>();
    let mut algorithm=std::ptr::null_mut();let mut hash=std::ptr::null_mut();
    let mut object=Vec::<u8>::new();
    let result=(|| unsafe {
        if BCryptOpenAlgorithmProvider(&mut algorithm,wide("SHA256").as_ptr(),std::ptr::null(),0)!=0 { return Err("摘要服务不可用".into()); }
        let mut size=0u32;let mut returned=0;
        if BCryptGetProperty(algorithm,wide("ObjectLength").as_ptr(),&mut size as *mut _ as _,4,&mut returned,0)!=0 || returned!=4 || size==0 || size>1024*1024 {
            return Err("摘要对象不可用".into());
        }
        object.resize(size as usize,0);
        if BCryptCreateHash(algorithm,&mut hash,object.as_mut_ptr(),size,std::ptr::null(),0,0)!=0 { return Err("摘要对象创建失败".into()); }
        let mut input=File::open(path).map_err(|_|"运行文件不可读")?;let mut buffer=vec![0u8;1024*1024];
        loop { let count=input.read(&mut buffer).map_err(|_|"运行文件读取失败")?;if count==0 {break;}
            if BCryptHashData(hash,buffer.as_ptr(),count as u32,0)!=0 { return Err("运行文件摘要失败".into()); }
        }
        let mut digest=[0u8;32];
        if BCryptFinishHash(hash,digest.as_mut_ptr(),32,0)!=0 {return Err("运行文件摘要未完成".into());}
        Ok(digest.iter().map(|byte|format!("{byte:02x}")).collect())
    })();
    unsafe { if !hash.is_null(){BCryptDestroyHash(hash);} if !algorithm.is_null(){BCryptCloseAlgorithmProvider(algorithm,0);} }
    result
}
#[cfg(not(windows))]
fn hash_file(_: &Path)->Result<String,String>{Err("当前运行组件仅支持Windows".into())}

pub(crate) struct DesktopHandle(pub Mutex<Option<DesktopRuntime>>);
pub(crate) fn startup_error(message: &str) {
    #[cfg(windows)] {
        #[link(name="user32")]
        extern "system" {fn MessageBoxW(parent:*mut std::ffi::c_void,text:*const u16,title:*const u16,flags:u32)->i32;}
        let text=format!("{message}。请检查安装文件和目录权限后重新打开。").encode_utf16().chain(Some(0)).collect::<Vec<_>>();
        let title="BiliNote启动未完成".encode_utf16().chain(Some(0)).collect::<Vec<_>>();
        unsafe {MessageBoxW(std::ptr::null_mut(),text.as_ptr(),title.as_ptr(),0x10);}
    }
    #[cfg(not(windows))] eprintln!("BiliNote启动未完成：{message}");
}
pub(crate) struct DesktopRuntime { backend:owned::Process,agent:owned::Process,_ownership:File }
impl DesktopRuntime {
    pub(crate) fn start(app:&tauri::AppHandle)->Result<Self,String> {
        let root=std::env::current_exe().map_err(|_|"应用路径不可用")?.parent().ok_or("安装根缺失")?.to_path_buf();
        let manifest=RuntimeManifest::load(&root)?;
        if !manifest.files.contains_key("BiliNoteBackend.exe") {return Err("后端运行文件未登记".into());}
        let python=manifest.component(&root,"python")?;let config=manifest.component(&root,"agent_config")?;
        let webview=manifest.component(&root,"webview2")?;
        for name in ["node","filesystem","e5","minilm","ffmpeg","ffprobe"] {manifest.component(&root,name)?;}
        for port in [8483,2025] {
            let address:std::net::SocketAddr=format!("127.0.0.1:{port}").parse().unwrap();
            if std::net::TcpStream::connect_timeout(&address,Duration::from_millis(300)).is_ok() {return Err("应用服务端口已占用，请处理后重新打开".into());}
        }
        let data=checked(&root,&root.join("data"))?;
        for name in ["backend","learning-agent","webview","diagnostics/desktop","temp","cache"] {
            std::fs::create_dir_all(checked(&root,&data.join(name))?).map_err(|_|"安装数据目录不可写")?;
        }
        let mut options=OpenOptions::new();options.read(true).write(true).create(true);
        #[cfg(windows)] {use std::os::windows::fs::OpenOptionsExt;options.share_mode(0);}
        let ownership=options.open(checked(&root,&data.join("runtime.lock"))?).map_err(|_|"应用资料正在使用")?;
        std::env::set_var("BILINOTE_PROFILE","production");
        std::env::set_var("BILINOTE_INSTALL_ROOT",&root);
        std::env::set_var("BACKEND_PORT","8483");
        std::env::set_var("WEBVIEW2_BROWSER_EXECUTABLE_FOLDER",webview);
        std::env::set_var("WEBVIEW2_USER_DATA_FOLDER",data.join("webview"));
        crate::project_diagnostics::initialize(data.join("diagnostics/desktop"))?;
        let key=crate::desktop_close::new_session_key()?;
        let environment=vec![("BILINOTE_PROFILE","production".into()),("BILINOTE_INSTALL_ROOT",root.to_string_lossy().into_owned()),
            ("BILINOTE_DESKTOP_SESSION",key.clone()),("BILINOTE_NOTE_STORAGE","repository-v1".into()),
            ("BACKEND_HOST","127.0.0.1".into()),("BACKEND_PORT","8483".into()),("BILINOTE_AGENT_URL","http://127.0.0.1:2025".into()),
            ("PYTHONUTF8","1".into()),("PYTHONIOENCODING","utf-8".into()),("PYTHONDONTWRITEBYTECODE","1".into()),
            ("PYTHONUNBUFFERED","1".into()),("PYTHONASYNCIODEBUG","".into()),("BILINOTE_DESKTOP_DIAGNOSTICS","1".into()),
            ("LANGSMITH_TRACING","false".into()),("LANGCHAIN_TRACING_V2","false".into()),
            ("TEMP",data.join("temp").to_string_lossy().into_owned()),("TMP",data.join("temp").to_string_lossy().into_owned()),
            ("FFMPEG_BIN_PATH",manifest.component(&root,"ffmpeg")?.to_string_lossy().into_owned())];
        let sink=|service:&'static str| {let app=app.clone();Arc::new(move |event:&str,category:&str|crate::project_diagnostics::push(&app,service,event,category,None)) as DiagnosticSink};
        crate::project_diagnostics::push(app,"agent","starting","none",None);
        let agent=owned::Process::spawn(&python,&["-B".into(),"-X".into(),"utf8".into(),"-m".into(),"langgraph_cli".into(),"dev".into(),
            "--host".into(),"127.0.0.1".into(),"--port".into(),"2025".into(),"--no-browser".into(),"--no-reload".into(),
            "--allow-blocking".into(),"--config".into(),config.to_string_lossy().into_owned()],&data.join("learning-agent"),&environment,sink("agent"))?;
        crate::project_diagnostics::push(app,"backend","starting","none",None);
        let backend=owned::Process::spawn(&checked(&root,&root.join("BiliNoteBackend.exe"))?,&[],&data.join("backend"),&environment,sink("backend"))?;
        crate::desktop_close::set_session(app,key);
        Ok(Self{backend,agent,_ownership:ownership})
    }
    pub(crate) fn webview_dir()->Result<PathBuf,String> {
        let root=std::env::current_exe().map_err(|_|"应用路径不可用")?.parent().ok_or("安装根缺失")?.to_path_buf();
        checked(&root,&root.join("data/webview"))
    }
    pub(crate) fn stop(&mut self,app:&tauri::AppHandle) {
        self.backend.interrupt();self.agent.interrupt();
        let deadline=Instant::now()+Duration::from_secs(15);
        while Instant::now()<deadline && (!self.backend.exited() || !self.agent.exited()) {std::thread::sleep(Duration::from_millis(30));}
        for (name,process) in [("backend",&self.backend),("agent",&self.agent)] {
            if let Some(code)=process.exit_code(){crate::project_diagnostics::push(app,name,"exited","none",Some(code));}
        }
    }
    pub(crate) fn watch(app:tauri::AppHandle) {
        std::thread::spawn(move|| {let(mut backend,mut agent)=(false,false);loop {
            std::thread::sleep(Duration::from_millis(500));let Some(state)=app.try_state::<DesktopHandle>() else{break};
            let Ok(guard)=state.0.lock()else{break};let Some(runtime)=guard.as_ref()else{break};
            for (name,process,logged) in [("backend",&runtime.backend,&mut backend),("agent",&runtime.agent,&mut agent)] {
                if !*logged {if let Some(code)=process.exit_code(){crate::project_diagnostics::push(&app,name,"exited","none",Some(code));
                    if name=="backend" {let _=app.emit("backend-terminated",Some(code));}*logged=true;}}
            }
            if backend&&agent{break;}
        }});
    }
}

#[cfg(all(test, windows))]
mod tests {
    use super::*;
    fn fixture() -> PathBuf {
        let base=PathBuf::from(std::env::var("NOTE_DESKTOP_TEST_ROOT").expect("必须指定合成根"));
        let expected=Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().parent().unwrap()
            .join(".planning/learning-agent-implementation-20261019-001/learning-teaching-acceptance-20261031-001/fixtures/production-250-synthetic-001");
        assert!(base.is_absolute() && base.starts_with(expected) && !base.components().any(|v|matches!(v,std::path::Component::ParentDir)));
        let root=base.join(format!("runtime-{}",std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));
        std::fs::create_dir_all(&root).unwrap();root
    }
    #[test]
    fn 原生摘要按真实字节核对包括空文件() {
        let root=fixture();let path=root.join("sample.bin");std::fs::write(&path,b"abc").unwrap();
        assert_eq!(hash_file(&path).unwrap(),"ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
        std::fs::write(&path,b"").unwrap();
        assert_eq!(hash_file(&path).unwrap(),"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
    }
    #[test]
    fn 运行清单拒绝越界和用户资料路径() {
        for value in ["../outside","data/owned","C:/outside","/absolute","runtime/../owned","runtime\\owned"] {assert!(!relative(value));}
        assert!(relative("learning-agent/app/entry.py"));
        let root=fixture();assert!(checked(&root,&root.join("../outside")).is_err());
    }
    #[test]
    fn 未准备或项目身份不能作为正式运行清单() {
        let root=fixture();assert!(RuntimeManifest::load(&root).is_err());
        std::fs::write(root.join("runtime-manifest.json"),r#"{"format":"bilinote-runtime-v1","profile":"development","app_version":"2.5.0","components":{},"files":{}}"#).unwrap();
        assert!(RuntimeManifest::load(&root).is_err());
    }
    #[test]
    fn 正式组件与后端全清单按摘要核对() {
        let root=fixture();
        let mut files=serde_json::Map::new();let mut components=serde_json::Map::new();
        for name in ["python","agent_config","node","filesystem","webview2","e5","minilm","ffmpeg","ffprobe"] {
            let directory=matches!(name,"webview2"|"e5"|"minilm");
            let component=format!("runtime/{name}");
            let path=if directory {format!("{component}/fixture.bin")} else {component.clone()};
            let target=root.join(&path);std::fs::create_dir_all(target.parent().unwrap()).unwrap();std::fs::write(&target,b"abc").unwrap();
            files.insert(path,serde_json::json!({"bytes":3,"sha256":hash_file(&target).unwrap()}));
            components.insert(name.into(),serde_json::json!({"path":component,"version":"synthetic"}));
        }
        std::fs::write(root.join("runtime-manifest.json"),serde_json::json!({"format":"bilinote-runtime-v1","profile":"production",
            "app_version":"2.5.0","components":components,"files":files}).to_string()).unwrap();
        assert!(RuntimeManifest::load(&root).unwrap().component(&root,"e5").unwrap().is_dir());
        std::fs::write(root.join("runtime/python"),b"changed").unwrap();
        assert!(RuntimeManifest::load(&root).is_err());
    }
    #[test]
    #[cfg(not(feature="project-desktop"))]
    fn 安装可写探针只在数据根且保留同名原件() {
        let root=fixture();let data=root.join("data");std::fs::create_dir(&data).unwrap();
        assert!(crate::analyze_install_path(&root.join("app.exe")).parent_writable);
        assert!(!root.join(".bilinote_write_probe").exists());
        let probe=data.join(".bilinote_write_probe");std::fs::write(&probe,b"owned-before").unwrap();
        assert!(!crate::analyze_install_path(&root.join("app.exe")).parent_writable);
        assert_eq!(std::fs::read(probe).unwrap(),b"owned-before");
    }
}
