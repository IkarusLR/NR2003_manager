import ast
import tempfile
import unittest
from pathlib import Path
from string import Formatter

from nr2003.api import Api
from nr2003.messages import load_translations, message_response


class MessageTests(unittest.TestCase):
    def test_backend_messages_have_matching_placeholders_in_every_locale(self):
        translations = load_translations()
        self.assertEqual(set(translations), {"pt-BR", "en-US", "es-ES", "zh-CN", "hi-IN", "ar", "fr-FR"})
        package = Path(__file__).resolve().parents[1] / "nr2003"
        formatter = Formatter()
        source_codes = set()
        for path in package.glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    if node.value.startswith(("err_", "warn_")):
                        source_codes.add(node.value)
        self.assertTrue(source_codes)
        reference = translations["en-US"]
        codes = source_codes | {key for key in reference if key.startswith(("err_", "warn_"))}
        for locale, catalog in translations.items():
            self.assertEqual(catalog.keys(), reference.keys())
            for code in codes:
                with self.subTest(locale=locale, code=code):
                    self.assertTrue(catalog[code].strip())
                    expected = {field for _, field, _, _ in formatter.parse(reference[code]) if field}
                    actual = {field for _, field, _, _ in formatter.parse(catalog[code]) if field}
                    self.assertEqual(actual, expected)

    def test_api_localizes_error_responses_after_changing_language(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            api = Api(root / "data")
            game = root / "game"
            game.mkdir()
            (game / "NR2003.exe").touch()
            api._game_dir = game
            translations = load_translations()
            for locale in translations:
                with self.subTest(locale=locale):
                    api.save_language(locale)
                    actual = api.save_game_exe("Introuvable.exe")
                    self.assertEqual(actual["error_code"], "err_game_exe_not_found")
                    self.assertEqual(actual["error_args"], {"executable": "Introuvable.exe"})
                    self.assertEqual(
                        actual["error"],
                        translations[locale]["err_game_exe_not_found"].format(executable="Introuvable.exe"),
                    )
                    self.assertEqual(
                        api.import_race_from_telemetry("missing", "run")["error"],
                        translations[locale]["err_season_required_import"],
                    )

    def test_incomplete_locale_uses_english_message(self):
        translations = {"fr-FR": {}, "en-US": {"err_example": "No file named {file}."}}
        result = message_response(translations, "fr-FR", "err_example", file="missing.html")
        self.assertEqual(result["error"], "No file named missing.html.")


if __name__ == "__main__":
    unittest.main()
