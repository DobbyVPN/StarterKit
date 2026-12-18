"""Build-only adaptation for aiogram 3.34.0. Never edit the host environment."""

import sys
from hashlib import sha256
from pathlib import Path

DIGEST = "01112d79ce2a3fcd7e9565590d237b0c9e66744a9b1a039a57004352571f9020"

# TelegramObject already enables Pydantic defer_build. Upstream eagerly rebuilds
# every model to resolve forward refs. Supply those refs in the defining modules
# instead, preserving explicit imports. No runtime import hooks or validator changes.
LAZY = """
def _resolve_forward_refs():
    import sys

    modules = {
        obj.__module__ for obj in _types_namespace.values()
        if getattr(obj, "__module__", "").startswith("aiogram.types.")
    }
    for module in modules:
        namespace = vars(sys.modules[module])
        for name, value in _types_namespace.items():
            namespace.setdefault(name, value)


_resolve_forward_refs()
del _resolve_forward_refs
# aiogram-dialog subclasses these in other modules. Resolve inherited fields
# before class creation, including the full incoming Update graph.
for _model in (Chat, User, CallbackQuery, InaccessibleMessage, Update):
    _model.model_rebuild(_types_namespace=_types_namespace)
del _model
del _types_namespace
"""


def adapt(path: Path) -> None:
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != DIGEST:
        raise SystemExit("Unreviewed aiogram version. Recheck models or use LAZY_TELEGRAM=0.")
    head, marker, _ = raw.decode().partition("for _entity_name in __all__:")
    if not marker:
        raise SystemExit("Missing aiogram model registration")
    path.write_text(head + LAZY)


if __name__ == "__main__":
    adapt(Path(sys.argv[1]))
