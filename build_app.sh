#!/bin/bash
# Invoice Helper - macOS 打包脚本（支持 Apple Silicon arm64 与 Intel x86_64）

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

OUTPUT_DIR="${OUTPUT_DIR:-$(cd "$SCRIPT_DIR/.." && pwd)}"
mkdir -p "$OUTPUT_DIR"
APP_NAME="报销助手"
VERSION="$(tr -d '[:space:]' < VERSION.txt 2>/dev/null || echo "1.13.0")"
TARGET_ARCH="${TARGET_ARCH:-$(uname -m)}"
case "$TARGET_ARCH" in
    arm64|x86_64) ;;
    *) echo "不支持的打包架构：$TARGET_ARCH" >&2; exit 1 ;;
esac
MIN_MACOS="${MIN_MACOS:-12.0}"
PYTHON=(/usr/bin/arch "-$TARGET_ARCH" "${PYTHON_BIN:-$(command -v python3)}")
BUILD_DIR="build/$TARGET_ARCH"
DIST_DIR="dist/$TARGET_ARCH"
DMG_SUFFIX=""
if [ "$TARGET_ARCH" = x86_64 ]; then
    DMG_SUFFIX=" Intel"
fi
export PYINSTALLER_CONFIG_DIR="$PWD/.pyinstaller-cache"
mkdir -p "$PYINSTALLER_CONFIG_DIR"

echo "🚀 打包 Invoice Helper V$VERSION ($TARGET_ARCH)"
echo "================================"

# 1. 清理目标架构中间产物
rm -rf "$BUILD_DIR" "$DIST_DIR"
echo "🧹 清理完成"

# 2. 编译 macOS 原生 Vision OCR helper
mkdir -p "$BUILD_DIR/native" "$BUILD_DIR/spec"
mkdir -p "$PYINSTALLER_CONFIG_DIR/swift-module-cache"
/usr/bin/xcrun swiftc native/vision_ocr.swift \
    -target "${TARGET_ARCH}-apple-macos${MIN_MACOS}" \
    -O \
    -module-cache-path "$PYINSTALLER_CONFIG_DIR/swift-module-cache" \
    -framework Vision \
    -o "$BUILD_DIR/native/vision_ocr"
echo "✓ 原生 Vision OCR 就绪"

# 3. 检查 PyInstaller
if ! "${PYTHON[@]}" -c "import PyInstaller" 2>/dev/null; then
    echo "📦 安装 PyInstaller..."
    "${PYTHON[@]}" -m pip install -i https://mirrors.aliyun.com/pypi/simple/ pyinstaller
fi
echo "✓ PyInstaller 就绪"

# 4. 图标
ICON_OPT=()
if [ -f "assets/icon.icns" ]; then
    ICON_OPT=("--icon=$PWD/assets/icon.icns")
fi

