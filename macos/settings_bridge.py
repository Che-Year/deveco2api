"""Read and merge the macOS editor's changes under the backend configuration lock."""
import json
from pathlib import Path
import sys

sys.path.insert(0, sys.argv[1])

from deveco2api.config import (
    AliasError,
    Config,
    _atomic_write_toml,
    _config_lock,
    _read_raw_toml,
    validate_model_aliases,
)


def snapshot(config):
    gateway = config.deveco
    return {
        "host": config.server.host,
        "port": config.server.port,
        "api_key": config.server.api_key,
        "model": gateway.model,
        "session_reuse": gateway.session_reuse,
        "auto_map_claude_models": gateway.auto_map_claude_models,
        "pass_through_images": gateway.pass_through_images,
        "thinking_models": gateway.thinking_models,
        "vision_models": gateway.vision_models,
        "aliases": gateway.model_aliases,
        "logged_in": bool(gateway.auth.access_token),
        "user_name": gateway.auth.user_name or "",
    }


def apply_changes(raw, payload):
    for field, value in payload["fields"].items():
        if field in {"host", "port", "api_key"}:
            table = "server"
        elif field in {"model", "session_reuse", "auto_map_claude_models", "pass_through_images"}:
            table = "deveco"
        else:
            raise ValueError("Unknown setting")
        raw.setdefault(table, {})[field] = value
    before = payload["original"]
    edited = validate_model_aliases(payload["aliases"])
    if before == edited:
        return
    aliases = raw.setdefault("deveco", {}).setdefault("model_aliases", {})
    for key in before.keys() | edited.keys():
        if before.get(key) == edited.get(key):
            continue
        if aliases.get(key) not in (before.get(key), edited.get(key)):
            raise AliasError(f"别名 {key} 已被其他进程修改，请重新加载别名。")
        if key in edited:
            aliases[key] = edited[key]
        else:
            aliases.pop(key, None)
    validate_model_aliases(aliases)


def sync(path, payload):
    with _config_lock(path):
        exists = path.exists()
        if exists:
            raw = _read_raw_toml(path)
        elif payload is not None:
            raise FileNotFoundError(path)
        else:
            raw = Config().to_dict()
        if payload is not None:
            apply_changes(raw, payload)
        view = snapshot(Config.from_dict(raw))
        if not exists or payload is not None:
            # Keep unknown sections and newer authentication fields intact.
            _atomic_write_toml(raw, path)
        return view


if __name__ == "__main__":
    try:
        print(json.dumps(sync(Path(sys.argv[2]), json.load(sys.stdin))))
    except AliasError as error:
        print(json.dumps({"error": str(error)}))
    except (OSError, TypeError, ValueError, AttributeError):
        print(json.dumps({"error": "无法读取或更新配置，请检查配置文件及目录权限。"}))
