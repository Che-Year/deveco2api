#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""为 DeepSeek Harness (DSH) 的 DevEco2API provider 声明图片输入能力。

背景：DevEco2API 设置里的“图片模态透传”只控制代理层是否把 image_url 原样转发给上游；
DSH 在把图片送进请求之前，会先根据它自己的 provider 模型配置（cordis.patch.yml 里的
``input`` 列表）做能力预检。如果 ``deveco`` provider 下的模型没有声明 ``image``，DSH 会
直接提示“当前模型不支持图片，请切换支持图片的模型”，请求根本不会到达 DevEco2API。

本脚本只在 ``deveco`` provider（baseURL 指向 127.0.0.1:10102）块内：
- 在 baseURL 后添加 ``defaultInput: [text, image]``（如果还没有）；
- 给该 provider 的每个模型补上 ``input: [text, image]``（如果该模型还没有 input 字段）。
不会改动其他 provider 或其它配置；修改前自动备份为 ``<name>.bak-deveco-vision-<时间>``。

用法：
    python scripts/configure_dsh_image_input.py --config <DSH_HOME>/profiles/desktop/cordis.patch.yml
    # 或指定 DSH_HOME / 省略 --config（会自动查找常见位置）：
    python scripts/configure_dsh_image_input.py --dsh-home D:\\path\\to\\dsh-home

退出码：
    0  实际修改成功，或所有配置都已是最新
    2  --dry-run 且存在需要修改的文件（未写入任何文件）；--dry-run 且全部已是最新返回 0
    1  参数/IO/解析错误，或没有找到可处理的配置
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import time
from pathlib import Path

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE_URL_RE = re.compile(r"^(\s*)baseURL:\s*http://127\.0\.0\.1:10102/v1\s*$")
PROVIDER_RE = re.compile(r"^(\s*)deveco:\s*(?:#.*)?$")
MODEL_RE = re.compile(r"^(\s*)-\s+id:\s*(.+?)\s*$")


def _provider_ranges(lines: list[str]) -> list[tuple[int, int]]:
    """返回每个 deveco provider 块的 [start, end) 行号范围。"""
    ranges: list[tuple[int, int]] = []
    for i, line in enumerate(lines):
        m = PROVIDER_RE.match(line)
        if not m:
            continue
        base_indent = len(m.group(1))
        j = i + 1
        while j < len(lines):
            s = lines[j]
            if s.strip():
                indent = len(s) - len(s.lstrip(" "))
                # provider 的所有子项缩进都更深；遇到同级或更浅的下一项即说明当前块结束
                if indent <= base_indent:
                    break
            j += 1
        if any(BASE_URL_RE.match(x) for x in lines[i:j]):
            ranges.append((i, j))
    return ranges


def patch_dsh_text(text: str) -> tuple[str, int]:
    """返回 (新文本, 补上的 input 字段数量)；若已是目标形态则原样返回。

    只处理 baseURL 为 http://127.0.0.1:10102/v1 的 ``deveco`` provider 块。
    """
    lines = text.splitlines(keepends=True)
    ranges = _provider_ranges(lines)
    if not ranges:
        raise ValueError("未找到 baseURL 为 http://127.0.0.1:10102/v1 的 deveco provider 配置")
    added = 0
    # 从后往前修改，避免行号偏移
    for start, end in reversed(ranges):
        block = lines[start:end]
        block_text = "".join(block)
        new_block: list[str] = []
        if "defaultInput:" not in block_text:
            for line in block:
                new_block.append(line)
                m = BASE_URL_RE.match(line)
                if m:
                    new_block.append(f"{m.group(1)}defaultInput: [text, image]\n")
        else:
            new_block = list(block)

        final: list[str] = []
        idx = 0
        base_indent = len(PROVIDER_RE.match(new_block[0]).group(1))  # type: ignore[union-attr]
        while idx < len(new_block):
            line = new_block[idx]
            m = MODEL_RE.match(line)
            if not m or len(m.group(1)) <= base_indent:
                final.append(line)
                idx += 1
                continue
            item_indent = len(m.group(1))
            prop_indent = " " * (item_indent + 2)
            final.append(line)
            idx += 1
            has_input = False
            while idx < len(new_block):
                nl = new_block[idx]
                if nl.strip():
                    indent = len(nl) - len(nl.lstrip(" "))
                    if indent <= item_indent:
                        break
                    if re.match(r"^\s*input\s*:", nl):
                        has_input = True
                final.append(nl)
                idx += 1
            if not has_input:
                final.append(f"{prop_indent}input: [text, image]\n")
                added += 1
        lines[start:end] = final
    return "".join(lines), added


