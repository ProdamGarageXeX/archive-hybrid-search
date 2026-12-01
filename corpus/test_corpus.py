import tempfile
import unittest
from pathlib import Path
from xml.sax.saxutils import escape
from zipfile import ZipFile

from corpus import normalize, read_documents


class CorpusTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "volume.docx"

    def write(self, *lines, doctype=""):
        xml = doctype + '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        for line in lines:
            xml += f"<w:p><w:r><w:t>{escape(line)}</w:t></w:r></w:p>"
        with ZipFile(self.path, "w") as archive:
            archive.writestr("word/document.xml", xml + "</w:body></w:document>")

    def read(self, name="volume.docx"):
        return list(read_documents(self.path, name))

    def test_normalization(self):
        self.assertEqual(normalize("Въ совѣтѣ, чрезъ объявленіе"), "В совете, через объявление")
        self.assertEqual(normalize("май Ѳеодоръ"), "май Феодор")

    def test_generic_source(self):
        self.write("Письмо изъ Москвы", "Его Императорское Величество", "ы" * 2500)
        first, = self.read()
        self.assertEqual(first["chunks"][0][:16], "Письмо изъ Москв")
        self.assertEqual((first["year"], first["persons"], first["places"]), (None, [], ["Москва"]))
        self.assertLessEqual(max(map(len, first["chunks"])), 580)
        self.assertEqual(first["id"], self.read()[0]["id"])

    def test_unnumbered_first_and_repeated_numbers(self):
        self.write('Библиотека "Руниверс"', "Журналъ", "1-го генваря 1728 г.", "№ 2.",
                   "Письмо", "№ 2.", "Указъ", "№ 3.", "Письмо")
        rows = self.read("ВТС_V_том.docx")
        self.assertEqual(len({d["id"] for d in rows}), 3)
        self.assertEqual(rows[0]["year"], 1728)
        self.assertIn("Журналъ", rows[0]["chunks"][0])

    def test_invalid_xml(self):
        self.write("пример", doctype="<!DOCTYPE x>")
        with self.assertRaises(ValueError):
            self.read()
