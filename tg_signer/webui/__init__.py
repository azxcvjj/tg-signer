from typing import Any

__all__ = ["AUTH_CODE_ENV", "build_ui", "main"]


def __getattr__(name: str) -> Any:
    if name not in __all__:
        raise AttributeError(name)
    from tg_signer.webui import app

    return getattr(app, name)
