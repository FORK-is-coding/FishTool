"""
视频抽帧与 2×2 故事板合成工具。

核心职责：
- 发现系统可用 ffmpeg（仅允许名为 ffmpeg / ffmpeg.exe 的合法可执行文件，防命令注入）；
- 使用 ``subprocess.Popen`` 参数数组 + 异步轮询执行 2 fps 抽帧（严禁 shell=True，
  兼容 Windows SelectorEventLoop）；
- 抽帧完成后立即删除原下载视频文件，仅保留压缩帧图用于证据回溯；
- 使用 Pillow 将每 4 帧（2 秒区间）拼为带 ``[mm:ss.s]`` 时间水印的 2×2 故事板；
  尾页不足 4 帧时用深灰占位格并标明 ``EMPTY``，避免模型误判画面；
- 提供安全的缓存目录管理与 7 天过期自动清理。
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.config import config as runtime_config
from core.exceptions import BiliOpsException
from core.logger import get_logger

logger = get_logger(__name__)

_TASK_KEY_RE = re.compile(r"^[0-9a-fA-F]{16,64}$")
_FRAME_NAME_RE = re.compile(r"^(?:frame|board)_\d{6}\.jpg$")
CACHE_RETENTION_DAYS = 7


def get_video_cache_root() -> Path:
    """基于 runtime_config.base_dir 返回绝对缓存根目录（兼容 frozen exe 环境）。"""
    root = (Path(runtime_config.base_dir) / "data" / "cache" / "video_analysis").resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def resolve_task_cache_dir(task_key: str) -> Path:
    """解析并校验任务缓存目录，确保严格位于 cache_root 内。"""
    if not _TASK_KEY_RE.fullmatch(task_key or ""):
        raise BiliOpsException("非法任务标识")
    cache_root = get_video_cache_root()
    target = (cache_root / task_key).resolve()
    if target == cache_root or not target.is_relative_to(cache_root):
        raise BiliOpsException("非法缓存路径")
    return target


def resolve_frame_file(task_key: str, frame_name: str) -> Path:
    """安全定位单张帧图片或故事板图片，防止路径穿越。"""
    if not _FRAME_NAME_RE.fullmatch(frame_name or ""):
        raise FileNotFoundError("非法帧文件名")
    task_dir = resolve_task_cache_dir(task_key)
    file_path = (task_dir / frame_name).resolve()
    if not file_path.is_relative_to(task_dir):
        raise FileNotFoundError("非法帧路径")
    if not file_path.is_file():
        raise FileNotFoundError("帧图片不存在")
    return file_path


def find_ffmpeg_executable() -> Optional[str]:
    """安全探测 ffmpeg 可执行文件。"""
    configured = (runtime_config.get("video_analysis.ffmpeg_path", "") or "").strip()
    if configured:
        cand = Path(configured)
        if cand.is_file() and cand.name.lower() in ("ffmpeg", "ffmpeg.exe"):
            return str(cand.resolve())
        logger.warning("配置的 video_analysis.ffmpeg_path 非法或不存在，回退 PATH 探测: %s", configured)
    found = shutil.which("ffmpeg")
    if found and Path(found).name.lower() in ("ffmpeg", "ffmpeg.exe"):
        return str(Path(found).resolve())
    return None


def is_pillow_available() -> bool:
    """探测 Pillow Image/ImageDraw 是否可用。"""
    try:
        from PIL import Image, ImageDraw  # noqa: F401
        return True
    except ImportError:
        return False


def format_timestamp(seconds: float) -> str:
    """将秒数格式化为 ``[mm:ss.s]`` 或 ``[mm:ss]``。"""
    sec = max(0.0, float(seconds))
    mins = int(sec // 60)
    rem = sec - mins * 60
    return f"{mins:02d}:{rem:04.1f}"


@dataclass
class ExtractedFrames:
    """抽帧与故事板结果。"""

    frame_paths: List[Path]
    frame_timestamps: List[float]
    storyboard_paths: List[Path]
    storyboard_ranges: List[Dict[str, Any]]
    fps: float


def _kill_process(proc: "subprocess.Popen[bytes]") -> None:
    """强制结束 ffmpeg 子进程并等待回收。"""
    if proc.poll() is not None:
        return
    try:
        proc.kill()
    except OSError as exc:
        logger.warning("结束 ffmpeg 进程失败: %s", exc)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        logger.warning("ffmpeg 进程 5 秒内未退出 (pid=%s)", proc.pid)


def _read_and_remove(path: Path) -> str:
    """读取 ffmpeg stderr 日志的前 300 字符后删除文件。"""
    text = ""
    try:
        text = path.read_bytes().decode("utf-8", errors="replace").strip()[:300]
    except OSError as exc:
        logger.warning("读取 ffmpeg 错误输出失败: %s", exc)
    try:
        path.unlink()
    except OSError as exc:
        logger.warning("删除 ffmpeg 错误输出文件失败: %s", exc)
    return text


async def extract_frames_ffmpeg(
    video_path: Path,
    out_dir: Path,
    *,
    fps: float = 2.0,
    max_duration_s: int = 600,
    timeout_s: int = 240,
    cancel_event: Optional[asyncio.Event] = None,
) -> List[Path]:
    """调用 ffmpeg 按固定帧率抽帧为 JPEG 图片。"""
    ffmpeg = find_ffmpeg_executable()
    if not ffmpeg:
        raise BiliOpsException("未检测到 ffmpeg，请先安装 ffmpeg 或切换纯文本降级模式")

    safe_fps = max(0.5, min(2.0, float(fps)))
    safe_duration = max(10, min(1200, int(max_duration_s)))
    out_dir.mkdir(parents=True, exist_ok=True)
    out_pattern = str((out_dir / "frame_%06d.jpg").resolve())

    args = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-t",
        str(safe_duration),
        "-i",
        str(video_path.resolve()),
        "-vf",
        f"fps={safe_fps},scale='min(640,iw)':-2",
        "-q:v",
        "5",
        out_pattern,
    ]

    # 用 Popen + 异步轮询而不是 asyncio.create_subprocess_exec：Windows 下 uvicorn --reload
    # 使用 SelectorEventLoop，不支持 asyncio 子进程。参数列表调用，不经过 shell。
    stderr_path = out_dir / "ffmpeg_stderr.log"
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    with stderr_path.open("wb") as stderr_fp:
        proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=stderr_fp,
            shell=False,
            creationflags=creationflags,
        )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        try:
            while proc.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    raise asyncio.CancelledError("抽帧已取消")
                if loop.time() > deadline:
                    raise BiliOpsException("ffmpeg 抽帧超时")
                await asyncio.sleep(0.3)
        except BaseException:
            # 取消 / 超时 / 外层任务被 cancel：一律杀进程并回收，避免残留僵尸进程。
            _kill_process(proc)
            raise

    returncode = proc.returncode
    err_msg = _read_and_remove(stderr_path)
    if returncode != 0:
        raise BiliOpsException(f"ffmpeg 抽帧失败 (rc={returncode}): {err_msg or '未知错误'}")

    frames = sorted(out_dir.glob("frame_*.jpg"))
    if not frames:
        raise BiliOpsException("ffmpeg 未生成任何帧图片")
    return frames


def build_storyboards(
    frame_paths: List[Path],
    out_dir: Path,
    *,
    fps: float = 2.0,
) -> ExtractedFrames:
    """将帧图按每 4 张拼成一张 2×2 带时间水印的故事板。

    若环境缺少 Pillow，则跳过拼图，直接将单帧路径作为视觉输入。
    """
    safe_fps = max(0.5, min(2.0, float(fps)))
    timestamps = [round(idx / safe_fps, 2) for idx in range(len(frame_paths))]

    if not is_pillow_available():
        ranges = [
            {
                "board_index": idx,
                "start_s": ts,
                "end_s": ts,
                "frame_names": [frame_paths[idx].name],
                "frame_timestamps": [ts],
            }
            for idx, ts in enumerate(timestamps)
        ]
        return ExtractedFrames(
            frame_paths=frame_paths,
            frame_timestamps=timestamps,
            storyboard_paths=frame_paths,
            storyboard_ranges=ranges,
            fps=safe_fps,
        )

    from PIL import Image, ImageDraw

    storyboards: List[Path] = []
    ranges: List[Dict[str, Any]] = []
    tile_w, tile_h = 480, 270
    canvas_w, canvas_h = tile_w * 2, tile_h * 2

    for batch_idx in range(0, len(frame_paths), 4):
        group_paths = frame_paths[batch_idx : batch_idx + 4]
        group_times = timestamps[batch_idx : batch_idx + 4]
        canvas = Image.new("RGB", (canvas_w, canvas_h), color=(24, 24, 28))
        draw = ImageDraw.Draw(canvas)

        for slot in range(4):
            col = slot % 2
            row = slot // 2
            x0, y0 = col * tile_w, row * tile_h
            if slot < len(group_paths):
                with Image.open(group_paths[slot]) as img:
                    rgb = img.convert("RGB")
                    rgb.thumbnail((tile_w, tile_h))
                    offset_x = x0 + (tile_w - rgb.width) // 2
                    offset_y = y0 + (tile_h - rgb.height) // 2
                    canvas.paste(rgb, (offset_x, offset_y))
                label = f"#{batch_idx + slot + 1} [{format_timestamp(group_times[slot])}]"
                draw.rectangle([x0 + 6, y0 + 6, x0 + 165, y0 + 28], fill=(16, 16, 18))
                draw.text((x0 + 12, y0 + 11), label, fill=(255, 250, 0))
            else:
                # 尾页空白格明确标 EMPTY，避免多模态模型幻觉
                # Pillow 默认字体不含中文字形，水印只用 ASCII。
                draw.text((x0 + 20, y0 + 20), "EMPTY (end of video)", fill=(130, 130, 136))

        board_index = batch_idx // 4 + 1
        board_path = out_dir / f"board_{board_index:06d}.jpg"
        canvas.save(board_path, format="JPEG", quality=82)
        storyboards.append(board_path)
        ranges.append({
            "board_index": board_index,
            "start_s": group_times[0],
            "end_s": group_times[-1],
            "frame_names": [p.name for p in group_paths],
            "frame_timestamps": group_times,
        })

    return ExtractedFrames(
        frame_paths=frame_paths,
        frame_timestamps=timestamps,
        storyboard_paths=storyboards,
        storyboard_ranges=ranges,
        fps=safe_fps,
    )


def cleanup_expired_video_caches(retention_days: int = CACHE_RETENTION_DAYS) -> int:
    """清理超过保留期（默认 7 天）的过期帧缓存目录。"""
    cache_root = get_video_cache_root()
    cutoff = time.time() - max(1, retention_days) * 86400
    removed = 0
    for entry in cache_root.iterdir():
        if not entry.is_dir():
            continue
        try:
            if entry.stat().st_mtime < cutoff:
                shutil.rmtree(entry, ignore_errors=True)
                removed += 1
        except OSError as exc:
            logger.warning("清理过期视频缓存目录失败 (%s): %s", entry, exc)
    return removed


def delete_task_cache_dir(task_key: str) -> None:
    """安全删除指定任务的缓存目录。"""
    try:
        target = resolve_task_cache_dir(task_key)
    except BiliOpsException as exc:
        logger.warning("跳过非法任务缓存删除 (%s): %s", task_key, exc)
        return
    if target.exists() and target.is_dir():
        shutil.rmtree(target, ignore_errors=True)
