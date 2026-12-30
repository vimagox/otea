"""Load and check a watch folder's watch.toml."""
import tomllib
from pathlib import Path

CONFIG = "watch.toml"
BACKENDS = ("claude-cli", "anthropic-api")
_TYPES = {"string", "integer", "number", "boolean"}


class ConfigError(Exception):
    pass


def load(root="."):
    root = Path(root).resolve()
    path = root / CONFIG
    if not path.exists():
        raise ConfigError(f"no {CONFIG} in {root}; create one with `otea init {root}`")
    try:
        with open(path, "rb") as f:
            cfg = tomllib.load(f)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: {exc}") from None
    cfg["root"] = root
    _defaults(cfg)
    check(cfg)
    return cfg


def _defaults(cfg):
    cfg.setdefault("collect", {}).setdefault("max_age_days", 14)
    models = cfg.setdefault("models", {})
    models.setdefault("backend", "claude-cli")
    models.setdefault("extract", "sonnet")
    models.setdefault("brief", "sonnet")
    cfg.setdefault("store", {}).setdefault("path", "data/otea.db")
    cfg.setdefault("findings", {})
    cfg.setdefault("extract", {}).setdefault("prompt", "prompts/extract.md")
    brief = cfg.setdefault("brief", {})
    brief.setdefault("prompt", "prompts/brief.md")
    brief.setdefault("heading", "Brief")
    brief.setdefault("findings_name", "findings")
    cfg.setdefault("eval", {}).setdefault("labels", "evals/extract.jsonl")


def check(cfg):
    name = cfg.get("instance", {}).get("name")
    if not name or ":" in name:
        raise ConfigError("[instance] name is required and cannot contain ':'")
    if cfg["models"]["backend"] not in BACKENDS:
        raise ConfigError(f"[models] backend must be one of {', '.join(BACKENDS)}")
    fields = cfg.get("fields")
    if not fields:
        raise ConfigError("[fields] must define at least one field")
    for field, spec in fields.items():
        if spec.get("type") not in _TYPES:
            raise ConfigError(f"fields.{field}: type must be one of {sorted(_TYPES)}")
    for role in ("summary", "quote"):
        if cfg["findings"].get(role) not in fields:
            raise ConfigError(f"[findings] {role} must name one of the fields")
    for role in ("rank", "group"):
        value = cfg["findings"].get(role)
        if value is not None and value not in fields:
            raise ConfigError(f"[findings] {role} must name one of the fields")
    hook = cfg.get("after_brief", {}).get("command")
    if hook is not None and (not isinstance(hook, list) or not hook or not all(isinstance(a, str) for a in hook)):
        raise ConfigError("[after_brief] command must be a non-empty list of strings")


def prompt(cfg, step):
    """The system prompt of a step, read from the file the config names."""
    return (cfg["root"] / cfg[step]["prompt"]).read_text(encoding="utf-8").rstrip("\n")


def store_path(cfg):
    return cfg["root"] / cfg["store"]["path"]


def field_names(cfg):
    return list(cfg["fields"])


def extract_schema(cfg):
    """The JSON schema extract asks the model to fill, built from the [fields] table."""
    props = {"id": {"type": "integer"}}
    for name, spec in cfg["fields"].items():
        props[name] = {"type": spec["type"]}
        if "enum" in spec:
            props[name]["enum"] = list(spec["enum"])
    return {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {"type": "object", "properties": props, "required": list(props)},
            }
        },
        "required": ["items"],
    }
