#!/bin/bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
mkdir -p dist
rm -f -- dist/datada-prototype.zip

.venv/bin/python - <<'PY'
from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

root = Path.cwd()
archive = root / "dist/datada-prototype.zip"
required_files = (
    "README.md", "requirements.txt", "pytest.ini", ".env.example", ".gitignore",
    "AGENTS.md", "GROK.md", ".claude/settings.json", "tasks.md",
)
required_dirs = (
    ".claude/hooks", "core", "retrieval", "llm", "app", "eval", "data",
    "tests", "docs", "ai-workflow", "handoff", "scripts", "slides/project",
)
excluded_names = {".env", ".venv", "__pycache__", ".pytest_cache", "todo.md", ".DS_Store"}
excluded_paths = {".claude/launch.json"}
files = set()


def collect(path):
    relative = path.relative_to(root)
    if excluded_names.intersection(relative.parts) or relative.as_posix() in excluded_paths:
        return
    if path.is_symlink():
        raise ValueError(f"不打包符號連結：{relative}")
    if path.is_dir():
        for child in sorted(path.iterdir()):
            collect(child)
    elif path.is_file():
        files.add(relative.as_posix())
    else:
        raise FileNotFoundError(f"缺少交付檔案：{relative}")


for name in required_files:
    path = root / name
    if not path.is_file():
        raise FileNotFoundError(f"缺少交付檔案：{name}")
    collect(path)
for name in required_dirs:
    path = root / name
    if not path.is_dir():
        raise FileNotFoundError(f"缺少交付目錄：{name}")
    collect(path)
for path in sorted((root / "logs").glob("eval-*.json")):
    collect(path)
for path in sorted((root / "logs").glob("real-api-*.txt")):
    collect(path)
for path in sorted((root / "logs").glob("raw-final-*.json")):
    collect(path)
collect(root / "logs/git-log.txt")
collect(root / "logs/replay-v31.txt")
screens = root / "logs/screens"
if screens.exists() or screens.is_symlink():
    collect(screens)

try:
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as package:
        for name in sorted(files):
            package.write(root / name, name)
        if not any(name.startswith("logs/screens/") for name in files):
            package.writestr("logs/screens/", b"")
except BaseException:
    archive.unlink(missing_ok=True)
    raise

with ZipFile(archive) as package:
    count = len(package.namelist())
digest = sha256()
with archive.open("rb") as stream:
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(block)
print(f"交付檔案：{archive}")
print(f"檔案清單數：{count}（{len(files)} 個檔案，{count - len(files)} 個空目錄）")
print(f"大小：{archive.stat().st_size} bytes")
print(f"SHA-256：{digest.hexdigest()}")
PY
