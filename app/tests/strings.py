"""Compares the texts in the app's code with a translation.

    python3 strings.py <folder with .stringsdata files> <Localizable.strings>

`swiftc -emit-localized-strings` writes the .stringsdata files: every text the window looks up, as the key it uses.
Exit code 0 when each has a translation with the same placeholders, and no translation is left over.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

PLACEHOLDER = re.compile(r"%(?:\d+\$)?(@|lld|lf|%)")


def main():
    folder, strings = Path(sys.argv[1]), sys.argv[2]
    used = {entry["key"] for path in folder.glob("*.stringsdata")
            for entry in json.loads(path.read_text(encoding="utf-8"))["tables"].get("Localizable", [])}
    translated = json.loads(subprocess.run(["/usr/bin/plutil", "-convert", "json", "-o", "-", strings],
                                           check=True, stdout=subprocess.PIPE).stdout)
    lines = re.findall(r'^"(.*)" = ".*";$', Path(strings).read_text(encoding="utf-8"), re.MULTILINE)
    problems = [f"not translated: {key}" for key in sorted(used - set(translated))]
    problems += [f"not used any more: {key}" for key in sorted(set(translated) - used)]
    problems += [f"translated twice: {line}" for line in sorted({line for line in lines if lines.count(line) > 1})]
    problems += [f"other placeholders: {key}" for key in sorted(used & set(translated))
                 if sorted(PLACEHOLDER.findall(key)) != sorted(PLACEHOLDER.findall(translated[key]))]
    if not used:
        problems.append(f"no texts found in {folder}")
    print("\n".join(problems) if problems else f"{len(used)} texts, all translated")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
