"""dsh-pet 动画资源包清单加载器与角色包导入器（纯 Python，无 Qt 依赖）。

同时兼容两类角色包：
1. FishTool 内置清单包：`manifest.json` + `.webp`/`.gif`；
2. 原生 dsh-pet 角色包：`<名>-config.json(c)` + `<名>-animation/*.webm`（或 `config.jsonc` + `webm/`），
   自动忽略余额 / 工作状态 / 碎碎念 / 吃白饭等与 DSH 强绑定的业务段。
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import tempfile
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from .dsh_kernel import (
    DEFAULT_SLEEP_END_TEXTS,
    DEFAULT_SLEEP_REFUSE_TEXTS,
    DEFAULT_SLEEP_START_TEXTS,
    DEFAULT_WEIGHTS,
    Category,
    SleepSet,
    Weights,
    parse_weights,
)

DEFAULT_CANVAS_WIDTH = 640
DEFAULT_CANVAS_HEIGHT = 360
DEFAULT_HIT_X0 = 200
DEFAULT_HIT_X1 = 440

#: 支持的动画文件扩展名及优先级（原生 Qt 动图优先于需转码缓存的 webm）。
ANIMATION_EXT_PRIORITY: tuple[str, ...] = (".webp", ".gif", ".webm", ".png")
_CONFIG_SUFFIXES = ("-config.json", "-config.jsonc")
_STANDALONE_CONFIG_NAMES = ("config.json", "config.jsonc")
_SAFE_PACK_ID_RE = re.compile(r"[^\w\-.]+", re.UNICODE)
logger = logging.getLogger(__name__)


def strip_jsonc(text: str) -> str:
    """去除 JSONC 中的 `//` 行注释、`/* */` 块注释与对象/数组尾随逗号（不破坏字符串内容）。"""
    out: list[str] = []
    i = 0
    n = len(text)
    in_string = False
    escaped = False

    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in ("\r", "\n"):
                i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i = min(n, i + 2)
        else:
            out.append(ch)
            i += 1

    # 去除字符串外的尾随逗号（例如 `, ]` 或 `, }`）
    cleaned = "".join(out)
    result: list[str] = []
    in_string = False
    escaped = False
    j = 0
    m = len(cleaned)
    while j < m:
        ch = cleaned[j]
        if in_string:
            result.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            j += 1
            continue
        if ch == '"':
            in_string = True
            result.append(ch)
            j += 1
            continue
        if ch == ",":
            k = j + 1
            while k < m and cleaned[k] in (" ", "\t", "\r", "\n"):
                k += 1
            if k < m and cleaned[k] in ("}", "]"):
                j += 1
                continue
        result.append(ch)
        j += 1
    return "".join(result)


def parse_jsonc(text: str) -> object:
    """解析 JSON 或带注释/尾随逗号的 JSONC 文本。"""
    return json.loads(strip_jsonc(text.lstrip("\ufeff")))


@dataclass(frozen=True)
class MoveActionSpec:
    """单段移动动画的漫游参数（对齐 dsh-pet animations.moves）。"""

    name: str
    min_dist: float = 60.0
    max_dist: float = 240.0
    margin: float = 20.0
    lead_sec: float = 2.0
    tail_sec: float = 2.0


@dataclass(frozen=True)
class DshPetPack:
    """已校验存在的纯桌宠动画资源包（不含余额/工作状态/碎碎念）。"""

    root: Path
    format_ext: str
    default_size: int
    canvas_width: int
    canvas_height: int
    hit_box_x0: int
    hit_box_x1: int
    idle: tuple[str, ...]
    turn: tuple[str, ...]
    drag: tuple[str, ...]
    clicks: tuple[str, ...]
    impacts: tuple[str, ...]
    moves: tuple[MoveActionSpec, ...]
    categories: tuple[Category, ...]
    sleep_sets: tuple[SleepSet, ...]
    sleep_start_texts: tuple[str, ...]
    sleep_end_texts: tuple[str, ...]
    sleep_refuse_texts: tuple[str, ...]
    weights: Weights
    _move_map: Mapping[str, MoveActionSpec]
    pack_id: str = "dsh"
    display_name: str = "大肥鱼（内置）"
    source_kind: str = "manifest"
    _asset_files: Mapping[str, Path] = field(default_factory=dict)

    def asset_path(self, name: str | None) -> Path | None:
        """解析动画名对应的素材文件路径（支持 webp / gif / webm）；不存在时返回 None。"""
        if not name:
            return None
        mapped = self._asset_files.get(name)
        if mapped is not None and mapped.is_file():
            return mapped
        path = self.root / f"{name}.{self.format_ext}"
        return path if path.is_file() else None

    def needs_transcode(self, name: str | None) -> bool:
        """判断指定动画是否为需后台转缓存的 .webm 视频。"""
        path = self.asset_path(name)
        return path is not None and path.suffix.lower() == ".webm"

    @property
    def has_webm_assets(self) -> bool:
        """当前角色包是否包含 .webm 动画素材。"""
        if self.format_ext.lower() == "webm":
            return True
        return any(p.suffix.lower() == ".webm" for p in self._asset_files.values())

    def move_spec(self, name: str) -> MoveActionSpec:
        """返回指定移动动画的漫游参数。"""
        return self._move_map.get(name, MoveActionSpec(name=name))

    def move_names(self) -> tuple[str, ...]:
        """返回全部可用移动动画名。"""
        return tuple(spec.name for spec in self.moves)

    def window_size_for(self, width: int) -> tuple[int, int]:
        """按画布纵横比（默认 16:9）计算窗口宽高。"""
        safe_w = max(64, int(width))
        safe_h = max(36, round(safe_w * self.canvas_height / max(1, self.canvas_width)))
        return safe_w, safe_h

    def side_allow_for(self, width: float) -> float:
        """返回左右透明边距（px），使身体边缘而非画框边缘贴屏幕边界。"""
        if self.canvas_width <= 0 or width <= 0:
            return 0.0
        left_pad = max(0.0, float(self.hit_box_x0))
        right_pad = max(0.0, float(self.canvas_width - self.hit_box_x1))
        return width * (min(left_pad, right_pad) / self.canvas_width)

    @property
    def all_animation_names(self) -> tuple[str, ...]:
        """返回清单内全部去重后的可用动画名。"""
        seen: list[str] = []
        for pool in (self.idle, self.turn, self.drag, self.clicks, self.impacts, self.move_names()):
            for name in pool:
                if name not in seen:
                    seen.append(name)
        for cat in self.categories:
            for name in cat.actions:
                if name not in seen:
                    seen.append(name)
        for sset in self.sleep_sets:
            for name in (sset.start, sset.loop, sset.end):
                if name not in seen:
                    seen.append(name)
        return tuple(seen)


def _float_opt(mapping: Mapping[str, object], key: str, default: float) -> float:
    value = mapping.get(key, default)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return default


def _index_animation_files(anim_dir: Path, preferred_ext: str | None = None) -> dict[str, Path]:
    """扫描动画目录，按动画名（去扩展名）索引实际存在的素材文件。"""
    if not anim_dir.is_dir():
        return {}
    ext_order: list[str] = []
    if preferred_ext:
        norm = "." + preferred_ext.lstrip(".").lower()
        ext_order.append(norm)
    for ext in ANIMATION_EXT_PRIORITY:
        if ext not in ext_order:
            ext_order.append(ext)
    rank = {ext: idx for idx, ext in enumerate(ext_order)}

    found: dict[str, tuple[int, Path]] = {}
    for entry in sorted(anim_dir.iterdir(), key=lambda p: p.name):
        if not entry.is_file():
            continue
        suffix = entry.suffix.lower()
        if suffix not in rank:
            continue
        score = rank[suffix]
        prev = found.get(entry.stem)
        if prev is None or score < prev[0]:
            found[entry.stem] = (score, entry)
    return {stem: path for stem, (_score, path) in found.items()}


def _filter_indexed(names: Sequence[object], index: Mapping[str, Path]) -> tuple[str, ...]:
    out: list[str] = []
    for item in names:
        if isinstance(item, str) and item and item in index:
            out.append(item)
    return tuple(out)


def _config_stem(config_path: Path) -> str | None:
    lower = config_path.name.lower()
    for suffix in _CONFIG_SUFFIXES:
        if lower.endswith(suffix):
            return config_path.name[: -len(suffix)]
    return None


def _resolve_dsh_animation_dir(config_path: Path) -> Path | None:
    """根据 dsh-pet 角色包约定查找对应的动画素材目录。"""
    parent = config_path.parent
    stem = _config_stem(config_path)
    candidates: list[Path] = []
    if stem:
        candidates.append(parent / f"{stem}-animation")
        candidates.append(parent / f"{stem}-animation" / "webm")
    candidates.extend(
        [
            parent / "webm",
            parent / "assets" / "webm",
            parent / "animation",
            parent / "animations",
            parent,
        ]
    )
    for cand in candidates:
        if cand.is_dir() and _index_animation_files(cand):
            return cand
    return None


def _build_pack_from_mapping(
    raw: Mapping[str, object],
    anim_dir: Path,
    *,
    pack_id: str,
    display_name: str,
    source_kind: str,
    preferred_ext: str | None = None,
) -> DshPetPack | None:
    anims = raw.get("animations")
    if not isinstance(anims, Mapping):
        return None

    asset_index = _index_animation_files(anim_dir, preferred_ext=preferred_ext)
    if not asset_index:
        return None

    idle = _filter_indexed(anims.get("idle", ()), asset_index)
    if not idle:
        return None

    turn = _filter_indexed(anims.get("turn", ()), asset_index)
    drag = _filter_indexed(anims.get("drag", ()), asset_index)
    clicks = _filter_indexed(anims.get("clicks", ()), asset_index)
    impacts = _filter_indexed(anims.get("impacts", ()), asset_index)

    moves_raw = anims.get("moves") if isinstance(anims.get("moves"), Mapping) else {}
    move_default = moves_raw.get("default") if isinstance(moves_raw.get("default"), Mapping) else {}
    default_min = _float_opt(move_default, "minDist", 60.0)
    default_max = _float_opt(move_default, "maxDist", 240.0)
    default_margin = _float_opt(move_default, "margin", 20.0)
    default_lead = _float_opt(move_default, "leadSec", 2.0)
    default_tail = _float_opt(move_default, "tailSec", 2.0)

    moves_list: list[MoveActionSpec] = []
    move_map: dict[str, MoveActionSpec] = {}
    for entry in moves_raw.get("actions", ()):
        if not isinstance(entry, Mapping):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or name not in asset_index:
            continue
        params = entry.get("params") if isinstance(entry.get("params"), Mapping) else {}
        spec = MoveActionSpec(
            name=name,
            min_dist=_float_opt(params, "minDist", default_min),
            max_dist=_float_opt(params, "maxDist", default_max),
            margin=_float_opt(params, "margin", default_margin),
            lead_sec=_float_opt(params, "leadSec", default_lead),
            tail_sec=_float_opt(params, "tailSec", default_tail),
        )
        moves_list.append(spec)
        move_map[name] = spec

    categories: list[Category] = []
    for cat in anims.get("categories", ()):
        if not isinstance(cat, Mapping):
            continue
        cat_id = str(cat.get("id") or "")
        actions = _filter_indexed(cat.get("actions", ()), asset_index)
        if not cat_id or not actions:
            continue
        categories.append(
            Category(
                id=cat_id,
                weight=_float_opt(cat, "weight", 10.0),
                actions=actions,
                no_mirror=bool(cat.get("noMirror", False)),
            )
        )

    sleep_sets: list[SleepSet] = []
    for sset in anims.get("sleep", ()):
        if not isinstance(sset, Mapping):
            continue
        starts = _filter_indexed(sset.get("start", ()), asset_index)
        loops = _filter_indexed(sset.get("loop", ()), asset_index)
        ends = _filter_indexed(sset.get("end", ()), asset_index)
        if starts and loops and ends:
            sleep_sets.append(SleepSet(start=starts[0], loop=loops[0], end=ends[0]))

    canvas = raw.get("canvas") if isinstance(raw.get("canvas"), Mapping) else {}
    hit_box = canvas.get("hit_box") if isinstance(canvas.get("hit_box"), Mapping) else {}
    sleep_texts = raw.get("sleep_texts") if isinstance(raw.get("sleep_texts"), Mapping) else {}

    def _clean_texts(items: object, fallback: tuple[str, ...]) -> tuple[str, ...]:
        if isinstance(items, list):
            cleaned = tuple(str(x).strip() for x in items if isinstance(x, str) and x.strip())
            if cleaned:
                return cleaned
        return fallback

    sleep_start = _clean_texts(
        sleep_texts.get("start") or raw.get("sleepStartTexts"),
        DEFAULT_SLEEP_START_TEXTS,
    )
    sleep_end = _clean_texts(
        sleep_texts.get("end") or raw.get("sleepEndTexts"),
        DEFAULT_SLEEP_END_TEXTS,
    )
    sleep_refuse = _clean_texts(
        sleep_texts.get("refuse") or raw.get("sleepRefuseTexts"),
        DEFAULT_SLEEP_REFUSE_TEXTS,
    )

    pets_list = raw.get("pets") if isinstance(raw.get("pets"), list) else []
    first_pet = pets_list[0] if pets_list and isinstance(pets_list[0], Mapping) else {}
    raw_size = raw.get("default_size")
    if raw_size is None:
        raw_size = first_pet.get("size", 320)
    default_size = max(120, min(640, int(_float_opt({"size": raw_size}, "size", 320.0))))

    weights = parse_weights(raw.get("animation_weights") or raw.get("animationWeights")) or DEFAULT_WEIGHTS
    first_idle_path = asset_index[idle[0]]
    ext = preferred_ext.lstrip(".") if preferred_ext else first_idle_path.suffix.lstrip(".")

    # 仅保留本包实际引用到的素材索引，避免无关文件混入。
    referenced: dict[str, Path] = {}
    for pool in (idle, turn, drag, clicks, impacts, tuple(s.name for s in moves_list)):
        for name in pool:
            referenced[name] = asset_index[name]
    for cat in categories:
        for name in cat.actions:
            referenced[name] = asset_index[name]
    for sset in sleep_sets:
        for name in (sset.start, sset.loop, sset.end):
            referenced[name] = asset_index[name]

    return DshPetPack(
        root=anim_dir,
        format_ext=ext or "webp",
        default_size=default_size,
        canvas_width=int(_float_opt(canvas, "width", DEFAULT_CANVAS_WIDTH)),
        canvas_height=int(_float_opt(canvas, "height", DEFAULT_CANVAS_HEIGHT)),
        hit_box_x0=int(_float_opt(hit_box, "x0", DEFAULT_HIT_X0)),
        hit_box_x1=int(_float_opt(hit_box, "x1", DEFAULT_HIT_X1)),
        idle=idle,
        turn=turn,
        drag=drag,
        clicks=clicks,
        impacts=impacts,
        moves=tuple(moves_list),
        categories=tuple(categories),
        sleep_sets=tuple(sleep_sets),
        sleep_start_texts=sleep_start,
        sleep_end_texts=sleep_end,
        sleep_refuse_texts=sleep_refuse,
        weights=weights,
        _move_map=move_map,
        pack_id=pack_id,
        display_name=display_name,
        source_kind=source_kind,
        _asset_files=referenced,
    )


def load_manifest_pack(manifest_path: Path, *, pack_id: str | None = None) -> DshPetPack | None:
    """加载 FishTool manifest.json 格式角色包。"""
    if not manifest_path.is_file():
        return None
    try:
        raw = parse_jsonc(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("[桌宠] 读取角色包清单失败 (%s): %s", manifest_path, exc)
        return None
    if not isinstance(raw, Mapping):
        return None

    pack_dir = manifest_path.parent
    pid = pack_id or pack_dir.name
    default_label = "大肥鱼（内置）" if pid == "dsh" else pid
    display_name = str(raw.get("name") or raw.get("display_name") or default_label).strip() or default_label
    ext = str(raw.get("format") or "webp").lstrip(".")
    return _build_pack_from_mapping(
        raw,
        pack_dir,
        pack_id=pid,
        display_name=display_name,
        source_kind="manifest",
        preferred_ext=ext,
    )


def load_dsh_config_pack(
    config_path: Path,
    anim_dir: Path | None = None,
    *,
    pack_id: str | None = None,
) -> DshPetPack | None:
    """原生加载 dsh-pet 角色包（`<名>-config.json(c)` + `<名>-animation/` 或 `config.jsonc` + `webm/`）。"""
    if not config_path.is_file():
        return None
    try:
        raw = parse_jsonc(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("[桌宠] 读取 dsh-pet 角色包配置失败 (%s): %s", config_path, exc)
        return None
    if not isinstance(raw, Mapping):
        return None

    resolved_anim_dir = anim_dir if anim_dir is not None and anim_dir.is_dir() else _resolve_dsh_animation_dir(config_path)
    if resolved_anim_dir is None:
        return None

    stem = _config_stem(config_path)
    pid = pack_id or stem or config_path.parent.name
    pets_list = raw.get("pets") if isinstance(raw.get("pets"), list) else []
    first_pet = pets_list[0] if pets_list and isinstance(pets_list[0], Mapping) else {}
    pet_name = first_pet.get("name") if isinstance(first_pet.get("name"), str) else ""
    display_name = str(raw.get("name") or pet_name or pid).strip() or pid
    return _build_pack_from_mapping(
        raw,
        resolved_anim_dir,
        pack_id=pid,
        display_name=display_name,
        source_kind="dsh-pack",
    )


def load_dsh_pet_pack(asset_roots: Sequence[Path]) -> DshPetPack | None:
    """加载内置默认 `assets/pet/dsh/manifest.json` 角色包（向后兼容旧接口）。"""
    for base in asset_roots:
        manifest_path = Path(base) / "pet" / "dsh" / "manifest.json"
        pack = load_manifest_pack(manifest_path, pack_id="dsh")
        if pack is not None:
            return pack
    return None


def _scan_pack_root(root: Path, seen_ids: set[str]) -> list[DshPetPack]:
    """扫描单个角色包根目录（兼容平铺 `<名>-config.json(c)` 与子目录两种组织方式）。"""
    if not root.is_dir():
        return []
    found: list[DshPetPack] = []

    def _register(pack: DshPetPack | None) -> None:
        if pack is None or pack.pack_id in seen_ids:
            return
        seen_ids.add(pack.pack_id)
        found.append(pack)

    # 1. 根目录平铺的 dsh-pet 角色包：<stem>-config.json(c) + <stem>-animation/
    for entry in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if entry.is_file() and _config_stem(entry):
            _register(load_dsh_config_pack(entry))

    # 2. 子目录角色包：支持 manifest.json、<stem>-config.json(c)、config.json(c)
    for entry in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        if entry.name.lower().endswith("-animation"):
            continue
        manifest = entry / "manifest.json"
        if manifest.is_file():
            _register(load_manifest_pack(manifest, pack_id=entry.name))
            continue
        sub_configs = [
            child
            for child in sorted(entry.iterdir(), key=lambda p: p.name.lower())
            if child.is_file() and (_config_stem(child) or child.name.lower() in _STANDALONE_CONFIG_NAMES)
        ]
        if not sub_configs:
            # 兼容外层再套一层目录（例如解压 ZIP 后出现 <pack>/<pack>/...）
            assets_cfg = entry / "assets" / "config.jsonc"
            if assets_cfg.is_file():
                sub_configs = [assets_cfg]
        for cfg in sub_configs:
            stem = _config_stem(cfg)
            pid = stem or entry.name
            _register(load_dsh_config_pack(cfg, pack_id=pid))
    return found


def discover_pet_packs(
    asset_roots: Sequence[Path],
    extra_pack_dirs: Sequence[Path] = (),
) -> list[DshPetPack]:
    """发现全部可用角色包：内置包优先（dsh 排首位），随后扫描用户角色包目录。"""
    packs: list[DshPetPack] = []
    seen_ids: set[str] = set()

    builtin = load_dsh_pet_pack(asset_roots)
    if builtin is not None:
        packs.append(builtin)
        seen_ids.add(builtin.pack_id)

    for base in asset_roots:
        pet_root = Path(base) / "pet"
        for pack in _scan_pack_root(pet_root, seen_ids):
            packs.append(pack)

    for extra_dir in extra_pack_dirs:
        for pack in _scan_pack_root(Path(extra_dir), seen_ids):
            packs.append(pack)

    return packs


def _sanitize_pack_id(raw_name: str) -> str:
    cleaned = _SAFE_PACK_ID_RE.sub("_", raw_name.strip()).strip("._-")
    return cleaned or "custom_pet"


def _find_pack_source_in_dir(root: Path) -> tuple[str, Path, Path | None, str] | None:
    """在目录中定位角色包配置文件与素材目录。

    Returns:
        tuple[kind, config_path, anim_dir, pack_id] | None
    """
    # 1. 直接在根目录下找 manifest / *-config.json(c) / config.json(c)
    manifest = root / "manifest.json"
    if manifest.is_file():
        return ("manifest", manifest, root, _sanitize_pack_id(root.name))

    for child in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if child.is_file() and _config_stem(child):
            stem = _config_stem(child) or root.name
            return ("dsh-pack", child, _resolve_dsh_animation_dir(child), _sanitize_pack_id(stem))

    for name in _STANDALONE_CONFIG_NAMES:
        cand = root / name
        if cand.is_file():
            return ("dsh-pack", cand, _resolve_dsh_animation_dir(cand), _sanitize_pack_id(root.name))

    assets_cfg = root / "assets" / "config.jsonc"
    if assets_cfg.is_file():
        return ("dsh-pack", assets_cfg, _resolve_dsh_animation_dir(assets_cfg), _sanitize_pack_id(root.name))

    # 2. 解压 ZIP 常见单层嵌套目录：往下一层再探测一次
    subdirs = [p for p in root.iterdir() if p.is_dir() and not p.name.startswith("__MACOSX") and not p.name.startswith(".")]
    if len(subdirs) == 1:
        return _find_pack_source_in_dir(subdirs[0])
    return None


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    dest_resolved = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            member_path = (dest_resolved / info.filename).resolve()
            if dest_resolved != member_path and dest_resolved not in member_path.parents:
                raise ValueError(f"压缩包包含非法路径: {info.filename}")
        zf.extractall(dest_resolved)


def import_dsh_pet_pack(source: Path, target_packs_dir: Path) -> DshPetPack:
    """将用户选择的 dsh-pet 角色包（文件夹 / 配置文件 / .zip）导入到目标角色包目录并返回校验结果。"""
    src = Path(source)
    if not src.exists():
        raise ValueError(f"找不到要导入的路径：{src}")

    target_root = Path(target_packs_dir)
    target_root.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="fishtool_pet_import_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        if src.is_file() and src.suffix.lower() == ".zip":
            try:
                _safe_extract_zip(src, tmp_path)
            except zipfile.BadZipFile as exc:
                raise ValueError("所选文件不是有效的 ZIP 压缩包") from exc
            located = _find_pack_source_in_dir(tmp_path)
            fallback_id = _sanitize_pack_id(src.stem)
        elif src.is_file():
            lower = src.name.lower()
            if lower == "manifest.json":
                located = ("manifest", src, src.parent, _sanitize_pack_id(src.parent.name))
            elif _config_stem(src) or lower in _STANDALONE_CONFIG_NAMES:
                stem = _config_stem(src) or src.parent.name
                located = ("dsh-pack", src, _resolve_dsh_animation_dir(src), _sanitize_pack_id(stem))
            else:
                raise ValueError("请选择 dsh-pet 角色包目录、*-config.json(c) 配置文件或 .zip 压缩包")
            fallback_id = _sanitize_pack_id(_config_stem(src) or src.stem)
        elif src.is_dir():
            located = _find_pack_source_in_dir(src)
            fallback_id = _sanitize_pack_id(src.name)
        else:
            raise ValueError("不支持的导入源类型")

        if located is None:
            raise ValueError("未找到有效的角色包配置（需要 *-config.json(c)、config.jsonc 或 manifest.json）")

        kind, cfg_path, anim_dir, raw_pack_id = located
        if anim_dir is None or not anim_dir.is_dir():
            raise ValueError("已找到配置文件，但未找到对应的动画素材目录（如 <角色名>-animation/ 或 webm/）")

        pack_id = _sanitize_pack_id(raw_pack_id or fallback_id)
        if pack_id == "dsh":
            pack_id = "dsh_custom"

        # 先在源位置试加载一次，避免无效包污染目标目录
        preview = (
            load_manifest_pack(cfg_path, pack_id=pack_id)
            if kind == "manifest"
            else load_dsh_config_pack(cfg_path, anim_dir, pack_id=pack_id)
        )
        if preview is None:
            raise ValueError("角色包配置无效或缺少可用的 idle 待机动画素材")

        dest_dir = target_root / pack_id
        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)

        try:
            if kind == "manifest":
                shutil.copy2(cfg_path, dest_dir / "manifest.json")
                for asset in preview._asset_files.values():
                    shutil.copy2(asset, dest_dir / asset.name)
                imported = load_manifest_pack(dest_dir / "manifest.json", pack_id=pack_id)
            else:
                cfg_dest_name = f"{pack_id}-config{cfg_path.suffix.lower()}"
                anim_dest_dir = dest_dir / f"{pack_id}-animation"
                anim_dest_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(cfg_path, dest_dir / cfg_dest_name)
                for asset in preview._asset_files.values():
                    shutil.copy2(asset, anim_dest_dir / asset.name)
                imported = load_dsh_config_pack(dest_dir / cfg_dest_name, anim_dest_dir, pack_id=pack_id)
        except Exception:
            shutil.rmtree(dest_dir, ignore_errors=True)
            raise

        if imported is None:
            shutil.rmtree(dest_dir, ignore_errors=True)
            raise ValueError("角色包复制后校验失败")
        return imported
