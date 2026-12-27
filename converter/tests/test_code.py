"""The code itself: no Python has a warning about it, and it needs only what comes with Python (CLAUDE.md, rule 7)."""
import ast
import importlib.util
import unittest
import warnings
from pathlib import Path

CONVERTER = Path(__file__).resolve().parent.parent


def imports(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level:
            yield node.module


class CodeTests(unittest.TestCase):
    def test_no_warnings(self):
        """Newer Pythons say on the command line what older ones keep to themselves, in the middle of our own messages."""
        for path in sorted(CONVERTER.rglob("*.py")):
            with self.subTest(path.name), warnings.catch_warnings():
                warnings.simplefilter("error")
                compile(path.read_bytes(), str(path), "exec", dont_inherit=True)

    def test_only_what_comes_with_python(self):
        """A package that happens to be installed on this Mac isn't there on others."""
        found = {name.partition(".")[0]: path.name for path in sorted((CONVERTER / "gametransfer").rglob("*.py"))
                 for name in imports(ast.parse(path.read_bytes()))}
        self.assertGreater(len(found), 30)
        for name, path in found.items():
            spec = importlib.util.find_spec(name)
            self.assertIsNotNone(spec, f"{path} imports {name}")
            self.assertNotIn("site-packages", str(spec.origin), f"{path} imports {name}")


if __name__ == "__main__":
    unittest.main()
