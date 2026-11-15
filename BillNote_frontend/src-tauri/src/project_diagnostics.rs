//! 两服务共用安全诊断；未知标准流只丢弃，不以黑名单猜测业务内容。
use serde::{Deserialize, Serialize};
use std::collections::VecDeque;
use std::fs::{self, File, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};
use std::time::{SystemTime, UNIX_EPOCH};
use tauri::Emitter;

const HEADER: &[u8] = b"BILINOTE_SAFE_DIAGNOSTICS_V1\n";
const KEEP_MS: u64 = 7 * 24 * 60 * 60 * 1000;
const TOTAL_LIMIT: u64 = 20 * 1024 * 1024;
const FILE_LIMIT: u64 = 1024 * 1024;
const RECENT: usize = 400;
fn now() -> u64 { SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis() as u64 }

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Entry {
    pub seq: u64, pub ts: u64, pub service: String, pub event: String,
    pub category: String, pub exit_code: Option<u32>,
}
fn service(value: &str) -> bool { matches!(value, "backend" | "agent") }
use crate::desktop_runtime::{safe_event as event, safe_category as category};
pub use crate::desktop_runtime::SafeLines;

fn safe(entry: &Entry) -> bool { service(&entry.service) && event(&entry.event) && category(&entry.category) && (entry.exit_code.is_none() || entry.event == "exited") }
fn regular(path: &Path) -> bool {
    let Ok(info) = fs::symlink_metadata(path) else { return false; };
    #[cfg(windows)] { use std::os::windows::fs::MetadataExt; if info.file_attributes() & 0x400 != 0 { return false; } }
    info.is_file() && !info.file_type().is_symlink()
}

struct Recorder { root: PathBuf, current: Option<PathBuf>, limit: u64 }
impl Recorder {
    fn new(root: PathBuf) -> std::io::Result<Self> {
        for parent in root.ancestors() {
            if let Ok(info) = fs::symlink_metadata(parent) {
                #[cfg(windows)] { use std::os::windows::fs::MetadataExt; if info.file_attributes() & 0x400 != 0 { return Err(std::io::ErrorKind::PermissionDenied.into()); } }
                if info.file_type().is_symlink() { return Err(std::io::ErrorKind::PermissionDenied.into()); }
            }
        }
        fs::create_dir_all(&root)?;
        Ok(Self { root, current: None, limit: TOTAL_LIMIT })
    }
    fn owned(&self) -> std::io::Result<Vec<(u64, PathBuf, u64)>> {
        for parent in self.root.ancestors() {
            if let Ok(info) = fs::symlink_metadata(parent) {
                #[cfg(windows)] { use std::os::windows::fs::MetadataExt; if info.file_attributes() & 0x400 != 0 { return Err(std::io::ErrorKind::PermissionDenied.into()); } }
                if info.file_type().is_symlink() { return Err(std::io::ErrorKind::PermissionDenied.into()); }
            }
        }
        let mut result = Vec::new();
        for item in fs::read_dir(&self.root)? {
            let path = item?.path();
            let Some(name) = path.file_name().and_then(|v| v.to_str()) else { continue; };
            let Some(body) = name.strip_prefix("bilinote-safe-v1-").and_then(|v| v.strip_suffix(".jsonl")) else { continue; };
            let pieces: Vec<_> = body.split('-').collect();
            if pieces.len() != 2 || pieces.iter().any(|s| s.is_empty() || !s.bytes().all(|c| c.is_ascii_digit())) || !regular(&path) { continue; }
            let Ok(ts) = pieces[0].parse::<u64>() else { continue; };
            let size = fs::metadata(&path)?.len();
            if size > FILE_LIMIT + 2048 { return Err(std::io::ErrorKind::InvalidData.into()); }
            let mut header = vec![0; HEADER.len()];
            if File::open(&path)?.read_exact(&mut header).is_err() || header != HEADER { continue; }
            result.push((ts, path, size));
        }
        result.sort_by(|a,b| a.0.cmp(&b.0).then(a.1.cmp(&b.1)));
        Ok(result)
    }
    fn rotate(&mut self, timestamp: u64) -> std::io::Result<()> {
        let files = self.owned()?;
        let mut total: u64 = files.iter().map(|v| v.2).sum();
        for (ts, path, bytes) in files {
            if timestamp.saturating_sub(ts) >= KEEP_MS || total > self.limit {
                // 精确命名及格式头共同登记所有权；未知文件和重解析点始终保留。
                fs::remove_file(&path)?;
                total = total.saturating_sub(bytes);
                if self.current.as_ref() == Some(&path) { self.current = None; }
            }
        }
        Ok(())
    }
    fn recent(&self) -> std::io::Result<VecDeque<Entry>> {
        let mut entries = VecDeque::new();
        for (_,path,_) in self.owned()? {
            for line in BufReader::new(File::open(path)?).lines().skip(1) {
                let line = line?;
                if line.len() > 1024 { continue; }
                if let Ok(entry) = serde_json::from_str::<Entry>(&line) {
                    if safe(&entry) { entries.push_back(entry); if entries.len() > RECENT { entries.pop_front(); } }
                }
            }
        }
        Ok(entries)
    }
    fn append(&mut self, entry: &Entry) -> std::io::Result<()> {
        self.rotate(entry.ts)?;
        let encoded = serde_json::to_vec(entry)?;
        if encoded.len() > 1024 || !safe(entry) { return Err(std::io::ErrorKind::InvalidData.into()); }
        let reusable = self.current.as_ref().filter(|p| regular(p)).and_then(|p| fs::metadata(p).ok()).is_some_and(|m| m.len() + encoded.len() as u64 + 1 <= FILE_LIMIT);
        if !reusable {
            let path = self.root.join(format!("bilinote-safe-v1-{}-{}.jsonl",entry.ts,entry.seq));
            let mut output = OpenOptions::new().write(true).create_new(true).open(&path)?;
            output.write_all(HEADER)?;
            self.current = Some(path);
        }
        let mut output = OpenOptions::new().append(true).open(self.current.as_ref().unwrap())?;
        output.write_all(&encoded)?; output.write_all(b"\n")?; output.flush()?;
        self.rotate(entry.ts)
    }
}

