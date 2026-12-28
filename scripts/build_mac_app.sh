#!/usr/bin/env bash
set -euo pipefail

# Build DevEco2API for macOS.
#
# 输出 dist/DevEco2API.app（universal2：x86_64 + arm64）与 dist/DevEco2API-macOS.dmg。
# - SwiftUI 前端：同一份源码分别以 x86_64、arm64 编译后 lipo 合成 universal2。
# - 后端 Python：普通构建沿用本机 .venv（x86_64 / arm64 宿主机原生解释器）；
#   当需要 arm64 运行时（在 Intel 上构建、或 CI macos-latest 需要可独立运行的 arm64.app）时，
#   额外把 python-build-standalone 的 arm64 Python 3.13 运行时与 arm64 依赖打进
#   Contents/Resources/python-arm64/，不依赖用户机器上的 Python。
#   开关：DE2A_BUILD_ARM64=0 可禁用 arm64 运行时（只出 x86_64）；=1 强制。
#
# 环境变量（arm64 运行时）：
#   DE2A_ARM64_PYTHON_URL   默认使用下面 pin 的 python-build-standalone 3.13.18 资产
#   DE2A_ARM64_PYTHON_SHA256 对应 tarball 的 sha256（默认 pin 值）
#   DE2A_ARM64_PY_URL / DE2A_ARM64_PY_SHA256  单独覆盖 arm64 Python 下载（缓存目录用）
#   DE2A_UV                 uv 可执行文件（默认 PATH 里的 uv）
#   DE2A_REQUIREMENTS       可选：跳过 uv export 直接用 requirements 文件（离线/镜像场景）

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP_NAME="DevEco2API"
DIST_DIR="$ROOT_DIR/dist"
APP_BUNDLE="$DIST_DIR/${APP_NAME}.app"
CONTENTS_DIR="$APP_BUNDLE/Contents"
MACOS_DIR="$CONTENTS_DIR/MacOS"
RESOURCES_DIR="$CONTENTS_DIR/Resources"
BACKEND_DIR="$RESOURCES_DIR/backend"
PY_ARM64_DIR="$RESOURCES_DIR/python-arm64"
DMG_PATH="$DIST_DIR/${APP_NAME}-macOS.dmg"
DMG_STAGING="$DIST_DIR/dmg_staging"
PY_CACHE_DIR="${DE2A_PY_CACHE_DIR:-$ROOT_DIR/.cache/macos-arm64-python}"

# python-build-standalone（uv 同一上游 releases.astral.sh 镜像），3.13.18 / 20261215
ARM64_PY_URL_DEFAULT='https://releases.astral.sh/github/python-build-standalone/releases/download/20261215/cpython-3.13.18%2B20261215-aarch64-apple-darwin-install_only_stripped.tar.gz'
ARM64_PY_SHA_DEFAULT='d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8'
ARM64_PY_URL="${DE2A_ARM64_PY_URL:-$ARM64_PY_URL_DEFAULT}"
ARM64_PY_SHA="${DE2A_ARM64_PY_SHA256:-$ARM64_PY_SHA_DEFAULT}"
ARM64_PY_DIR_VERSION='3.13.18-macos-aarch64-none'
MIN_MACOS='13.0'
UV_BIN="${DE2A_UV:-$(command -v uv || true)}"

BUILD_ARM64="${DE2A_BUILD_ARM64:-auto}"
ARCH="$(uname -m)"
if [ "$BUILD_ARM64" = "auto" ]; then
    # 规范输入：Intel 或 arm64 本机都构建 universal（arm64 运行时随包），CI macos-latest 亦如此。
    BUILD_ARM64=1
fi
if [ "$BUILD_ARM64" != "0" ] && [ "$BUILD_ARM64" != "1" ]; then
    echo "DE2A_BUILD_ARM64 只能是 0/1/auto" >&2
    exit 2
fi

ARM64_NOTE="内置"
[ "$BUILD_ARM64" = "1" ] || ARM64_NOTE="跳过"
echo "==> 1/7 准备输出目录: ${APP_BUNDLE}（host=${ARCH}, arm64 运行时=${ARM64_NOTE}）"
rm -rf "$APP_BUNDLE" "$DMG_PATH" "$DMG_STAGING"
mkdir -p "$MACOS_DIR" "$RESOURCES_DIR/backend"

echo "==> 2/7 同步本机 Python 依赖 (.venv，x86_64 后端以此解释器运行)"
if [ ! -x "$ROOT_DIR/.venv/bin/python" ]; then
    (cd "$ROOT_DIR" && uv sync)
fi

