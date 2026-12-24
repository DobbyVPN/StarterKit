"""Duration shortcuts stored as signed days and an optional caption in settings.extra."""

import re

DEFAULT_BUTTONS = ("+1", "-1", "+3", "-3", "+7", "-7", "+14", "-14", "+30", "-30", "+9 за отзыв")
MAX_BUTTONS = 24


def parse_button(text: str) -> tuple[int, str]:
    text = text.strip()
    if text.startswith("−"):
        text = "-" + text[1:]
    match = re.fullmatch(
        r"([+-]?[0-9]{1,4})(?: +([^<>\n\r]{1,32}))?",
        text,
    )
    if not match or not int(match[1]):
        raise ValueError("Введите от 1 до 9999 дней со знаком + или − и подпись до 32 символов.")
    caption = match[2] or ""
    if not caption.isprintable():
        raise ValueError("Введите подпись одной строкой.")
    return int(match[1]), caption


def validate_buttons(items: list[str]) -> list[str]:
    if len(items) > MAX_BUTTONS:
        raise ValueError(f"Можно добавить до {MAX_BUTTONS} кнопок.")
    normalized = [f"{days:+d} {label}".rstrip() for days, label in map(parse_button, items)]
    if len(set(normalized)) != len(items):
        raise ValueError("Такая кнопка уже есть.")
    return normalized
