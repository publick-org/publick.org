"""No script or worker here parses a town data file that has a format number itself.

A kind's format can be raised only once every reader of its file reads it through the engine's data_format
(load(), parse()), so an older layout is upgraded and a newer one refused (pipeline/data_format.py; the engine's
tests/test_data_format_readers.py checks pipeline/ the same way). This fails on a json.load() or json.loads() in
scripts/, workers/ or .github/scripts/ whose argument is, or was given by a name set from, an expression that names
one of those files: meetings.json, recordings.json, identities.json, run.json, or a summaries/ folder. A read it
finds that isn't of a versioned file is listed in ALLOWED, with why.

    PYTHONPATH=<engine> python -m unittest scripts/test_data_format_readers.py
"""

from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

from pipeline import data_format

ROOT = Path(__file__).resolve().parent.parent
FOLDERS = ("scripts", "workers", ".github/scripts")
# A versioned file's name or folder in the text of a path expression ("run.json", RUN_RECORD, "summaries").
VERSIONED = re.compile(r"""(?:meetings|recordings|identities|run)\.json|\bRUN_RECORD\b|["']summaries["']""")
# (path under the repository, function) -> why the read found there isn't of a versioned file.
ALLOWED: dict[tuple[str, str], str] = {
    ("workers/test_archive_only_aws.py", "test_a_config_written_kept_and_the_folder_made"):
        "a test reading back the empty meetings store the worker wrote, as the file's text",
}


def is_json_read(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("load", "loads")
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "json")


def own(scope: ast.AST):
    """The nodes of a function or module, not those of the functions defined in it (each is a scope of its own)."""
    todo = list(ast.iter_child_nodes(scope))
    while todo:
        node = todo.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            todo.extend(ast.iter_child_nodes(node))


def found(path: Path) -> list[tuple[str, str, int]]:
    """(file, function, line) of each json read in a file whose argument names a versioned file."""
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    out = []
    scopes = [(f.name, f) for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))]
    scopes.append(("<module>", tree))
    for name, scope in scopes:
        # What each name in this scope was set to, as text.
        given = {t.id: ast.get_source_segment(text, n.value) or "" for n in own(scope) if isinstance(n, ast.Assign)
                 for t in n.targets if isinstance(t, ast.Name)}
        for node in own(scope):
            if not is_json_read(node) or not node.args:
                continue
            argument = ast.get_source_segment(text, node.args[0]) or ""
            names = {n.id for n in ast.walk(node.args[0]) if isinstance(n, ast.Name)}
            if VERSIONED.search(argument) or any(VERSIONED.search(given.get(n, "")) for n in names):
                out.append((str(path.relative_to(ROOT)), name, node.lineno))
    return sorted(set(out))


class DataFormatReaders(unittest.TestCase):
    def test_no_script_parses_a_versioned_file_itself(self):
        flagged = [f for folder in FOLDERS for p in sorted((ROOT / folder).glob("*.py")) for f in found(p)
                   if (f[0], f[1]) not in ALLOWED]
        self.assertEqual(flagged, [], "read these with data_format.load() or parse(), or list them in ALLOWED with why")

    def test_a_direct_read_is_found(self):
        import tempfile
        source = ('import json\n\ndef f(data):\n    run = json.loads((data / "run.json").read_text())\n'
                  '    path = data / "meetings" / "recordings.json"\n    return json.load(path.open()), run\n\n'
                  'def g(path):\n    return json.loads(path.read_text())\n')
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "reader.py"
            file.write_text(source, encoding="utf-8")
            global ROOT
            before, ROOT = ROOT, Path(tmp)
            try:
                self.assertEqual([(name, line) for _, name, line in found(file)], [("f", 4), ("f", 6)])
            finally:
                ROOT = before

    def test_every_kind_is_looked_for(self):
        """Each kind's file is one VERSIONED names, so a kind added to data_format is added here too."""
        for kind, path in data_format.FILES.items():
            self.assertTrue(VERSIONED.search(path) or path.startswith("summaries/"), kind)


if __name__ == "__main__":
    unittest.main()
