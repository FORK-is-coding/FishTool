"""PySide6 desktop entry points."""

__all__ = ["MainWindow", "PetWindow"]


def __getattr__(name):
    if name == "MainWindow":
        from .main_window import MainWindow

        return MainWindow
    if name == "PetWindow":
        from .pet_window import PetWindow

        return PetWindow
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