def discover_configs(dsh_home: Path | None) -> list[Path]:
    homes: list[Path] = []
    if dsh_home is not None:
        homes.append(dsh_home)
    env_home = os.environ.get("DSH_HOME")
    if env_home:
        homes.append(Path(env_home))
    homes.extend([
        Path.home() / ".dsh",
        Path(os.environ.get("APPDATA", "")) / "dsh-desktop",
    ])
    found: list[Path] = []
    for home in homes:
        if not home.exists():
            continue
        for p in sorted(home.glob("profiles/*/cordis.patch.yml")):
            if p not in found:
                found.append(p)
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="为 DeepSeek Harness 的 devco provider 声明图片输入能力")
    parser.add_argument("--config", help="DSH 的 cordis.patch.yml 路径")
    parser.add_argument("--dsh-home", help="DSH_HOME 目录（脚本会查找 profiles/*/cordis.patch.yml）")
    parser.add_argument("--dry-run", action="store_true", help="只显示改动，不写入文件")
    args = parser.parse_args(argv)

    candidates: list[Path]
    if args.config:
        p = Path(args.config).expanduser()
        if not p.is_file():
            print(f"配置文件不存在: {p}", file=sys.stderr)
            return 2
        candidates = [p]
    else:
        candidates = discover_configs(Path(args.dsh_home).expanduser() if args.dsh_home else None)
        if not candidates:
            print("未找到 DSH 的 cordis.patch.yml，请用 --config 指定路径（通常在 $DSH_HOME/profiles/<profile>/cordis.patch.yml）", file=sys.stderr)
            return 2

    fixed = 0
    already = 0
    would_change = 0
    failed = 0
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8")
            new_text, added = patch_dsh_text(text)
        except Exception as exc:
            print(f"[跳过] {path}: {exc}", file=sys.stderr)
            failed += 1
            continue
        if new_text == text:
            already += 1
            print(f"[已是最新] {path}（deveco 模型已声明 image 输入，未修改）")
            continue
        if args.dry_run:
            would_change += 1
            print(f"[需要修改] {path}：将补上 {added} 个模型的 input: [text, image] 与 defaultInput（dry-run，未写入）")
            continue
        backup = path.with_name(path.name + ".bak-deveco-vision-" + time.strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(path, backup)
        path.write_text(new_text, encoding="utf-8")
        fixed += 1
        print(f"[已修复] {path}：补上 {added} 个模型的 input: [text, image]，并设置 defaultInput")
        print(f"         备份: {backup.name}")
    if failed:
        print(f"完成但有错误：修复 {fixed} 个，已是最新 {already} 个，需要修改 {would_change} 个，失败 {failed} 个", file=sys.stderr)
        return 1
    if args.dry_run:
        print(f"dry-run 结果：{would_change} 个需要修改，{already} 个已是最新；未写入任何文件。")
        return 2 if would_change else 0
    if fixed:
        print(f"完成：已修复 {fixed} 个文件，{already} 个已是最新。")
        print("提示：保存后请重启 DeepSeek Harness（或重新选择一次模型），然后重新发送图片。")
    else:
        print(f"完成：所有 {already} 个配置都已是最新，无需修改。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
