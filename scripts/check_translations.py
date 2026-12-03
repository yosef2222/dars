"""Check that project-owned Python/template messages have Arabic translations."""
import ast
import re
from pathlib import Path

import polib

ROOT = Path(__file__).resolve().parent.parent
messages = set()
paths = [path for folder in ("accounts", "teachers", "contracts", "catalog", "payments", "scheduling", "classroom", "whiteboard", "recordings", "lessons", "reviews", "core") for path in (ROOT / folder).rglob("*.py")]
for path in paths:
    if "tests" in path.parts or "migrations" in path.parts:
        continue
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            if name in ("_", "gettext", "gettext_lazy", "gettext_noop") and isinstance(node.args[0].value, str):
                messages.add(node.args[0].value)
for path in (ROOT / "templates").rglob("*"):
    if not path.is_file():
        continue
    text = path.read_text(encoding="utf-8")
    for match in re.finditer(r"{%\s*translate\s+([\"'])(.*?)\1\s*%}", text):
        messages.add(match.group(2))
    for match in re.finditer(r"{%\s*blocktranslate[^%]*%}(.*?){%\s*endblocktranslate\s*%}", text, re.S):
        messages.add(re.sub(r"{{\s*(\w+)\s*}}", r"%(\1)s", match.group(1)))
catalog = polib.pofile(str(ROOT / "locale/ar/LC_MESSAGES/django.po"))
translated = {entry.msgid for entry in catalog if entry.msgstr and not entry.obsolete}
missing = messages - translated
for message in sorted(missing):
    print("MISSING:", repr(message))
if missing:
    raise SystemExit(1)
print(f"Arabic catalog covers all {len(messages)} project messages.")
