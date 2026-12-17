from pathlib import Path

from fluent_compiler.bundle import FluentBundle
from fluentogram.storage.base import BaseStorage
from fluentogram.translator import FluentTranslator

from src.core.branding import BUTTON_COPY, ROOT, personalize, style_template


def _read_template(path: Path) -> str:
    source = path.read_text("utf8")
    if path.name == "buttons.ftl":
        for original, replacement in BUTTON_COPY.items():
            if original:
                source = source.replace(original, replacement)
        return source
    if path.name == "utils.ftl":
        # Inline query fields also support plain text, so keep their labels free of HTML.
        return "\n\n".join(
            block if block.startswith("inline-invite =") else style_template(block)
            for block in source.split("\n\n")
        )
    if path.name in {"notifications.ftl", "events.ftl", "messages.ftl"}:
        return style_template(source)
    return source


class LayeredFileStorage(BaseStorage):
    def __init__(
        self,
        user_translations_dir: Path,
        default_translations_dir: Path,
        use_isolating: bool = False,
    ) -> None:
        super().__init__()
        self._user_dir = user_translations_dir
        self._default_dir = default_translations_dir
        self._use_isolating = use_isolating
        self._custom_translators: dict[str, FluentTranslator] = {}
        self._default_translators: dict[str, FluentTranslator] = {}
        self._load_translations()
        self._brand: dict[str, FluentTranslator] = {}
        for locale in self._default_translators.keys() | self._custom_translators.keys():
            files = (ROOT / locale / name for name in ("custom.ftl", "owner.ftl"))
            sources = [path.read_text("utf8") for path in files if path.is_file()]
            if sources:
                self._brand[locale] = self._make_translator(locale, sources)

    def _make_translator(self, locale: str, texts: list[str]) -> FluentTranslator:
        return FluentTranslator(
            locale=locale,
            translator=FluentBundle.from_string(  # type: ignore[no-untyped-call]
                locale=locale,
                text=personalize("\n".join(texts)),
                use_isolating=self._use_isolating,
            ),
        )

    def _load_translations(self) -> None:
        # Local dev fallback: assets.default/ not present — behave like FileStorage
        if not self._default_dir.exists():
            for locale_dir in self._user_dir.iterdir():
                if not locale_dir.is_dir():
                    continue
                locale = locale_dir.name
                custom = locale_dir / "custom.ftl"
                if custom.is_file():
                    self._custom_translators[locale] = self._make_translator(
                        locale, [custom.read_text("utf8")]
                    )
                texts = [
                    _read_template(f)
                    for f in sorted(locale_dir.rglob("*.ftl"))
                    if f.name != "custom.ftl"
                ]
                if texts:
                    translator = self._make_translator(locale, texts)
                    self._default_translators[locale] = translator
                    self.add_translator(translator)
            return

        for locale_dir in self._default_dir.iterdir():
            if not locale_dir.is_dir():
                continue
            locale = locale_dir.name

            # Load all default .ftl files
            default_texts = [_read_template(f) for f in sorted(locale_dir.rglob("*.ftl"))]
            if default_texts:
                translator = self._make_translator(locale, default_texts)
                self._default_translators[locale] = translator
                self.add_translator(translator)

            # Load user's custom.ftl (optional)
            custom_ftl = self._user_dir / locale / "custom.ftl"
            if custom_ftl.exists():
                text = custom_ftl.read_text("utf8")
                self._custom_translators[locale] = self._make_translator(locale, [text])

    def get_translators_for_language(self, language: str) -> list[FluentTranslator]:
        locale_chain = self._locales_map.get(language, (language,))
        result: list[FluentTranslator] = []
        for locale in locale_chain:
            if locale in self._brand:
                result.append(self._brand[locale])
            if locale in self._custom_translators:
                result.append(self._custom_translators[locale])
            if locale in self._default_translators:
                result.append(self._default_translators[locale])
        return result

    async def close(self) -> None:
        pass
