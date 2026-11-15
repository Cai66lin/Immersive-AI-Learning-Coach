//! 只覆盖一次 Path，其他变量沿用父进程继承；备用目录不抢占用户顺序。

use std::collections::HashSet;
use std::env;
use std::ffi::{OsStr, OsString};
use std::path::PathBuf;

pub fn merge_path(current: &OsStr, additional: &[String]) -> Result<OsString, String> {
    let mut seen = HashSet::new();
    let paths = env::split_paths(current)
        .chain(additional.iter().map(PathBuf::from))
        .filter(|path| {
            if path.as_os_str().is_empty() { return false; }
            #[cfg(windows)]
            let key = OsString::from(path.to_string_lossy().replace('/', "\\").trim_end_matches('\\').to_lowercase());
            #[cfg(not(windows))]
            let key = path.as_os_str().to_os_string();
            seen.insert(key)
        });
    env::join_paths(paths).map_err(|error| format!("无法构造启动 Path：{error}"))
}

pub fn inherited_path(additional: &[String]) -> Result<OsString, String> {
    // Windows 原生读取兼容 Path／PATH，避免大小写敏感映射丢失原值。
    merge_path(&env::var_os("PATH").unwrap_or_default(), additional)
}

pub fn configure_sidecar(command: tauri_plugin_shell::process::Command, additional: &[String])
    -> Result<tauri_plugin_shell::process::Command, String> {
    Ok(command.env("PATH", inherited_path(additional)?))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn inherited_order_unicode_and_repeated_merge() {
        let original = env::join_paths([PathBuf::from("D:/中文 工具/bin"), PathBuf::from("D:/首选/bin")]).unwrap();
        let extra = vec!["D:/首选/bin".into(), "C:/备用/bin".into()];
        let value = merge_path(&original, &extra).unwrap();
        assert_eq!(env::split_paths(&value).count(), 3);
        assert_eq!(env::split_paths(&value).next().unwrap(), PathBuf::from("D:/中文 工具/bin"));
        assert_eq!(merge_path(&value, &extra).unwrap(), value);
    }

    #[cfg(windows)]
    #[test]
    fn case_aliases_cannot_duplicate_directories() {
        let value = merge_path(OsStr::new("D:\\Tools\\bin;d:\\tools\\bin\\"), &["C:\\备用".into()]).unwrap();
        assert_eq!(env::split_paths(&value).count(), 2);
    }

    #[cfg(windows)]
    #[test]
    fn actual_tauri_child_preserves_mixed_case_path_and_other_variables() {
        use tauri_plugin_shell::{process::CommandEvent, ShellExt};
        // 单独串行执行，只改测试进程环境，不触及用户桌面实例。
        let old_path = env::var_os("PATH");
        let old_marker = env::var_os("BILINOTE_PATH_TEST");
        struct Restore(Option<OsString>, Option<OsString>);
        impl Drop for Restore {
            fn drop(&mut self) {
                match &self.0 { Some(value) => env::set_var("PATH", value), None => env::remove_var("PATH") }
                match &self.1 { Some(value) => env::set_var("BILINOTE_PATH_TEST", value), None => env::remove_var("BILINOTE_PATH_TEST") }
            }
        }
        let restore = Restore(old_path, old_marker);
        env::set_var("Path", "D:\\software\\ffmpeg\\bin;D:\\中文 空格\\bin");
        env::set_var("BILINOTE_PATH_TEST", "保留");
        let extra = vec!["C:\\备用\\bin".into()];
        let expected = inherited_path(&extra).unwrap();
        let python = env::var_os("BILINOTE_TEST_PYTHON").expect("测试须指定隔离 Python 的绝对路径");
        let mut context = tauri::generate_context!();
        context.config_mut().app.windows.clear();
        context.config_mut().identifier = "local.bilinote.path-regression".into();
        let app = tauri::Builder::default().any_thread().plugin(tauri_plugin_shell::init()).build(context).unwrap();
        let command = configure_sidecar(app.shell().command(python).args(["-X", "utf8", "-c",
            "import os; print(os.environ['PATH']); print(os.environ['BILINOTE_PATH_TEST'])"]), &extra).unwrap();
        let result = tauri::async_runtime::block_on(async move {
            let (mut events, _child) = command.spawn().unwrap();
            let mut output = Vec::new();
            while let Some(event) = events.recv().await {
                match event {
                    CommandEvent::Stdout(line) => output.push(String::from_utf8(line).unwrap()),
                    CommandEvent::Terminated(status) => { assert_eq!(status.code, Some(0)); break; },
                    CommandEvent::Error(error) => panic!("子进程错误：{error}"),
                    _ => {},
                }
            }
            output
        });
        drop(restore);
        assert_eq!(result[0].trim_end_matches(['\r', '\n']), expected.to_str().unwrap());
        assert_eq!(result[1].trim_end_matches(['\r', '\n']), "保留");
    }
}
