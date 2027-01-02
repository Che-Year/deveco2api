#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DevEco2API 入口。"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import uvicorn

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

from deveco2api.auth import ensure_auth, login_interactive, save_login_result
from deveco2api.config import Config, load_config, save_config
from deveco2api.logger import setup_logger
from deveco2api.proxy import create_app

logger = setup_logger("deveco2api")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="DevEco2API: OpenAI & Anthropic 兼容 API 代理")
    parser.add_argument("--config", "-c", default="config.toml", help="配置文件路径")
    parser.add_argument("--host", help="监听 host")
    parser.add_argument("--port", type=int, help="监听 port")
    parser.add_argument("--no-browser", action="store_true", help="登录时不自动打开浏览器")
    parser.add_argument("--login", action="store_true", help="仅执行登录并保存 token")
    parser.add_argument("--force-login", action="store_true", help="强制重新执行浏览器 OAuth 登录并保存 token（桌面端重新登录使用）")
    parser.add_argument("--lazy-auth", action="store_true", help="未登录也先启动服务（供桌面端 UI 控制）")
    parser.add_argument("--login-relay", action="store_true", help="无头/远程登录：启动登录中继，浏览器（可经隧道）完成授权")
    parser.add_argument("--relay-port", type=int, default=8788, help="登录中继监听端口（默认 8788）")
    parser.add_argument("--access-key", default="", help="登录中继访问口令（默认随机生成并打印）")
    parser.add_argument("--tunnel", action="store_true", help="自动启动 cloudflared 快速隧道并打印外网地址")
    parser.add_argument("--timeout", type=int, default=600, help="等待浏览器回调超时秒数（默认 600）")
    parser.add_argument("--data-dir", default="", help="本地监控历史所在目录（默认用户数据目录，可用环境变量 DEVECO2API_DATA_DIR 覆盖）")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    config_path = Path(args.config)
    if not config_path.is_absolute():
        config_path = Path.cwd() / config_path

    if not config_path.exists():
        config = Config()
        save_config(config, config_path)
        logger.info("已初始化默认配置文件: %s", config_path)
    else:
        config = load_config(config_path)

    log_level = config.logging.get("level", "INFO")
    setup_logger("deveco2api", log_level)
    # 让子日志器也继承同一级别
    for child in ("deveco2api.auth", "deveco2api.proxy", "deveco2api.anthropic"):
        logging.getLogger(child).setLevel(log_level)

    if args.login_relay:
        from deveco2api.login_relay import login_via_relay
        try:
            login_via_relay(
                config, str(config_path),
                relay_port=args.relay_port, access_key=args.access_key,
                timeout_ms=args.timeout * 1000, tunnel=args.tunnel,
            )
        except Exception as e:
            logger.error("登录失败: %s", e)
            return 1
        return 0

    if args.login:
        ensure_auth(config, str(config_path))
        return 0

    if args.force_login:
        try:
            result = login_interactive(config)
            save_login_result(config, result, str(config_path))
        except Exception as e:
            logger.error("登录失败: %s", e)
            return 1
        return 0

    if not args.lazy_auth:
        access_token = ensure_auth(config, str(config_path))
        logger.info("access_token 已就绪: %s...", access_token[:16])
    elif config.deveco.auth.access_token:
        logger.info("检测到已保存的 access_token: %s...", config.deveco.auth.access_token[:16])
    else:
        logger.warning("当前未登录华为账号，请先在桌面端点击「登录华为账号」或运行 --login")

    host = args.host or config.server.host
    port = args.port or config.server.port
    history = Path(args.data_dir).expanduser() / "monitor-history.json" if args.data_dir else None
    app = create_app(config, str(config_path), monitor_path=history)

    logger.info("启动 OpenAI 兼容 API: http://%s:%s/v1/chat/completions", host, port)
    logger.info("启动 Anthropic 兼容 API: http://%s:%s/v1/messages", host, port)
    uvicorn.run(app, host=host, port=port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
