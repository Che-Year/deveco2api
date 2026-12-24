#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP_NAME="DevEco2API"
DIST_DIR="$ROOT_DIR/dist"
APP_BUNDLE="$DIST_DIR/${APP_NAME}.app"
CONTENTS_DIR="$APP_BUNDLE/Contents"
MACOS_DIR="$CONTENTS_DIR/MacOS"
RESOURCES_DIR="$CONTENTS_DIR/Resources"
BACKEND_DIR="$RESOURCES_DIR/backend"
DMG_PATH="$DIST_DIR/${APP_NAME}-macOS.dmg"
DMG_STAGING="$DIST_DIR/dmg_staging"

echo "==> 1/6 准备输出目录: $APP_BUNDLE"
rm -rf "$APP_BUNDLE" "$DMG_PATH" "$DMG_STAGING"
mkdir -p "$MACOS_DIR" "$BACKEND_DIR"

echo "==> 2/6 同步 Python 依赖 (.venv)"
if [ ! -x "$ROOT_DIR/.venv/bin/python" ]; then
    (cd "$ROOT_DIR" && uv sync)
fi

echo "==> 3/6 编译原生 SwiftUI 应用"
swiftc \
    -O \
    -parse-as-library \
    -framework SwiftUI \
    -framework AppKit \
    "$ROOT_DIR/macos/DevEco2APIApp.swift" \
    -o "$MACOS_DIR/$APP_NAME"

echo "==> 4/6 打包 Info.plist、图标与后端源码"
cp "$ROOT_DIR/macos/Info.plist" "$CONTENTS_DIR/Info.plist"
if [ -f "$ROOT_DIR/macos/AppIcon.icns" ]; then
    cp "$ROOT_DIR/macos/AppIcon.icns" "$RESOURCES_DIR/AppIcon.icns"
fi
cp "$ROOT_DIR/main.py" "$BACKEND_DIR/main.py"
cp "$ROOT_DIR/config.example.toml" "$BACKEND_DIR/config.example.toml"
cp -R "$ROOT_DIR/deveco2api" "$BACKEND_DIR/deveco2api"
find "$BACKEND_DIR" -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true

# 记录本机 uv .venv python 路径，确保 .app 移到 /Applications 也可直接运行
printf "%s\n" "$ROOT_DIR/.venv/bin/python" > "$RESOURCES_DIR/python_path.txt"

echo "==> 5/6 Ad-hoc 签名"
codesign --force --deep --sign - "$APP_BUNDLE"

echo "==> 6/6 生成 DMG 安装镜像: $DMG_PATH"
mkdir -p "$DMG_STAGING"
cp -R "$APP_BUNDLE" "$DMG_STAGING/${APP_NAME}.app"
ln -s /Applications "$DMG_STAGING/Applications"
hdiutil create \
    -volname "$APP_NAME" \
    -srcfolder "$DMG_STAGING" \
    -ov \
    -format UDZO \
    "$DMG_PATH" >/dev/null
rm -rf "$DMG_STAGING"

echo ""
echo "打包完成:"
echo "  APP: $APP_BUNDLE"
echo "  DMG: $DMG_PATH"
