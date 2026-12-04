"""Desktop pet entry points and Qt-free kernel namespace."""

from importlib import import_module

_EXPORTS = {
    "PetWindow": ".base",
    "BehaviorMixin": ".behavior_mixin",
    "WebSocketThread": ".ws_thread",
    "PetImageLabel": ".image_label",
    "PetMenuPanel": ".menu_panel",
    "PetSpeechBubble": ".speech_bubble",
    "compute_bubble_geometry": ".speech_bubble",
    "run_pet_window": ".runner",
    "clamp_rect": ".geometry",
    "clamp_to_desktop": ".geometry",
    "screens_snapshot": ".geometry",
    "PET_ASSET_DIRS": ".assets",
    "_asset_roots": ".assets",
    "logger": ".assets",
    "DshPetPack": ".pack",
    "load_dsh_pet_pack": ".pack",
    "load_dsh_config_pack": ".pack",
    "discover_pet_packs": ".pack",
    "import_dsh_pet_pack": ".pack",
    "WebmTranscodeCache": ".webm_cache",
    "dsh_kernel": ".dsh_kernel",
}
__all__ = list(_EXPORTS)


def __getattr__(name):
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    if name == "dsh_kernel":
        value = import_module(module, __name__)
    else:
        value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value