# 5. PyInstaller 打包（排除未使用的 QtMultimedia/FFmpeg、QtPdf、WebEngine 等大体积模块）
echo "🔨 开始打包..."
"${PYTHON[@]}" -m PyInstaller \
    --name="$APP_NAME" \
    --target-arch="$TARGET_ARCH" \
    --workpath="$PWD/$BUILD_DIR/pyinstaller" \
    --distpath="$PWD/$DIST_DIR" \
    --specpath="$PWD/$BUILD_DIR/spec" \
    --windowed \
    --onedir \
    --clean \
    --noconfirm \
    "${ICON_OPT[@]}" \
    --add-data="$PWD/VERSION.txt:." \
    --add-data="$PWD/assets:assets" \
    --add-binary="$PWD/$BUILD_DIR/native/vision_ocr:assets" \
    --hidden-import=PyQt6.QtCore \
    --hidden-import=PyQt6.QtGui \
    --hidden-import=PyQt6.QtWidgets \
    --hidden-import=PyQt6.QtNetwork \
    --hidden-import=pypdfium2 \
    --collect-all=pypdfium2 \
    --exclude-module=PyQt6.QtMultimedia \
    --exclude-module=PyQt6.QtMultimediaWidgets \
    --exclude-module=PyQt6.QtPdf \
    --exclude-module=PyQt6.QtPdfWidgets \
    --exclude-module=PyQt6.QtWebEngine \
    --exclude-module=PyQt6.QtWebEngineCore \
    --exclude-module=PyQt6.QtWebEngineWidgets \
    --exclude-module=PyQt6.QtQml \
    --exclude-module=PyQt6.QtQuick \
    --exclude-module=PyQt6.QtQuickWidgets \
    --exclude-module=PyQt6.QtQuick3D \
    --exclude-module=PyQt6.QtSql \
    --exclude-module=PyQt6.QtSvg \
    --exclude-module=PyQt6.QtSvgWidgets \
    --exclude-module=PyQt6.QtBluetooth \
    --exclude-module=PyQt6.QtNfc \
    --exclude-module=PyQt6.QtPositioning \
    --exclude-module=PyQt6.QtSensors \
    --exclude-module=PyQt6.QtSerialPort \
    --exclude-module=PyQt6.QtTest \
    --exclude-module=cv2 \
    --exclude-module=onnxruntime \
    --exclude-module=rapidocr_onnxruntime \
    --exclude-module=pdfplumber \
    --exclude-module=pdfminer \
    --exclude-module=pdfminer.six \
    --exclude-module=fitz \
    --exclude-module=pymupdf \
    --exclude-module=paddleocr \
    --exclude-module=paddle \
    --exclude-module=matplotlib \
    --exclude-module=scipy \
    --exclude-module=pandas \
    --exclude-module=numpy \
    --exclude-module=tkinter \
    --osx-bundle-identifier="com.invoicehelper.app" \
    main.py

APP_PATH="$DIST_DIR/$APP_NAME.app"
if [ "$TARGET_ARCH" = arm64 ]; then
    echo "📦 复制到 $OUTPUT_DIR..."
    rm -rf "$OUTPUT_DIR/$APP_NAME.app"
    cp -R "$APP_PATH" "$OUTPUT_DIR/"
fi

# 6. 生成 DMG 安装包
echo ""
echo "💿 生成 DMG 安装包..."
DMG_NAME="$APP_NAME V$VERSION$DMG_SUFFIX.dmg"
DMG_PATH="$OUTPUT_DIR/$DMG_NAME"
rm -f "$DMG_PATH"

DMG_STAGING=$(mktemp -d "${TMPDIR:-/tmp}/invoice-helper.XXXXXX")
trap 'rm -rf "$DMG_STAGING"' EXIT
cp -R "$APP_PATH" "$DMG_STAGING/"
ln -s /Applications "$DMG_STAGING/Applications"

if hdiutil create -volname "$APP_NAME" -srcfolder "$DMG_STAGING" -fs HFS+ -ov -format UDZO "$DMG_PATH"; then
    echo "✅ DMG 生成: $DMG_PATH"
else
    echo "⚠️  DMG 生成失败，已保留 .app，可直接双击使用"
    rm -f "$DMG_PATH"
fi

# 7. 清理中间目录并输出摘要
echo ""
echo "================================"
SIZE=$(du -sh "$APP_PATH" | cut -f1)
echo "✅ 打包成功！"
rm -rf "$DIST_DIR/$APP_NAME"
if [ "$TARGET_ARCH" = arm64 ]; then
    rm -rf "$APP_PATH"
    echo "📍 App 位置: $OUTPUT_DIR/$APP_NAME.app ($SIZE)"
elif [ -f "$DMG_PATH" ]; then
    rm -rf "$APP_PATH"
else
    echo "📍 App 位置: $APP_PATH ($SIZE)"
    exit 1
fi
if [ -f "$DMG_PATH" ]; then
    DMG_SIZE=$(du -sh "$DMG_PATH" | cut -f1)
    echo "💿 DMG 安装包: $DMG_PATH ($DMG_SIZE)"
fi
echo ""
echo "💡 使用方式："
echo "   方式 1: 双击 .app 直接运行"
echo "   方式 2: 双击 .dmg → 拖拽到 Applications 文件夹安装"
echo "   安装包未经 Apple 公证，请在安装前核实来源"
