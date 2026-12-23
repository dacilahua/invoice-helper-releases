# Invoice Helper V1.5.1 - OCR Engine
# Changelog V1.5.1:
#   - 精简: 移除调试代码 (/tmp/invoice_helper_dbg.txt)
#   - 优化: RapidOCR 改为可选（仅 macOS Vision 不可用时才加载）
#   - 优化: Vision 引擎懒加载，启动更快
# Changelog V1.4:
#   - 重构: 引擎分离 (Vision + RapidOCR 双引擎)
#   - 优化: 去除 PaddlePaddle 依赖 (从 800MB 降至 < 50MB)

import os
import platform
import logging
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)

def _macos_version_at_least(major: int, minor: int = 0) -> bool:
    if platform.system() != "Darwin":
        return False
    raw = platform.mac_ver()[0] or ""
    parts = []
    for token in raw.split("."):
        if token.isdigit():
            parts.append(int(token))
        else:
            break
    if not parts:
        return False
    while len(parts) < 2:
        parts.append(0)
    return (parts[0], parts[1]) >= (major, minor)


VISION_AVAILABLE = _macos_version_at_least(10, 15)


def _native_vision_helper() -> Optional[Path]:
    """Locate the compiled Vision helper in source and packaged builds."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    candidates = [
        base / "assets" / "vision_ocr",
        base / "build" / platform.machine() / "native" / "vision_ocr",
        base / "build" / "native" / "vision_ocr",
    ]
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


class NativeVisionEngine:
    """macOS Vision OCR through a bundled native helper binary."""

    def __init__(self):
        self._helper = _native_vision_helper() if VISION_AVAILABLE else None

    def is_available(self) -> bool:
        return self._helper is not None

    def recognize(self, image_path: str) -> List[Tuple[str, float]]:
        if not self._helper:
            return []
        try:
            result = subprocess.run(
                [str(self._helper), image_path],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if result.returncode != 0:
                logger.error("Native Vision OCR failed: %s", result.stderr.strip())
                return []
            return [(line.strip(), 1.0) for line in result.stdout.splitlines() if line.strip()]
        except Exception as e:
            logger.error(f"Native Vision OCR error: {e}")
            return []


class VisionEngine:
    """macOS 原生 Vision framework 引擎（V1.4 新增）"""

    def __init__(self):
        self._initialized = False
        self._check_available()

    def _check_available(self):
        """检查 macOS Vision 是否可用（不在 import 阶段调用）"""
        if not VISION_AVAILABLE:
            self._initialized = False
            return
        try:
            from Vision import VNRecognizeTextRequest  # noqa: F401
            from Quartz import VNImageRequestHandler      # noqa: F401
            self._initialized = True
            logger.info("macOS Vision engine available")
        except ImportError as e:
            logger.info(f"macOS Vision not available (pyobjc not installed): {e}")
            self._initialized = False
        except Exception as e:
            logger.warning(f"macOS Vision check failed: {e}")
            self._initialized = False

    def is_available(self) -> bool:
        return self._initialized

    def recognize(self, image_path: str, languages: List[str] = None) -> List[Tuple[str, float]]:
        """识别图片中的文字"""
        if not self.is_available():
            return []

        if languages is None:
            languages = ['zh-Hans', 'en-US']

        try:
            from Vision import VNRecognizeTextRequest
            from Quartz import (VNImageRequestHandler, CGImageSourceCreateWithURL)
            from CoreFoundation import (
                CFURLCreateWithFileSystemPath,
                kCFAllocatorDefault,
                kCFURLPOSIXPathStyle
            )
            import Vision

            # 加载图片
            url = CFURLCreateWithFileSystemPath(
                kCFAllocatorDefault,
                image_path,
                kCFURLPOSIXPathStyle,
                False
            )
            handler = VNImageRequestHandler.withURL_options_(url, None)

            # 创建识别请求
            request = VNRecognizeTextRequest.alloc().init()
            request.setRecognitionLanguages_(languages)
            request.setUsesLanguageCorrection_(True)
            request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)

            # 执行识别
            success, error = handler.performRequests_error_([request], None)
            if not success:
                logger.error(f"Vision recognition failed: {error}")
                return []

            # 提取结果
            results = []
            for observation in request.results():
                candidates = observation.topCandidates_(1)
                if candidates:
                    text = candidates[0].string()
                    confidence = candidates[0].confidence()
                    results.append((text, float(confidence)))

            return results

        except Exception as e:
            logger.error(f"Vision engine error: {e}")
            return []


class RapidOCREngine:
    """RapidOCR (ONNX Runtime) 引擎 - 可选兜底方案（V1.5.1: 默认不加载）"""

    def __init__(self):
        self._engine = None

    def _initialize(self):
        if self._engine is not None:
            return
        try:
            from rapidocr_onnxruntime import RapidOCR
            import sys, os
            # V1.4.7: PyInstaller 打包后模型路径错，显式指定
            if getattr(sys, 'frozen', False):
                base = sys._MEIPASS
                model_dir = os.path.join(base, 'rapidocr_onnxruntime', 'models')
            else:
                import rapidocr_onnxruntime
                model_dir = os.path.join(os.path.dirname(rapidocr_onnxruntime.__file__), 'models')

            self._engine = RapidOCR(
                det_model_path=os.path.join(model_dir, 'ch_PP-OCRv4_det_infer.onnx'),
                rec_model_path=os.path.join(model_dir, 'ch_PP-OCRv4_rec_infer.onnx'),
                cls_model_path=os.path.join(model_dir, 'ch_ppocr_mobile_v2.0_cls_infer.onnx'),
            )
            logger.info("RapidOCR engine initialized")
        except ImportError:
            logger.info("RapidOCR not installed (optional, skipped)")
        except Exception as e:
            logger.warning(f"RapidOCR init failed: {e}")
            self._engine = None

    def is_available(self) -> bool:
        if self._engine is None:
            self._initialize()
        return self._engine is not None

    def recognize(self, image_path: str) -> List[Tuple[str, float]]:
        """识别图片中的文字"""
        if not self.is_available():
            return []

        try:
            result, elapse = self._engine(image_path)
            if not result:
                return []

            # RapidOCR 返回: [bbox, text, confidence]
            return [(line[1], float(line[2])) for line in result]
        except Exception as e:
            logger.error(f"RapidOCR engine error: {e}")
            return []


class OCREngineManager:
    """
    OCR 引擎管理器

    V1.5.1 策略:
      1. macOS 上优先 Vision（原生，零体积，中文强）
      2. Vision 不可用时才尝试 RapidOCR（需额外安装）
      3. 两者都失败时返回空
    """

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._engines = []
            cls._instance._initialized = False
        return cls._instance

    def initialize(self):
        """初始化所有可用引擎（仅一次）"""
        if self._initialized:
            return

        # 优先随 App 打包的原生 Vision helper，不依赖 Python bridge。
        try:
            native_vision = NativeVisionEngine()
            if native_vision.is_available():
                self._engines.append(('native-vision', native_vision))
                logger.info("✓ Native Vision engine enabled")
        except Exception as e:
            logger.warning(f"Native Vision init exception: {e}")

        # 开发环境安装了 PyObjC 时继续支持原有 Vision bridge。
        if not self._engines:
            try:
                vision = VisionEngine()
                if vision.is_available():
                    self._engines.append(('vision', vision))
                    logger.info("✓ Vision engine enabled")
                else:
                    logger.info("✗ Vision engine not available")
            except Exception as e:
                logger.warning(f"Vision init exception: {e}")

        # V1.5.1: 仅当 Vision 不可用时才尝试 RapidOCR
        if not self._engines:
            try:
                rapid = RapidOCREngine()
                if rapid.is_available():
                    self._engines.append(('rapid', rapid))
                    logger.info("✓ RapidOCR engine enabled (fallback)")
                else:
                    logger.warning("✗ RapidOCR engine not available")
            except Exception as e:
                logger.warning(f"RapidOCR init exception: {e}")

        if not self._engines:
            logger.warning("⚠️ No OCR engine available!")

        self._initialized = True

    def recognize(self, image_path: str, min_confidence: float = 0.3) -> str:
        if not self._initialized:
            self.initialize()
        for engine_name, engine in self._engines:
            try:
                results = engine.recognize(image_path)
                if not results:
                    continue
                valid = [(t, c) for t, c in results if c >= min_confidence]
                if not valid:
                    continue
                text = '\n'.join(t for t, _ in valid)
                return text
            except Exception as e:
                logger.error(f"Engine {engine_name} failed: {e}")
                continue
        return ""

    def get_status(self) -> str:
        """获取当前引擎状态（用于 UI 显示）"""
        if not self._initialized:
            return "未初始化"
        if not self._engines:
            return "⚠️ 无可用引擎"
        return " + ".join(name for name, _ in self._engines)


# 全局单例
_manager = OCREngineManager()


def get_ocr_manager() -> OCREngineManager:
    """获取 OCR 管理器单例"""
    if not _manager._initialized:
        _manager.initialize()
    return _manager


def recognize_image(image_path: str) -> str:
    """便捷函数：识别单张图片"""
    return get_ocr_manager().recognize(image_path)