echo "==> 3/7 编译原生 SwiftUI 应用（x86_64 + arm64 → universal2）"
X86_BIN_DIR="$DIST_DIR/macos-build/x86_64"
ARM_BIN_DIR="$DIST_DIR/macos-build/arm64"
rm -rf "$X86_BIN_DIR" "$ARM_BIN_DIR"
mkdir -p "$X86_BIN_DIR" "$ARM_BIN_DIR"
compile_swift() {
    local arch="$1" out="$2"
    swiftc \
        -O \
        -parse-as-library \
        -target "${arch}-apple-macosx${MIN_MACOS}" \
        -framework SwiftUI \
        -framework AppKit \
        "$ROOT_DIR/macos/DevEco2APIApp.swift" \
        -o "$out"
}
compile_swift x86_64 "$X86_BIN_DIR/$APP_NAME"
compile_swift arm64 "$ARM_BIN_DIR/$APP_NAME"
lipo -create "$X86_BIN_DIR/$APP_NAME" "$ARM_BIN_DIR/$APP_NAME" -output "$MACOS_DIR/$APP_NAME"
FRONT_ARCHS="$(lipo -archs "$MACOS_DIR/$APP_NAME")"
echo "   前端 Mach-O 架构: $FRONT_ARCHS"

echo "==> 4/7 打包 Info.plist、图标与后端源码"
cp "$ROOT_DIR/macos/Info.plist" "$CONTENTS_DIR/Info.plist"
if [ -f "$ROOT_DIR/macos/AppIcon.icns" ]; then
    cp "$ROOT_DIR/macos/AppIcon.icns" "$RESOURCES_DIR/AppIcon.icns"
fi
cp "$ROOT_DIR/main.py" "$BACKEND_DIR/main.py"
cp "$ROOT_DIR/config.example.toml" "$BACKEND_DIR/config.example.toml"
cp -R "$ROOT_DIR/deveco2api" "$BACKEND_DIR/deveco2api"
find "$BACKEND_DIR" -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true