#[derive(Default)]
struct State { entries: VecDeque<Entry>, serial: u64, recorder: Option<Recorder>, storage_failed: bool }
static STATE: OnceLock<Mutex<State>> = OnceLock::new();
fn state() -> &'static Mutex<State> { STATE.get_or_init(|| Mutex::new(State::default())) }
pub fn initialize(root: PathBuf) -> Result<(), String> {
    let mut recorder = Recorder::new(root).map_err(|_| "安全诊断存储不可用")?;
    recorder.rotate(now()).map_err(|_| "安全诊断轮转未完成")?;
    let entries = recorder.recent().map_err(|_| "安全诊断读取未完成")?;
    let mut state = state().lock().map_err(|_| "安全诊断状态不可用")?;
    state.serial = entries.iter().map(|entry| entry.seq).max().unwrap_or(0);
    state.entries = entries; state.recorder = Some(recorder); state.storage_failed = false;
    Ok(())
}
pub fn push(app: &tauri::AppHandle, source: &str, code: &str, reason: &str, exit_code: Option<u32>) {
    if !service(source) || !event(code) || !category(reason) { return; }
    let Ok(mut state) = state().lock() else { return; };
    if code == "exited" && state.entries.iter().rev().find(|entry| entry.service == source && matches!(entry.event.as_str(),"starting"|"ready"|"stopping"|"exited"))
        .is_some_and(|entry| entry.event == code && entry.exit_code == exit_code) { return; }
    state.serial += 1;
    let entry = Entry { seq: state.serial, ts: now(), service: source.into(), event: code.into(), category: reason.into(), exit_code };
    if !safe(&entry) { return; }
    let failed = state.recorder.as_mut().is_some_and(|recorder| recorder.append(&entry).is_err());
    state.entries.push_back(entry.clone());
    if state.entries.len() > RECENT { state.entries.pop_front(); }
    let _ = app.emit("project-diagnostic", &entry);
    if failed && !state.storage_failed {
        state.serial += 1;
        let warning = Entry { seq:state.serial,ts:now(),service:source.into(),event:"request_failed".into(),category:"diagnostic_unavailable".into(),exit_code:None };
        state.entries.push_back(warning.clone());
        if state.entries.len()>RECENT { state.entries.pop_front(); }
        let _ = app.emit("project-diagnostic", &warning);
    }
    state.storage_failed = failed;
}

