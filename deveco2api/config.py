# -*- coding: utf-8 -*-
"""config.toml 加载与持久化。"""

from __future__ import annotations

import os
import tempfile
import tomllib
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import tomli_w

# 默认模型。2026-12 上游把默认从 DeepSeek-V4.1-Flash-1017 换成 DeepSeek-V4.1-Flash-1214
# （/v1/models 已不再列出 1017）；旧配置里残留的 1017 在加载时按此迁移，避免卡在下线模型上。
DEFAULT_MODEL = "DeepSeek-V4.1-Flash-1214"
LEGACY_DEFAULT_MODEL = "DeepSeek-V4.1-Flash-1017"
DEFAULT_THINKING_MODELS = [DEFAULT_MODEL, "GLM-5.3"]


def _migrate_model_name(name: str) -> str:
    return DEFAULT_MODEL if name == LEGACY_DEFAULT_MODEL else name


@dataclass
class DevEcoAuthConfig:
    jwt_token: str = ""
    access_token: str = ""
    refresh_token: str = ""
    user_id: str = ""
    user_name: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DevEcoAuthConfig":
        return cls(
            jwt_token=data.get("jwt_token", ""),
            access_token=data.get("access_token", ""),
            refresh_token=data.get("refresh_token", ""),
            user_id=data.get("user_id", ""),
            user_name=data.get("user_name", ""),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "jwt_token": self.jwt_token,
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "user_id": self.user_id,
            "user_name": self.user_name,
        }


@dataclass
class DevEcoConfig:
    base_url: str = "https://cn.devecostudio.huawei.com"
    auth_url: str = "console/DevEcoIDE/apply"
    temp_token_check_url: str = "authrouter/auth/api/temptoken/check"
    jwt_token_check_url: str = "authrouter/auth/api/jwToken/check"
    app_id: str = "1008"
    callback_port: int = 10101
    model: str = DEFAULT_MODEL
    client: str = "cli"
    project: str = "global"
    user_agent: str = "deveco/0.2.0"
    keepalive_hours: float = 6.0  # token 保活刷新间隔（小时），0=关闭
    thinking_models: list[str] = field(default_factory=lambda: list(DEFAULT_THINKING_MODELS))  # 流式剥离思维链的模型
    # session_reuse: 客户端未带 session_id 时复用同一个上游会话。
    # 实测：上游真正会拦的是「新建会话」——约 5 次/分就 429 (UserSessionLimitExceeded)，
    # 而同一会话内连发 64 次（8 并发/17s）全 200；官方口径的 50 次/分是请求配额。
    # True 把实际可用速率从 ~5 次/分提到上游请求配额量级（Claude Code / ccswitch 强烈建议开启）。
    session_reuse: bool = True
    session_ttl_minutes: int = 30  # 复用会话的轮换间隔（分钟）
    # Anthropic /v1/messages 自动将 claude-* 模型名映射为 deveco.model
    auto_map_claude_models: bool = True
    # 可选的显式模型别名映射，例如 {"deepseek-1017": "..."}
    model_aliases: dict[str, str] = field(default_factory=dict)
    # pass_through_images: 强制将图片多模态内容透传给上游（开启后绕过 vision_models 白名单）
    pass_through_images: bool = False
    # vision_models: 这些模型收图，多模态 content 数组原样透传给上游。
    vision_models: list[str] = field(default_factory=lambda: ["Qwen3_VL_235B_A22B_Instruct", "Qwen3_5_397B_A17B_w8a8_single"])
    auth: DevEcoAuthConfig = field(default_factory=DevEcoAuthConfig)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DevEcoConfig":
        raw_aliases = data.get("model_aliases", {})
        aliases = {str(k): str(v) for k, v in raw_aliases.items()} if isinstance(raw_aliases, dict) else {}
        return cls(
            base_url=data.get("base_url", "https://cn.devecostudio.huawei.com"),
            auth_url=data.get("auth_url", "console/DevEcoIDE/apply"),
            temp_token_check_url=data.get(
                "temp_token_check_url", "authrouter/auth/api/temptoken/check"
            ),
            jwt_token_check_url=data.get(
                "jwt_token_check_url", "authrouter/auth/api/jwToken/check"
            ),
            app_id=str(data.get("app_id", "1008")),
            callback_port=int(data.get("callback_port", 10101)),
            model=_migrate_model_name(data.get("model") or DEFAULT_MODEL),
            client=data.get("client", "cli"),
            project=data.get("project", "global"),
            user_agent=data.get(
                "user_agent",
                "deveco/0.2.0",
            ),
            keepalive_hours=float(data.get("keepalive_hours", 6.0)),
            thinking_models=list(dict.fromkeys(
                _migrate_model_name(m) for m in (data.get("thinking_models") or DEFAULT_THINKING_MODELS)
            )),
            session_reuse=bool(data.get("session_reuse", True)),
            session_ttl_minutes=int(data.get("session_ttl_minutes", 30)),
            auto_map_claude_models=bool(data.get("auto_map_claude_models", True)),
            model_aliases=aliases,
            pass_through_images=bool(data.get("pass_through_images", False)),
            vision_models=list(data.get("vision_models", ["Qwen3_VL_235B_A22B_Instruct", "Qwen3_5_397B_A17B_w8a8_single"])),
            auth=DevEcoAuthConfig.from_dict(data.get("auth", {})),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_url": self.base_url,
            "auth_url": self.auth_url,
            "temp_token_check_url": self.temp_token_check_url,
            "jwt_token_check_url": self.jwt_token_check_url,
            "app_id": self.app_id,
            "callback_port": self.callback_port,
            "model": self.model,
            "client": self.client,
            "project": self.project,
            "user_agent": self.user_agent,
            "keepalive_hours": self.keepalive_hours,
            "thinking_models": self.thinking_models,
            "session_reuse": self.session_reuse,
            "session_ttl_minutes": self.session_ttl_minutes,
            "auto_map_claude_models": self.auto_map_claude_models,
            "model_aliases": self.model_aliases,
            "pass_through_images": self.pass_through_images,
            "vision_models": self.vision_models,
            "auth": self.auth.to_dict(),
        }


