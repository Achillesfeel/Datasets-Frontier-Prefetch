import unittest

import direct_run

import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unicodedata

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import count


def test_x092_folder_column_uses_display_width(tmp_path, capsys):
    # The index holds names as macOS or Linux lists them, so no such file system is needed.
    def nfd(text):
        return unicodedata.normalize("NFD", text)

    accented = nfd("Donn\u00e9es/\u00c9t\u00e9")
    # folder -> (the part that is shown, the spaces that fill it to 46 columns)
    cases = {
        accented: (accented, 35),
        "x\u0303": ("x\u0303", 45),                              # no composed form exists
        "\u0430\u0301": ("\u0430\u0301", 45),                    # Cyrillic, no composed form
        "\u2126": ("\u2126", 45),                                # NFC would change this character
        "\u65e5\u672c\u8a9e": ("\u65e5\u672c\u8a9e", 40),        # three wide characters
        nfd("\ud55c\uae00"): (nfd("\ud55c\uae00"), 42),          # Hangul split into letters
        nfd("\u304c"): (nfd("\u304c"), 44),                      # kana with a split voicing mark
        "a" * 45 + "x\u0303": ("a" * 45 + "x\u0303", 0),         # 47 code points, 46 columns
        "b" * 45 + "x\u0303tail": ("b" * 45 + "x\u0303", 0),     # the cut keeps the accent
        "c" * 45 + "\u65e5": ("c" * 45, 1),                      # a wide character does not fit in one column
        "d" * 50: ("d" * 46, 0),
    }
    table = "".join(f"5\t1\t0\t{folder}/a.txt\n" for folder in ["plain", *cases])
    (tmp_path / "files.tsv").write_text(table, encoding="utf-8", newline="\n")
    count.report(SimpleNamespace(index=str(tmp_path), depth=2, top=40))
    lines = capsys.readouterr().out.split("\n")
    plain = next(line for line in lines if line.startswith("plain"))
    assert plain[:46] == "plain" + " " * 41
    numbers = plain[46:]                                         # every folder has one file of the same size
    wrong = [ascii(folder) for folder, (shown, pad) in cases.items() if shown + " " * pad + numbers not in lines]
    assert wrong == []
    saved = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert set(saved) == {"plain", *cases}


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