if [ "$BUILD_ARM64" = "1" ]; then
    echo "==> 5/7 打包 arm64 Python 运行时 + arm64 依赖（python-build-standalone 3.13.18）"
    if [ -z "$UV_BIN" ] || [ ! -x "$UV_BIN" ]; then
        echo "需要 uv 来准备 arm64 Python 依赖（见 README 的 macOS 打包前置条件），或设 DE2A_BUILD_ARM64=0 仅构建 x86_64。" >&2
        exit 1
    fi
    mkdir -p "$PY_CACHE_DIR"
    TARBALL="$PY_CACHE_DIR/$(basename "$ARM64_PY_URL")"
    if [ ! -f "$TARBALL" ] || [ "$(shasum -a 256 "$TARBALL" | awk '{print $1}')" != "$ARM64_PY_SHA" ]; then
        echo "   下载 arm64 Python 运行时: $ARM64_PY_URL"
        curl -fSL --retry 3 --retry-delay 2 -o "$TARBALL.part" "$ARM64_PY_URL"
        ACTUAL_SHA="$(shasum -a 256 "$TARBALL.part" | awk '{print $1}')"
        if [ "$ACTUAL_SHA" != "$ARM64_PY_SHA" ]; then
            echo "arm64 Python 运行时 SHA256 不匹配: got $ACTUAL_SHA want $ARM64_PY_SHA" >&2
            rm -f "$TARBALL.part"
            exit 1
        fi
        mv "$TARBALL.part" "$TARBALL"
    fi
    echo "   arm64 Python 运行时 SHA256 校验通过: $ARM64_PY_SHA"
    PY_EXTRACT_DIR="$PY_CACHE_DIR/$ARM64_PY_DIR_VERSION"
    if [ ! -x "$PY_EXTRACT_DIR/bin/python3.13" ]; then
        rm -rf "$PY_EXTRACT_DIR" "$PY_EXTRACT_DIR.part"
        mkdir -p "$PY_EXTRACT_DIR.part"
        tar -xzf "$TARBALL" -C "$PY_EXTRACT_DIR.part"
        rm -rf "$PY_EXTRACT_DIR"
        mv "$PY_EXTRACT_DIR.part/python" "$PY_EXTRACT_DIR"
        rmdir "$PY_EXTRACT_DIR.part"
    fi

    # arm64 依赖：按 uv.lock 的记录版本、按 macos_aarch64 + CPython 3.13 目标安装（不需要执行 arm64 Python）。
    ARM64_REQ="$PY_CACHE_DIR/requirements-arm64.txt"
    if [ -n "${DE2A_REQUIREMENTS:-}" ]; then
        cp "$DE2A_REQUIREMENTS" "$ARM64_REQ"
    else
        "$UV_BIN" export --project "$ROOT_DIR" --frozen --no-hashes --no-dev -o "$ARM64_REQ" >/dev/null
    fi
    ARM64_SITE_STAGE="$PY_CACHE_DIR/site-packages-arm64"
    rm -rf "$ARM64_SITE_STAGE"
    mkdir -p "$ARM64_SITE_STAGE"
    "$UV_BIN" pip install \
        --python-platform aarch64-apple-darwin \
        --python-version 3.13 \
        --target "$ARM64_SITE_STAGE" \
        --no-deps \
        --only-binary=:all: \
        -r "$ARM64_REQ" >/dev/null
    # 逐项确认所有编译扩展都是 arm64（防止误装 x86_64-only wheel 导致 arm64 上崩溃）
    while IFS= read -r -d '' so; do
        ARCHS_OUT="$(lipo -archs "$so" 2>/dev/null || true)"
        case "$ARCHS_OUT" in
            *arm64*) ;;
            *) echo "arm64 依赖中出现非 arm64 二进制: $so ($ARCHS_OUT)" >&2; exit 1;;
        esac
    done < <(find "$ARM64_SITE_STAGE" -type f -name '*.so' -print0)

    # 精简：去掉自带 pip / site-packages 示例（运行时只需要标准库 + 上面安装的依赖）
    rm -rf "$PY_ARM64_DIR"
    mkdir -p "$PY_ARM64_DIR"
    cp -R "$PY_EXTRACT_DIR/." "$PY_ARM64_DIR/"
    rm -rf "$PY_ARM64_DIR/lib/python3.13/site-packages"
    mkdir -p "$PY_ARM64_DIR/lib/python3.13/site-packages"
    cp -R "$ARM64_SITE_STAGE/." "$PY_ARM64_DIR/lib/python3.13/site-packages/"
    rm -rf "$PY_ARM64_DIR/lib/python3.13/site-packages/__pycache__"
    # 去掉未使用的 Tk 交互脚本（tkinter 自身模块保留，避免误删依赖）
    rm -rf "$PY_ARM64_DIR/lib/python3.13/idlelib" "$PY_ARM64_DIR/lib/python3.13/turtledemo" "$PY_ARM64_DIR/lib/python3.13/turtle.py"
    rm -rf "$PY_ARM64_DIR/include" "$PY_ARM64_DIR/share/man" "$PY_ARM64_DIR/bin/pip"* "$PY_ARM64_DIR/bin/idle"* "$PY_ARM64_DIR/bin/pydoc"* "$PY_ARM64_DIR/bin/2to3"* "$PY_ARM64_DIR/bin/python3-config" "$PY_ARM64_DIR/bin/python3.13-config" 2>/dev/null || true
    find "$PY_ARM64_DIR" -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true
    # 校验：所有 Mach-O 都是 arm64；主干 python3.13 可执行
    PY_ARM64_BIN="$PY_ARM64_DIR/bin/python3.13"
    [ -x "$PY_ARM64_BIN" ] || { echo "arm64 Python 缺失: $PY_ARM64_BIN" >&2; exit 1; }
    while IFS= read -r -d '' f; do
        ARCHS_OUT="$(lipo -archs "$f" 2>/dev/null || true)"
        case "$ARCHS_OUT" in
            *arm64*) ;;
            *) echo "python-arm64 中出现非 arm64 Mach-O: $f ($ARCHS_OUT)" >&2; exit 1;;
        esac
    done < <(find "$PY_ARM64_DIR" -type f \( -name '*.so' -o -name '*.dylib' -o -name 'python3.13' \) -perm -111 -print0; find "$PY_ARM64_DIR" -type f -name '*.so' -print0; find "$PY_ARM64_DIR" -type f -name '*.dylib' -print0)
    echo "   arm64 Python 运行时已内置: $PY_ARM64_DIR ($(du -sh "$PY_ARM64_DIR" | awk '{print $1}'))"
else
    echo "==> 5/7 跳过 arm64 运行时打包（DE2A_BUILD_ARM64=0）"
fi

# 记录本机 uv .venv python 路径（x86_64 构建的默认解释器；arm64 运行时由 python-arm64/ 提供，不依赖它）
printf "%s\n" "$ROOT_DIR/.venv/bin/python" > "$RESOURCES_DIR/python_path.txt"

echo "==> 6/7 Ad-hoc 签名"
if [ "$BUILD_ARM64" = "1" ]; then
    # 先签进包内运行时（Mach-O + dylib），再整体签 app
    while IFS= read -r -d '' f; do
        codesign --force --sign - "$f" >/dev/null 2>&1 || true
    done < <(find "$PY_ARM64_DIR" -type f \( -name '*.so' -o -name '*.dylib' -o -name 'python3.13' \) -perm -111 -print0)
fi
codesign --force --deep --sign - "$APP_BUNDLE" >/dev/null

echo "==> 7/7 生成 DMG 安装镜像: $DMG_PATH"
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
echo "  Mach-O: $(lipo -archs "$MACOS_DIR/$APP_NAME")"
if [ "$BUILD_ARM64" = "1" ]; then
    echo "  arm64 Python 运行时: $PY_ARM64_DIR/bin/python3.13 ($(lipo -archs "$PY_ARM64_DIR/bin/python3.13"))"
fi
echo "  签名: $(codesign -dv "$APP_BUNDLE" 2>&1 | grep -E '^CodeDirectory|^Format' | head -2 | tr '\n' ' ')"
