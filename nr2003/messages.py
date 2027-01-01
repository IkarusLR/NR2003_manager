import json

from .paths import TRANSLATE_FILE


def load_translations() -> dict:
    try:
        data = json.loads(TRANSLATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def translate(translations: dict, language: str | None, key: str, fallback: str) -> str:
    selected = language if language in translations else "pt-BR"
    for locale in (selected, "en-US"):
        catalog = translations.get(locale)
        if isinstance(catalog, dict) and isinstance(value := catalog.get(key), str):
            return value
    return fallback


def message_response(translations: dict, language: str | None, code: str, **args) -> dict:
    template = translate(translations, language, code, code)
    # If a catalog is edited locally, a missing argument should leave a readable response.
    try:
        rendered = template.format(**args)
    except (IndexError, KeyError, ValueError):
        rendered = template
    response = {"error_code": code, "error": rendered}
    if args:
        response["error_args"] = args
    return response