#[cfg(test)]
mod tests {
    use super::*;
    fn fixture() -> PathBuf {
        let base = PathBuf::from(std::env::var("NOTE_DESKTOP_TEST_ROOT").expect("必须提供本批合成测试根"));
        let expected = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().parent().unwrap()
            .join(".planning/learning-agent-implementation-20261019-001/learning-teaching-acceptance-20261031-001/fixtures/production-250-synthetic-001");
        assert!(base.is_absolute() && base.starts_with(expected) && !base.components().any(|v| matches!(v,std::path::Component::ParentDir)));
        base.join(format!("diagnostics-{}-{}",std::process::id(),SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos()))
    }
    fn entry(seq: u64,ts: u64) -> Entry { Entry { seq,ts,service:"backend".into(),event:"ready".into(),category:"none".into(),exit_code:None } }

    #[test]
    fn 分块与尾部仅接受固定字段且排除原始正文() {
        let mut parser=SafeLines::default();let mut accepted=Vec::new();
        let text="合成正文与密钥\nBILINOTE_DIAG_V1 {\"event\":\"ready\",\"category\":\"none\",\"body\":\"synthetic-private\"}\nBILINOTE_DIAG_V1 {\"event\":\"ready\",\"category\":\"none\"}";
        for chunk in text.as_bytes().chunks(3) { parser.feed(chunk,|a,b|accepted.push((a.to_string(),b.to_string()))); }
        parser.finish(|a,b|accepted.push((a.to_string(),b.to_string())));
        assert_eq!(accepted,vec![("ready".to_string(),"none".to_string())]);
    }
    #[test]
    fn 无换行超长输出不占无限缓冲且后续安全事件可继续() {
        let mut parser=SafeLines::default();let mut accepted=0;
        parser.feed(&vec![b'x';32*1024],|_,_|accepted+=1);
        assert!(parser.bytes.len()<=1024);
        parser.feed(b"\nBILINOTE_DIAG_V1 {\"event\":\"ready\",\"category\":\"none\"}\n",|_,_|accepted+=1);
        assert_eq!(accepted,1);
    }
    #[test]
    fn 安全记录重开保持且不读取无关文件() {
        let root=fixture();let mut writer=Recorder::new(root.clone()).unwrap();
        writer.append(&entry(1,1000)).unwrap();
        fs::write(root.join("foreign.log"),"synthetic-private").unwrap();
        let reopened=Recorder::new(root).unwrap();let records=reopened.recent().unwrap();
        assert_eq!(records.len(),1);assert_eq!(records[0].event,"ready");
    }
    #[test]
    fn 七天轮转只清本功能登记文件() {
        let root=fixture();let mut writer=Recorder::new(root.clone()).unwrap();
        writer.append(&entry(1,1000)).unwrap();let old=writer.current.clone().unwrap();
        let unrelated=root.join("bilinote-safe-v1-1-1.jsonl");fs::write(&unrelated,"not-owned").unwrap();
        writer.append(&entry(2,1000+KEEP_MS)).unwrap();
        assert!(!old.exists());assert_eq!(fs::read_to_string(unrelated).unwrap(),"not-owned");
    }
    #[test]
    fn 合计容量按文件计数且未知文件保留() {
        let root=fixture();let mut writer=Recorder::new(root.clone()).unwrap();writer.limit=500;
        fs::write(root.join("foreign.bin"),vec![0;1000]).unwrap();
        for seq in 1..30 { writer.append(&entry(seq,1000+seq)).unwrap(); }
        assert!(writer.owned().unwrap().iter().map(|v|v.2).sum::<u64>()<=500);
        assert_eq!(fs::metadata(root.join("foreign.bin")).unwrap().len(),1000);
        assert_eq!(TOTAL_LIMIT,20*1024*1024);
    }
    #[test]
    fn 已登记文件中的额外字段不作为安全事件回放() {
        let root=fixture();let mut writer=Recorder::new(root).unwrap();writer.append(&entry(1,1000)).unwrap();
        let path=writer.current.clone().unwrap();
        let mut output=OpenOptions::new().append(true).open(path).unwrap();
        output.write_all(b"{\"seq\":2,\"ts\":1000,\"service\":\"backend\",\"event\":\"ready\",\"category\":\"none\",\"exit_code\":null,\"body\":\"synthetic\"}\n").unwrap();
        assert_eq!(writer.recent().unwrap().len(),1);
    }
}
#[tauri::command]
pub fn project_diagnostic_snapshot() -> Vec<Entry> {
    if !cfg!(feature="project-desktop") { return Vec::new(); }
    state().lock().map(|s| s.entries.iter().cloned().collect()).unwrap_or_default()
}

