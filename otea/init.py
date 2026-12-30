"""`otea init`: a new watch folder from a template."""
import re
import shutil
from importlib import resources
from pathlib import Path

from .config import CONFIG

TEMPLATES = ("community", "jobs", "blank")


def instance_name(folder):
    name = re.sub(r"[^a-z0-9-]+", "-", Path(folder).resolve().name.lower()).strip("-")
    return name or "watch"


def init(folder, template="community"):
    if template not in TEMPLATES:
        raise ValueError(f"unknown template {template!r}; choose one of {', '.join(TEMPLATES)}")
    folder = Path(folder)
    if (folder / CONFIG).exists():
        raise FileExistsError(f"{folder / CONFIG} already exists; nothing was changed")
    source = resources.files("otea") / "templates" / template
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    with resources.as_file(source) as src:
        for path in sorted(Path(src).rglob("*")):
            if path.is_dir() or "__pycache__" in path.parts:
                continue
            rel = path.relative_to(src)
            # Packaging drops dotfiles, so the template keeps them without the dot.
            if rel.name == "gitignore":
                rel = rel.with_name(".gitignore")
            target = folder / rel
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if rel.name == CONFIG:
                target.write_text(path.read_text(encoding="utf-8").replace("{{name}}", instance_name(folder)),
                                  encoding="utf-8")
            else:
                shutil.copyfile(path, target)
            written.append(rel.as_posix())
    return written
