"""dsh-pet 原生 VP9-Alpha .webm 动画的按需后台转码缓存（零手动转换）。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha1
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading

from PySide6.QtCore import QObject, Signal

from .assets import logger
from .pack import DshPetPack

DEFAULT_CACHE_WIDTH = 320
DEFAULT_CACHE_FPS = 15
_SAFE_STEM_RE = re.compile(r"[^\w\-.]+", re.UNICODE)


def find_ffmpeg(configured_path: str | None = None) -> str | None:
    """按优先级定位 ffmpeg 可执行文件：配置路径 → imageio_ffmpeg → 系统 PATH。"""
    if configured_path:
        raw = str(configured_path).strip()
        if raw:
            cand = Path(raw)
            if cand.is_file():
                return str(cand)
            resolved = shutil.which(raw)
            if resolved:
                return resolved

    try:
        import imageio_ffmpeg  # type: ignore[import-not-found]

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return str(exe)
    except Exception as exc:
        logger.debug("[桌宠] 未能从 imageio_ffmpeg 获取 ffmpeg: %s", exc)

    return shutil.which("ffmpeg")


def cache_path_for(
    cache_root: Path,
    src_webm: Path,
    *,
    width: int = DEFAULT_CACHE_WIDTH,
    fps: int = DEFAULT_CACHE_FPS,
) -> Path:
    """基于源文件绝对路径、大小与修改时间生成稳定缓存路径，源文件更新时自动失效。"""
    resolved = src_webm.resolve()
    try:
        st = resolved.stat()
        sig = f"{resolved}|{st.st_size}|{st.st_mtime_ns}|{width}|{fps}"
    except OSError:
        sig = f"{resolved}|missing|{width}|{fps}"
    digest = sha1(sig.encode("utf-8")).hexdigest()[:12]
    safe_stem = _SAFE_STEM_RE.sub("_", src_webm.stem).strip("._-") or "anim"
    return Path(cache_root) / f"{safe_stem}_{digest}.webp"


def transcode_webm_to_webp(
    src_webm: Path,
    dst_webp: Path,
    *,
    ffmpeg_exe: str,
    width: int = DEFAULT_CACHE_WIDTH,
    fps: int = DEFAULT_CACHE_FPS,
) -> Path:
    """用 libvpx-vp9 保留透明通道并将 .webm 转为零灰底动态 .webp（原子落盘）。"""
    dst_webp.parent.mkdir(parents=True, exist_ok=True)
    tmp_webp = dst_webp.with_name(f".{dst_webp.stem}.{os.getpid()}.{threading.get_ident()}.tmp.webp")
    vf = f"fps={int(fps)},scale={int(width)}:-1:flags=lanczos,format=rgba,lut=a='if(lte(val,4),0,val)'"
    cmd = [
        ffmpeg_exe,
        "-y",
        "-v",
        "error",
        "-c:v",
        "libvpx-vp9",
        "-i",
        str(src_webm),
        "-vf",
        vf,
        "-c:v",
        "libwebp_anim",
        "-lossless",
        "0",
        "-quality",
        "80",
        "-loop",
        "0",
        "-an",
        str(tmp_webp),
    ]
    kwargs: dict = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.PIPE,
        "text": True,
        "timeout": 45,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    try:
        proc = subprocess.run(cmd, **kwargs)
        if proc.returncode != 0 or not tmp_webp.is_file() or tmp_webp.stat().st_size == 0:
            err = (proc.stderr or "").strip() or f"ffmpeg exit {proc.returncode}"
            raise RuntimeError(err)
        os.replace(tmp_webp, dst_webp)
        return dst_webp
    except Exception:
        try:
            tmp_webp.unlink(missing_ok=True)
        except OSError as cleanup_exc:
            logger.debug("[桌宠] 清理临时转码文件失败 (%s): %s", tmp_webp, cleanup_exc)
        raise


class WebmTranscodeCache(QObject):
    """异步 .webm → 透明 .webp 转码缓存器（跨线程安全，信号自动投递到 Qt 主线程）。"""

    ready = Signal(str, str)
    failed = Signal(str, str)

    def __init__(
        self,
        cache_root: Path,
        *,
        ffmpeg_path: str | None = None,
        width: int = DEFAULT_CACHE_WIDTH,
        fps: int = DEFAULT_CACHE_FPS,
        max_workers: int = 2,
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self._cache_root = Path(cache_root)
        self._configured_ffmpeg = ffmpeg_path
        self._width = max(120, int(width))
        self._fps = max(8, int(fps))
        self._lock = threading.Lock()
        self._inflight: set[Path] = set()
        self._closed = False
        self._executor = ThreadPoolExecutor(max_workers=max(1, int(max_workers)), thread_name_prefix="pet-webm")

    def ffmpeg_available(self) -> bool:
        return find_ffmpeg(self._configured_ffmpeg) is not None

    def resolve_cached(self, src_webm: Path) -> Path | None:
        """若磁盘已有对应版本的透明 .webp 缓存，立即返回路径；否则返回 None。"""
        dst = cache_path_for(self._cache_root, src_webm, width=self._width, fps=self._fps)
        if dst.is_file() and dst.stat().st_size > 0:
            return dst
        return None

    def request(self, src_webm: Path) -> Path | None:
        """查询缓存；未命中时异步触发后台转码，完成后发射 ready(src, dst) 信号。"""
        src = Path(src_webm)
        if not src.is_file():
            return None
        cached = self.resolve_cached(src)
        if cached is not None:
            return cached

        ffmpeg_exe = find_ffmpeg(self._configured_ffmpeg)
        if not ffmpeg_exe:
            self.failed.emit(str(src), "未检测到 ffmpeg，无法自动解码 .webm 角色包")
            return None

        resolved = src.resolve()
        with self._lock:
            if self._closed or resolved in self._inflight:
                return None
            self._inflight.add(resolved)

        dst = cache_path_for(self._cache_root, resolved, width=self._width, fps=self._fps)

        def _job() -> None:
            try:
                out = transcode_webm_to_webp(
                    resolved,
                    dst,
                    ffmpeg_exe=ffmpeg_exe,
                    width=self._width,
                    fps=self._fps,
                )
                with self._lock:
                    closed = self._closed
                    self._inflight.discard(resolved)
                if not closed:
                    self.ready.emit(str(src), str(out))
            except Exception as exc:
                with self._lock:
                    closed = self._closed
                    self._inflight.discard(resolved)
                logger.warning("[桌宠] 后台转码 .webm 失败 (%s): %s", src.name, exc)
                if not closed:
                    self.failed.emit(str(src), str(exc))

        self._executor.submit(_job)
        return None

    def warm_pack(self, pack: DshPetPack) -> None:
        """按优先级后台预热 .webm 角色包的核心动画（待机最先，其次拖拽/点击/转向/移动）。"""
        if not pack.has_webm_assets or not self.ffmpeg_available():
            return
        priority_names: list[str] = []
        for group in (pack.idle, pack.drag, pack.clicks[:2], pack.turn, pack.move_names()):
            for name in group:
                if name not in priority_names:
                    priority_names.append(name)
        for name in priority_names:
            path = pack.asset_path(name)
            if path is not None and path.suffix.lower() == ".webm":
                self.request(path)

    def shutdown(self) -> None:
        """关闭线程池并停止向已销毁的 Qt 窗口发射信号。"""
        with self._lock:
            self._closed = True
            self._inflight.clear()
        self._executor.shutdown(wait=False, cancel_futures=True)
