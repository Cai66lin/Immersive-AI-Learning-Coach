//! 与界面库分离的退出状态机，可独立测试而不加载系统原生对话框。

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Phase { Idle, Waiting(u64), FrontPrompt(u64), NativePrompt(u64), Allowed }

pub struct CloseState { serial: u64, pub phase: Phase, restart: bool }
impl Default for CloseState {
    fn default() -> Self { Self { serial: 0, phase: Phase::Idle, restart: false } }
}
impl CloseState {
    pub fn request(&mut self) -> Option<u64> {
        if self.phase != Phase::Idle { return None; }
        self.serial += 1;
        self.phase = Phase::Waiting(self.serial);
        Some(self.serial)
    }
    pub fn waiting(&self, attempt: u64) -> bool { self.phase == Phase::Waiting(attempt) }
    pub fn request_restart(&mut self) -> Option<u64> {
        let attempt = self.request()?;
        self.restart = true;
        Some(attempt)
    }
    pub fn restart_after_save(&self) -> bool { self.allowed() && self.restart }
    pub fn allowed(&self) -> bool { self.phase == Phase::Allowed }
    pub fn front_prompt(&mut self, attempt: u64) -> bool {
        if !self.waiting(attempt) { return false; }
        self.phase = Phase::FrontPrompt(attempt); true
    }
    pub fn native_prompt(&mut self, attempt: u64) -> bool {
        if !self.waiting(attempt) { return false; }
        self.phase = Phase::NativePrompt(attempt); true
    }
    pub fn matches(&self, attempt: u64) -> bool {
        matches!(self.phase, Phase::Waiting(id) | Phase::FrontPrompt(id) | Phase::NativePrompt(id) if id == attempt)
    }
    pub fn saved(&mut self, attempt: u64) -> bool {
        if !self.waiting(attempt) { return false; }
        self.phase = Phase::Allowed; true
    }
    pub fn discard(&mut self, attempt: u64) -> bool {
        if !self.matches(attempt) { return false; }
        self.restart = false;
        self.phase = Phase::Allowed; true
    }
    pub fn cancel(&mut self, attempt: u64) -> bool {
        if !self.matches(attempt) { return false; }
        self.restart = false;
        self.phase = Phase::Idle; true
    }
    pub fn retry(&mut self, attempt: u64) -> Option<u64> {
        if self.phase != Phase::FrontPrompt(attempt) { return None; }
        self.phase = Phase::Idle;
        self.request()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn 重复关闭不能重入保存成功才允许退出() {
        let mut state = CloseState::default();
        let id = state.request().unwrap();
        assert!(state.request().is_none());
        assert!(!state.allowed());
        assert!(state.saved(id));
        assert!(state.allowed());
    }
    #[test]
    fn 取消重试与旧确认互不污染() {
        let mut state = CloseState::default();
        let old = state.request().unwrap();
        assert!(state.front_prompt(old));
        let new = state.retry(old).unwrap();
        assert!(new > old);
        assert!(!state.saved(old));
        assert!(!state.cancel(old));
        assert!(state.cancel(new));
        assert_eq!(state.phase, Phase::Idle);
    }
    #[test]
    fn 超时与前端失败只能取得一个确认界面() {
        let mut state = CloseState::default();
        let id = state.request().unwrap();
        assert!(state.native_prompt(id));
        assert!(!state.front_prompt(id));
        assert!(!state.saved(id));
        assert!(state.discard(id));
    }
    #[test]
    fn 重启复用保存门禁且取消或放弃时不重启() {
        let mut state = CloseState::default();
        let first = state.request_restart().unwrap();
        assert!(!state.restart_after_save());
        assert!(state.request_restart().is_none());
        assert!(state.front_prompt(first));
        let second = state.retry(first).unwrap();
        assert!(!state.saved(first));
        assert!(state.saved(second));
        assert!(state.restart_after_save());
        for discard in [false, true] {
            let mut state = CloseState::default();
            let id = state.request_restart().unwrap();
            assert!(if discard {state.discard(id)} else {state.cancel(id)});
            assert!(!state.restart_after_save());
            if !discard { let close = state.request().unwrap(); assert!(state.saved(close)); assert!(!state.restart_after_save()); }
        }
    }
}
