"""Explicit source packaging: never copy an entire working directory."""
import hashlib
import json
from pathlib import Path
import zipfile

FILES = {"Dockerfile", ".dockerignore", ".gitignore", ".env.example", "requirements.txt", "package.json", "package-lock.json", "manage.py", "README.md"}
DIRECTORIES = {"accounts", "catalog", "classroom", "config", "contracts", "core", "lessons", "payments", "recordings", "reviews",
    "scheduling", "teachers", "whiteboard", "templates", "locale", "assets", "static", "frontend", "deploy", "scripts", "docs"}
EXCLUDED = {"__pycache__", "node_modules", ".venv", ".local", ".git", ".pytest_cache", "staticfiles"}
SUFFIXES = {".py", ".html", ".js", ".css", ".svg", ".ttf", ".md", ".txt", ".json", ".csv", ".png", ".po", ".yaml", ".yml", ".sh", ".ps1"}


def source_files(root):
    root = Path(root).resolve()
    candidates = [root / name for name in FILES if (root / name).exists()]
    for name in DIRECTORIES:
        folder = root / name
        if folder.is_symlink():
            raise ValueError("Source folders cannot be symbolic links")
        if folder.is_dir():
            candidates.extend(folder.rglob("*"))
    result = []
    for path in candidates:
        relative = path.relative_to(root)
        if any(part in EXCLUDED for part in relative.parts) or any(part.startswith(".") and part not in {".env.example", ".dockerignore", ".gitignore"} for part in relative.parts):
            continue
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError("Source files cannot point outside the project")
        if path.is_file() and (relative.as_posix() in FILES or path.suffix in SUFFIXES or path.name in {"Caddyfile", "Caddyfile.local", "Caddyfile.video-test", "Caddyfile.board-test", "LICENSE", ".env.example"}):
            result.append((relative.as_posix(), path))
    return sorted(result)


def build_release(root, target):
    files = source_files(root)
    manifest = {"format": 1, "scope": "source-only", "working_data_included": False, "files": {}}
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for relative, path in files:
            content = path.read_bytes()
            manifest["files"][relative] = {"bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
            archive.writestr("dars/" + relative, content)
        archive.writestr("dars/SOURCE-MANIFEST.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return manifest


def extract_release(archive_path, folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(archive_path) as archive:
        for entry in archive.infolist():
            parts = entry.filename.split("/")
            if parts[0] != "dars" or any(part in {"", ".", ".."} or "\\" in part or ":" in part for part in parts):
                raise ValueError("Invalid source archive path")
        manifest = json.loads(archive.read("dars/SOURCE-MANIFEST.json"))
        expected = {"dars/" + name for name in manifest["files"]} | {"dars/SOURCE-MANIFEST.json"}
        if set(archive.namelist()) != expected or len(archive.namelist()) != len(expected):
            raise ValueError("Source archive contents do not match the manifest")
        for name, check in manifest["files"].items():
            content = archive.read("dars/" + name)
            if len(content) != check["bytes"] or hashlib.sha256(content).hexdigest() != check["sha256"]:
                raise ValueError("Source archive checksum mismatch")
        archive.extractall(folder)
    return folder / "dars"
