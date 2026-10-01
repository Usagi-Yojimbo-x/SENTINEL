"""Config loading and the paid-response cache."""

import hashlib
import json
from pathlib import Path
import yaml
from pydantic import BaseModel


def load_config(path: Path) -> dict:
    """Load a YAML config file into a dict."""
    with open(path) as f:
        return yaml.safe_load(f)

def cache_key(
    file_hash: str, model_id: str, prompt: str, schema: type[BaseModel]
) -> str:
    """Hash file, model, prompt, and schema into one cache filename."""
    # Hash the prompt and the schema themselves instead of a hand-maintained
    # version number — editing either invalidates the entry on its own, so a
    # stale answer can't survive a prompt tweak nobody remembered to bump.
    parts = [
        file_hash,
        model_id,
        prompt,
        json.dumps(schema.model_json_schema(), sort_keys=True),
    ]
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def cache_read(cache_dir: Path, key: str) -> dict | None:
    """Return the cached payload for `key`, or None if it isn't cached yet."""
    path = cache_dir / f"{key}.json"
    if not path.exists():
        return None
    with path.open() as f:
        return json.load(f)


def cache_write(cache_dir: Path, key: str, payload: dict) -> None:
    """Write `payload` to the cache under `key`, creating the directory if needed."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    # ensure_ascii=False so Korean stays readable on disk.
    with (cache_dir / f"{key}.json").open("w") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
