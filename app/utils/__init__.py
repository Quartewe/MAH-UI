"""Utility exports, loaded only when the caller needs the custom builder."""

__all__ = ["CustomBundle", "build_custom_bundle"]


def __getattr__(name):
    if name in __all__:
        from .custom_builder import CustomBundle, build_custom_bundle
        exports = {"CustomBundle": CustomBundle, "build_custom_bundle": build_custom_bundle}
        globals().update(exports)
        return exports[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