@dataclass
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 10102
    api_key: str = "sk-deveco2api"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ServerConfig":
        return cls(
            host=data.get("host", "127.0.0.1"),
            port=int(data.get("port", 10102)),
            api_key=data.get("api_key", "sk-deveco2api"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "host": self.host,
            "port": self.port,
            "api_key": self.api_key,
        }


@dataclass
class Config:
    server: ServerConfig = field(default_factory=ServerConfig)
    deveco: DevEcoConfig = field(default_factory=DevEcoConfig)
    logging: dict[str, Any] = field(default_factory=lambda: {"level": "INFO"})

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Config":
        return cls(
            server=ServerConfig.from_dict(data.get("server", {})),
            deveco=DevEcoConfig.from_dict(data.get("deveco", {})),
            logging=data.get("logging", {"level": "INFO"}),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "server": self.server.to_dict(),
            "deveco": self.deveco.to_dict(),
            "logging": self.logging,
        }


def load_config(path: str | Path = "config.toml") -> Config:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"配置文件不存在: {path.absolute()}")
    with path.open("rb") as f:
        data = tomllib.load(f)
    return Config.from_dict(data)


@contextmanager
def _config_lock(path: Path):
    # 独立锁文件在原子替换后仍指向同一个文件，Windows 端与 ConfigStore 共用。
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(path.name + ".lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def _write_config(config: Config, path: Path) -> None:
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", delete=False)
    try:
        with tmp:
            tomli_w.dump(config.to_dict(), tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def save_config(config: Config, path: str | Path = "config.toml") -> None:
    path = Path(path)
    with _config_lock(path):
        _write_config(config, path)


@contextmanager
def edit_config(path: str | Path, default: Config | None = None):
    """持锁读取并合并字段。已存在但无法解析的文件保留原样。"""
    path = Path(path)
    with _config_lock(path):
        config = load_config(path) if path.exists() else (default or Config())
        yield config
        _write_config(config, path)


def save_auth_to_config(config: Config, path: str | Path = "config.toml") -> None:
    with edit_config(path, config) as fresh:
        fresh.deveco.auth = config.deveco.auth
