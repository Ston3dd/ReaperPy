import base64, os, sys, tempfile, unittest, json
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import cheatfmt as C, gh_import
from aes_cbc import cbc_encrypt, pkcs7_pad
from pathlib import Path

SHN = (
    '<Trainer Game="Test Game" Moder="Alice, Bob" Cusa="CUSA12345" Version="01.05" Process="eboot.bin">'
    '<Cheat Text="Infinite HP"><Cheatline><Offset>751BF8</Offset><Section>0</Section>'
    '<ValueOn>90-90-90-90</ValueOn><ValueOff>FF-4B-1C-89</ValueOff></Cheatline></Cheat>'
    '<Cheat Text="Cave + (Test)">'
    '<Cheatline><Offset>10</Offset><Section>0</Section><ValueOn>E9-01-02-03-04-90-90-90</ValueOn>'
    '<ValueOff>00-00-00-00-00-00-00-00</ValueOff></Cheatline>'
    '<Cheatline><Offset>20</Offset><Section>0</Section><ValueOn>C3</ValueOn><ValueOff>55</ValueOff></Cheatline>'
    '</Cheat></Trainer>')

JSON = json.dumps({"name": "Test Game", "id": "cusa12345", "version": "01.05", "process": "eboot.bin",
                   "credits": ["Alice", "Bob"],
                   "mods": [{"name": "Infinite HP", "type": "checkbox",
                             "memory": [{"offset": "751BF8", "on": "90909090", "off": "FF4B1C89"}]},
                            {"name": "Cave", "type": "checkbox",
                             "memory": [{"offset": "10", "on": "E901020304909090", "off": "0000000000000000"},
                                        {"offset": "20", "on": "C3", "off": "55"}]}]})


def make_mc4(text):
    return base64.b64encode(cbc_encrypt(C.MC4_KEY, C.MC4_IV, pkcs7_pad(text.encode("utf-8"))))


class T(unittest.TestCase):
    def test_key_iv_lengths(self):
        self.assertEqual(len(C.MC4_KEY), 32)
        self.assertEqual(len(C.MC4_IV), 16)

    def test_parse_shn(self):
        back = C.parse_shn(SHN)
        self.assertEqual(back["id"], "CUSA12345")
        self.assertEqual(back["mods"][0]["memory"][0]["off"], "FF4B1C89")
        self.assertEqual(len(back["mods"][1]["memory"]), 2)

    def test_mc4_decrypts_to_the_same_document(self):
        back = C.parse_shn(C.decrypt_mc4(make_mc4(SHN)))
        self.assertEqual(back["mods"][0]["name"], "Infinite HP")
        self.assertEqual(back["mods"][1]["memory"][0]["on"], "E901020304909090")

    def test_parse_json(self):
        back = C.parse_json(JSON)
        self.assertEqual(back["id"], "CUSA12345")
        self.assertEqual(back["mods"][1]["memory"][1]["on"], "C3")
        self.assertEqual(back["version"], "01.05")

    def test_files_and_detect(self):
        with tempfile.TemporaryDirectory() as d:
            for ext, raw in (("json", JSON.encode("utf-8")), ("shn", SHN.encode("utf-8")), ("mc4", make_mc4(SHN))):
                p = os.path.join(d, "x." + ext)
                Path(p).write_bytes(raw)
                self.assertEqual(C.detect(p), ext)
                self.assertEqual(len(C.load_file(p)["mods"]), 2)
            # mc4 ohne Endung wird am Inhalt erkannt
            noext = os.path.join(d, "noext")
            Path(noext).write_bytes(make_mc4(SHN))
            self.assertEqual(C.detect(noext), "mc4")
            self.assertEqual(len(C.load_file(noext)["mods"]), 2)

    def test_broken_files_raise_format_error(self):
        with self.assertRaises(C.FormatError):
            C.decrypt_mc4(b"das ist keine mc4-datei")
        with self.assertRaises(C.FormatError):
            C.parse_json("{}")

    def test_import_into_patches(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.mc4")
            Path(p).write_bytes(make_mc4(SHN))
            notes = []
            w, sk = gh_import.import_into(d, p, 0x400000, 0x400000, notes=notes)
            self.assertEqual(len(w), 2)
            data = json.loads(Path(os.path.join(d, w[0])).read_text(encoding="utf-8"))
            self.assertIn("Variables", data)

    def test_other_section_skipped(self):
        doc = C.parse_json(JSON)
        doc["mods"][0]["memory"][0]["section"] = 2
        notes = []
        out = gh_import.convert(doc, notes=notes)
        self.assertEqual(len(out), 1)
        self.assertTrue(notes and "Section" in notes[0])


if __name__ == "__main__":
    unittest.main()
