from app.services.runtime_activity import activity_guard


@activity_guard("CUDA 运行库检测")
def is_cuda_available() -> bool:
    """当前是否可用 GPU 做本地转写推理。

    以实际推理引擎 ctranslate2（fast-whisper 底层）为准：
    ctranslate2.get_cuda_device_count() > 0 即认为 CUDA 可用。
    不再依赖 torch —— 本项目不装 torch（fast-whisper 走 ctranslate2），
    旧的 torch.cuda.is_available() 探测在无 torch 时会恒为 False，导致监控误报
    “CUDA 不可用”，实际 3060 等独显完全可用。
    """
    try:
        import ctranslate2

        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


@activity_guard("运行库检测")
def is_torch_installed() -> bool:
    """仅供展示/诊断：环境里是否装有 torch（本项目通常不装）。"""
    try:
        import torch

        return True
    except ImportError:
        return False


@activity_guard("显卡子进程检测")
def get_gpu_info() -> dict:
    """轻量读取第一张 NVIDIA 显卡的名称与驱动版本（供监控展示）。

    通过 nvidia-smi 查询；任何失败都静默返回空字段，不影响主流程。
    """
    name = None
    driver = None
    try:
        import shutil
        import subprocess

        exe = shutil.which("nvidia-smi") or "nvidia-smi"
        result = subprocess.run(
            [exe, "--query-gpu=name,driver_version", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0 and result.stdout.strip():
            parts = result.stdout.strip().splitlines()[0].split(",")
            if len(parts) >= 2:
                name = parts[0].strip() or None
                driver = parts[1].strip() or None
    except Exception:
        pass
    return {"name": name, "driver": driver}
