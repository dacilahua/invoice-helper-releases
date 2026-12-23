"""Photorealistic antique gold coin hero with 3-phase celebration motion."""
import logging
import math
import random
import sys
from pathlib import Path

from PyQt6.QtCore import (
    QElapsedTimer, QPointF, QRectF, Qt, QTimer, QVariantAnimation, pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush, QColor, QFont, QLinearGradient, QPainter, QPen, QPixmap, QRadialGradient,
)
from PyQt6.QtWidgets import QFrame, QLabel, QVBoxLayout, QWidget

logger = logging.getLogger(__name__)


def _asset_path(name: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    return base / "assets" / name


class MoneyHero(QWidget):
    """
    中心复古古金币与完成页三段式动效组件（奶油暖杏 + 复古古金色系）：
      - Idle：极简悬浮 1915 双头鹰古金币（无冗余提示字）
      - Loading：柔和暖金进度环 + 古金币 3D 翻转
      - Result：蓄力震动与残影 → 扇形井喷错峰小钞票/星尘 → 磨砂玻璃卡片弹性过冲定格
    """

    clicked = pyqtSignal()

    ANTICIPATION_MS = 420.0
    SETTLE_DURATION_MS = 950.0

    def __init__(self, idle_hint: str = "", parent=None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.setMinimumSize(460, 320)

        self._idle_hint = idle_hint
        self._mode = "idle"
        self._hovered = False
        self._active = True
        self._amount = 0.0
        self._folder_name = ""
        self._result_caption = "预计报销金额"
        self._pulse = 0.0

        # 三段式结果动效状态
        self._anim_elapsed_ms = 0.0
        self._last_tick_ms = 0
        self._clock = QElapsedTimer()
        self._emitted_waves = set()
        self._particles = []
        self._sparkles = []

        self._coin_sprite = self._load_pixmap("hero_coin.png") or self._build_fallback_coin(320)
        self._mini_coin_sprite = self._coin_sprite.scaled(
            84, 84, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        self._banknotes = [
            pix for name in ("banknote_red.png", "banknote_red.png", "banknote_green.png", "banknote_gold.png")
            if (pix := self._load_pixmap(name)) is not None
        ]

        self._pulse_anim = QVariantAnimation(self)
        self._pulse_anim.setStartValue(0.0)
        self._pulse_anim.setEndValue(1.0)
        self._pulse_anim.setDuration(6800)
        self._pulse_anim.setLoopCount(-1)
        self._pulse_anim.valueChanged.connect(self._set_pulse)

        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

        self._sync_animation_state()

    @staticmethod
    def _load_pixmap(name: str):
        path = _asset_path(name)
        if path.is_file():
            pix = QPixmap(str(path))
            if not pix.isNull():
                return pix
        return None

    def set_idle_hint(self, text: str):
        self._idle_hint = text
        self.update()

    def set_active(self, active: bool):
        self._active = bool(active)
        self._sync_animation_state()

    def _should_animate_pulse(self) -> bool:
        return self._active and self.isVisible() and self._mode in ("idle", "loading")

    def _has_active_result_motion(self) -> bool:
        if self._mode != "result":
            return False
        if self._anim_elapsed_ms < self.ANTICIPATION_MS + self.SETTLE_DURATION_MS:
            return True
        return bool(self._particles or self._sparkles or len(self._emitted_waves) < 3)

    def _sync_animation_state(self):
        if self._should_animate_pulse():
            if self._pulse_anim.state() != QVariantAnimation.State.Running:
                self._pulse_anim.start()
        else:
            if self._pulse_anim.state() == QVariantAnimation.State.Running:
                self._pulse_anim.pause()

        need_timer = self._active and self.isVisible() and self._has_active_result_motion()
        if need_timer:
            if not self._clock.isValid():
                self._clock.start()
                self._last_tick_ms = 0
            else:
                self._last_tick_ms = self._clock.elapsed()
            if not self._timer.isActive():
                self._timer.start()
        else:
            if self._timer.isActive():
                self._timer.stop()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_animation_state()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._sync_animation_state()

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def set_loading(self):
        self._mode = "loading"
        self.setMinimumSize(440, 260)
        self._particles.clear()
        self._sparkles.clear()
        self._emitted_waves.clear()
        self._sync_animation_state()
        self.update()

    def set_result(self, amount: float, folder_name: str, caption: str = "预计报销金额"):
        self._mode = "result"
        self.setMinimumSize(460, 240)
        self._amount = float(amount)
        self._folder_name = folder_name
        self._result_caption = caption
        self._anim_elapsed_ms = 0.0
        self._emitted_waves.clear()
        self._particles.clear()
        self._sparkles.clear()
        self._clock.start()
        self._last_tick_ms = 0
        self._sync_animation_state()
        self.update()

    def reset_idle(self):
        self._mode = "idle"
        self.setMinimumSize(460, 320)
        self._amount = 0.0
        self._folder_name = ""
        self._particles.clear()
        self._sparkles.clear()
        self._emitted_waves.clear()
        self._sync_animation_state()
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._mode != "loading":
            self.clicked.emit()
        super().mousePressEvent(event)

    def _set_pulse(self, value):
        self._pulse = float(value)
        self.update()

    def _emit_fountain_wave(self, wave_index: int):
        """扇形井喷发射（错峰 3 波：钞票 + 微缩古金币 + 暖金星尘光点）。"""
        w = max(self.width(), 620)
        h = max(self.height(), 260)
        center = QPointF(w / 2, h / 2 + 8)

        bill_counts = {0: 26, 1: 16, 2: 12}
        spark_counts = {0: 30, 1: 18, 2: 12}

        for _ in range(bill_counts.get(wave_index, 12)):
            kind = "bill" if (self._banknotes and random.random() < 0.78) else "coin"
            # 宽扇形井喷：既有向顶部喷涌，也有向左右宽幅舒展炸开，绕开中心卡片
            side = -1 if random.random() < 0.5 else 1
            spread_deg = random.uniform(28, 78)
            angle = math.radians(-90 + side * spread_deg)
            speed = random.uniform(7.5, 13.8) * (1.0 - wave_index * 0.08)
            origin = QPointF(
                center.x() + side * random.uniform(55, 118),
                center.y() + random.uniform(-22, 18),
            )
            ttl = random.uniform(90, 145)
            self._particles.append({
                "kind": kind,
                "pos": origin,
                "vel": QPointF(math.cos(angle) * speed, math.sin(angle) * speed),
                "life": ttl,
                "ttl": ttl,
                "scale": random.uniform(0.80, 1.15),
                "angle": random.uniform(-35, 35),
                "spin": random.uniform(-6.2, 6.2),
                "flip_x": random.uniform(0, math.tau),
                "flip_y": random.uniform(0, math.tau),
                "flip_vx": random.uniform(0.05, 0.14),
                "flip_vy": random.uniform(0.09, 0.21),
                "sway_phase": random.uniform(0, math.tau),
                "foreground": random.random() < 0.28,
                "sprite": random.choice(self._banknotes) if (kind == "bill" and self._banknotes) else self._mini_coin_sprite,
            })

        # 暖金光点粒子（Sparkle Particles）
        spark_colors = (
            QColor("#E3B857"),
            QColor("#F3D587"),
            QColor("#C69334"),
            QColor("#D9A84E"),
        )
        for _ in range(spark_counts.get(wave_index, 12)):
            angle = random.uniform(-math.pi * 0.96, -math.pi * 0.04)
            speed = random.uniform(6.5, 14.5)
            ttl = random.uniform(44, 86)
            self._sparkles.append({
                "pos": QPointF(center.x() + random.uniform(-42, 42), center.y() + random.uniform(-24, 16)),
                "prev": QPointF(center.x(), center.y()),
                "vel": QPointF(math.cos(angle) * speed, math.sin(angle) * speed),
                "life": ttl,
                "ttl": ttl,
                "radius": random.uniform(1.8, 3.8),
                "color": random.choice(spark_colors),
                "twinkle": random.uniform(0, math.tau),
                "foreground": random.random() < 0.35,
            })

    def advance_motion(self, dt_ms: float):
        """推进一帧三段式动效（也供离屏测试/关键帧渲染确定性步进）。"""
        if self._mode != "result":
            return
        self._anim_elapsed_ms += dt_ms
        step = dt_ms / 16.0

        burst_t = self._anim_elapsed_ms - self.ANTICIPATION_MS
        for wave_idx, delay_ms in ((0, 0.0), (1, 95.0), (2, 200.0)):
            if burst_t >= delay_ms and wave_idx not in self._emitted_waves:
                self._emitted_waves.add(wave_idx)
                self._emit_fountain_wave(wave_idx)

        if self._particles:
            alive = []
            for p in self._particles:
                p["life"] -= step
                if p["kind"] == "bill":
                    # 井喷减速 → 空气阻力缓降 + 纸片左右摇曳
                    drag = 0.955 ** step
                    p["vel"].setX(p["vel"].x() * drag + math.sin(p["sway_phase"]) * 0.095 * step)
                    p["vel"].setY(min(p["vel"].y() * (0.975 ** step) + 0.145 * step, 2.6))
                    p["sway_phase"] += 0.12 * step
                else:
                    p["vel"].setX(p["vel"].x() * (0.97 ** step))
                    p["vel"].setY(p["vel"].y() + 0.18 * step)
                p["pos"] += p["vel"] * step
                p["angle"] += p["spin"] * step
                p["flip_x"] += p["flip_vx"] * step
                p["flip_y"] += p["flip_vy"] * step
                if p["life"] > 0:
                    alive.append(p)
            self._particles = alive

        if self._sparkles:
            alive_s = []
            for s in self._sparkles:
                s["prev"] = QPointF(s["pos"])
                s["life"] -= step
                s["vel"].setX(s["vel"].x() * (0.95 ** step))
                s["vel"].setY(s["vel"].y() * (0.95 ** step) + 0.06 * step)
                s["pos"] += s["vel"] * step
                s["twinkle"] += 0.25 * step
                if s["life"] > 0:
                    alive_s.append(s)
            self._sparkles = alive_s

        self.update()
        if not self._has_active_result_motion():
            self._timer.stop()

    def _tick(self):
        now = self._clock.elapsed()
        dt = max(4.0, min(40.0, float(now - self._last_tick_ms)))
        self._last_tick_ms = now
        self.advance_motion(dt)

    @staticmethod
    def _spring_overshoot(u: float) -> float:
        """真实欠阻尼弹簧过冲弹出（0 -> 1.11 -> 0.98 -> 1.0）。"""
        if u <= 0.0:
            return 0.0
        if u >= 1.0:
            return 1.0
        return 1.0 - math.exp(-5.8 * u) * math.cos(10.8 * u)

    @staticmethod
    def _build_fallback_coin(size: int) -> QPixmap:
        pix = QPixmap(size, size)
        pix.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pix)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            cx = cy = size / 2
            r = size * 0.42
            grad = QRadialGradient(QPointF(cx - r * 0.25, cy - r * 0.25), r * 1.3)
            grad.setColorAt(0.0, QColor("#EED9A5"))
            grad.setColorAt(0.6, QColor("#C6A052"))
            grad.setColorAt(1.0, QColor("#8D6C2C"))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(grad))
            painter.drawEllipse(QPointF(cx, cy), r, r)
        finally:
            painter.end()
        return pix

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            rect = self.rect().adjusted(8, 8, -8, -8)

            # 柔和暖杏环境光晕（与待机页完全拉齐）
            glow_radius = min(rect.width(), rect.height()) * 0.56
            glow = QRadialGradient(QPointF(rect.center()), glow_radius)
            glow.setColorAt(0.0, QColor(242, 226, 192, 118))
            glow.setColorAt(0.58, QColor(238, 228, 210, 52))
            glow.setColorAt(1.0, QColor(255, 253, 249, 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(glow))
            painter.drawEllipse(QPointF(rect.center()), glow_radius * 1.18, glow_radius * 0.86)

            if self._mode == "idle":
                self._draw_idle(painter, rect)
            elif self._mode == "loading":
                self._draw_loading(painter, rect)
            else:
                self._draw_result_sequence(painter, rect)
        except Exception as e:
            logger.exception("MoneyHero paint failed: %s", e)
        finally:
            painter.end()

    def _draw_idle(self, painter: QPainter, rect: QRectF):
        theta = self._pulse * math.tau
        cx = rect.center().x()
        cy = rect.center().y() - 4
        bob = math.sin(theta * 2.0) * 5.0
        hover_scale = 1.045 if self._hovered else 1.0
        coin_side = min(248.0, rect.width() * 0.50, rect.height() * 0.78)
        # 透明边距在 512 画布中占 ~11%，计算实际金属外圆半径
        coin_radius = coin_side * 0.434
        thickness = coin_side * 0.084

        cos_t = math.cos(theta)
        sin_t = math.sin(theta)
        abs_cos = abs(cos_t)
        # 侧边暴露偏移（从正面 0 到侧面 ±thickness）
        depth_x = -sin_t * thickness

        # 底部悬浮椭圆投影：随金币转向侧面自然变窄，增强真实 3D 空间感
        shadow_factor = 1.0 - (bob / 70.0)
        shadow_w = coin_radius * (0.42 + 0.50 * abs_cos) * shadow_factor
        shadow_h = coin_radius * 0.145 * shadow_factor
        shadow_y = cy + coin_radius + 20.0
        shadow_grad = QRadialGradient(QPointF(cx, shadow_y), max(10.0, shadow_w))
        shadow_grad.setColorAt(0.0, QColor(92, 66, 22, int(68 * shadow_factor)))
        shadow_grad.setColorAt(0.62, QColor(92, 66, 22, int(22 * shadow_factor)))
        shadow_grad.setColorAt(1.0, QColor(92, 66, 22, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(shadow_grad))
        painter.drawEllipse(QPointF(cx, shadow_y), shadow_w, shadow_h)

        # 绘制 3D 立体横向自转双头鹰古金币
        painter.save()
        painter.translate(cx, cy + bob)
        painter.scale(hover_scale, hover_scale)

        rx = max(2.2, coin_radius * abs_cos)
        ry = coin_radius

        # 1) 真实金属厚度侧边（当硬币转出一定角度时绘制立体圆柱金属边 + 纵向上下光影渐变）
        if abs(depth_x) > 0.6:
            edge_grad = QLinearGradient(0, -ry, 0, ry)
            edge_grad.setColorAt(0.00, QColor("#8F6D2E"))
            edge_grad.setColorAt(0.18, QColor("#DFC076"))
            edge_grad.setColorAt(0.36, QColor("#F5E2AE"))
            edge_grad.setColorAt(0.55, QColor("#B99244"))
            edge_grad.setColorAt(0.82, QColor("#7E5D23"))
            edge_grad.setColorAt(1.00, QColor("#A9833A"))

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(edge_grad))
            # 背面半圆轮廓 + 中间连接矩形，形成严丝合缝的 3D 圆柱侧面
            x_back = depth_x * 0.5
            x_front = -depth_x * 0.5
            painter.drawEllipse(QPointF(x_back, 0), rx, ry)
            x_left = min(x_back, x_front)
            painter.drawRect(QRectF(x_left, -ry, abs(depth_x), ry * 2.0))

            # 细腻的侧边金属齿纹高光线
            if abs(depth_x) > 4.0:
                painter.setPen(QPen(QColor(255, 244, 206, 85), 1.0))
                for k in range(-6, 7):
                    gy = (k / 7.2) * ry * 0.92
                    painter.drawLine(QPointF(x_left + 1.0, gy), QPointF(x_left + abs(depth_x) - 1.0, gy))

            # 侧边与背面接缝微暗边，增强立体感
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(92, 66, 22, 95), 1.2))
            painter.drawEllipse(QPointF(x_back, 0), rx, ry)

        # 2) 前景高清古金币面（沿 X 轴做真实余弦透视缩放，正反切换保持清晰正立双头鹰）
        if abs_cos > 0.025:
            x_front = -depth_x * 0.5
            painter.save()
            painter.translate(x_front, 0)
            painter.scale(abs_cos, 1.0)
            half = coin_side / 2
            painter.drawPixmap(
                QRectF(-half, -half, coin_side, coin_side),
                self._coin_sprite,
                QRectF(self._coin_sprite.rect()),
            )

            # 随角度流动的自然金属明暗与镜面扫光
            # 转到斜角时轻微压暗增强立体转面感
            shade_alpha = int(52 * (1.0 - abs_cos) ** 1.3)
            if shade_alpha > 2:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(64, 46, 16, shade_alpha))
                painter.drawEllipse(QPointF(0, 0), coin_radius, coin_radius)

            # 掠过金属表面的柔和香槟金反光带
            glint_x = sin_t * coin_radius * 1.15
            glint_grad = QLinearGradient(glint_x - 56, -coin_radius, glint_x + 56, coin_radius)
            glint_grad.setColorAt(0.0, QColor(255, 250, 232, 0))
            glint_grad.setColorAt(0.5, QColor(255, 250, 232, int(72 * abs_cos)))
            glint_grad.setColorAt(1.0, QColor(255, 250, 232, 0))
            painter.setBrush(QBrush(glint_grad))
            painter.drawEllipse(QPointF(0, 0), coin_radius, coin_radius)
            painter.restore()

        painter.restore()

    def _draw_loading(self, painter: QPainter, rect: QRectF):
        cx = rect.center().x()
        cy = rect.center().y() - 8
        angle = self._pulse * math.tau * 2

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 253, 249, 235))
        painter.drawEllipse(QPointF(cx, cy), 68, 68)

        arc_pen = QPen(QColor("#8A6A32"), 5.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        painter.setPen(arc_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawArc(int(cx - 54), int(cy - 54), 108, 108, int(-angle * 16 * 180 / math.pi), 112 * 16)

        flip_x = max(0.14, abs(math.cos(angle * 0.85)))
        painter.save()
        painter.translate(cx, cy)
        painter.scale(flip_x, 1.0)
        painter.drawPixmap(
            QRectF(-34, -34, 68, 68),
            self._mini_coin_sprite,
            QRectF(self._mini_coin_sprite.rect()),
        )
        painter.restore()

        painter.setPen(QColor("#6B5F4C"))
        painter.setFont(QFont(".AppleSystemUIFont", 13, QFont.Weight.Medium))
        painter.drawText(
            QRectF(rect.left(), cy + 84, rect.width(), 24),
            Qt.AlignmentFlag.AlignCenter,
            "正在整理票据…",
        )

    def _draw_result_sequence(self, painter: QPainter, rect: QRectF):
        cx = rect.center().x()
        cy = rect.center().y()
        t_ms = self._anim_elapsed_ms

        # ===== 阶段 1：蓄力（高频震动 + 动态残影 + 暖金光晕膨胀）=====
        if t_ms < self.ANTICIPATION_MS:
            p = t_ms / self.ANTICIPATION_MS
            eased = p * p
            coin_side = min(210.0, rect.height() * 0.78)

            # 膨胀充能暖金环境光晕（Glow Pulse）
            pulse_r = coin_side * (0.62 + 0.55 * eased)
            pulse_glow = QRadialGradient(QPointF(cx, cy), pulse_r)
            pulse_glow.setColorAt(0.0, QColor(235, 198, 108, int(155 * (0.4 + 0.6 * eased))))
            pulse_glow.setColorAt(0.55, QColor(214, 170, 82, int(85 * eased)))
            pulse_glow.setColorAt(1.0, QColor(246, 241, 231, 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(pulse_glow))
            painter.drawEllipse(QPointF(cx, cy), pulse_r, pulse_r)

            # 蓄力收缩光环（Rim Light Ring）
            ring_r = coin_side * (0.68 - 0.14 * eased)
            painter.setPen(QPen(QColor(214, 170, 82, int(170 * eased)), 2.2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(cx, cy), ring_r, ring_r)

            # 高频抖动 + 蓄力压缩（Shake / Vibrate Anticipation）
            amp = 1.5 + 7.5 * eased
            freq = 44.0 + 30.0 * eased
            dx = math.sin(p * freq) * amp
            dy = math.cos(p * freq * 1.37) * amp * 0.65
            rot = math.sin(p * freq * 0.9) * (3.5 + 5.5 * eased)
            squash = 1.0 - 0.11 * math.sin(p * math.pi * 0.85) + 0.08 * (eased ** 2)

            half = coin_side / 2
            # 动态残影（Motion Blur Echoes）
            for lag, alpha in ((0.06, 0.18), (0.03, 0.30)):
                lp = max(0.0, p - lag)
                ldx = math.sin(lp * freq) * amp * 1.15
                ldy = math.cos(lp * freq * 1.37) * amp * 0.7
                lrot = math.sin(lp * freq * 0.9) * (3.5 + 5.5 * eased)
                painter.save()
                painter.setOpacity(alpha)
                painter.translate(cx + ldx, cy + ldy)
                painter.rotate(lrot)
                painter.scale(squash, squash)
                painter.drawPixmap(
                    QRectF(-half, -half, coin_side, coin_side),
                    self._coin_sprite,
                    QRectF(self._coin_sprite.rect()),
                )
                painter.restore()

            # 主震动古金币
            painter.save()
            painter.translate(cx + dx, cy + dy)
            painter.rotate(rot)
            painter.scale(squash, squash)
            painter.drawPixmap(
                QRectF(-half, -half, coin_side, coin_side),
                self._coin_sprite,
                QRectF(self._coin_sprite.rect()),
            )
            painter.restore()
            return

        # ===== 阶段 2 & 3：爆发冲击波 + 扇形井喷粒子 + 磨砂玻璃卡片弹性过冲定格 =====
        burst_ms = t_ms - self.ANTICIPATION_MS
        u = min(1.0, burst_ms / self.SETTLE_DURATION_MS)

        # 1) 爆发瞬间暖金冲击波光环（Shockwave Rim Light）
        if burst_ms < 520.0:
            sw = burst_ms / 520.0
            sw_ease = 1.0 - (1.0 - sw) ** 3
            sw_r = 60.0 + 230.0 * sw_ease
            sw_alpha = int(175 * (1.0 - sw) ** 1.6)
            painter.setPen(QPen(QColor(214, 170, 82, sw_alpha), max(1.0, 4.5 * (1.0 - sw))))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(cx, cy), sw_r, sw_r * 0.78)

            # 瞬间柔和温暖高光闪耀
            flash_r = 160.0 + 100.0 * sw_ease
            flash = QRadialGradient(QPointF(cx, cy), flash_r)
            flash.setColorAt(0.0, QColor(255, 245, 214, int(160 * (1.0 - sw))))
            flash.setColorAt(1.0, QColor(255, 245, 214, 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(flash))
            painter.drawEllipse(QPointF(cx, cy), flash_r, flash_r * 0.8)

        # 2) 景深聚焦切换：背景双头鹰古金币放大虚化淡退成浅金压纹
        bg_scale = 0.88 + 0.24 * min(1.0, burst_ms / 480.0)
        bg_alpha = max(0.11, 0.42 * (1.0 - min(1.0, burst_ms / 420.0)) + 0.11)
        painter.save()
        painter.setOpacity(bg_alpha)
        painter.translate(cx, cy)
        painter.scale(bg_scale, bg_scale)
        painter.drawPixmap(QRectF(-102, -102, 204, 204), self._coin_sprite, QRectF(self._coin_sprite.rect()))
        painter.restore()

        # 3) 后景爆发层粒子（钞票 + 古金币 + 暖金星尘）
        self._draw_sparkles(painter, foreground=False)
        self._draw_particles(painter, foreground=False)

        # 4) 前景微立体磨砂玻璃金额卡（爆发后错峰 120ms 弹簧过冲弹出，先让扇形井喷炸满画面）
        card_ms = max(0.0, burst_ms - 120.0)
        if card_ms > 0.0:
            spring = self._spring_overshoot(min(1.0, card_ms / 620.0))
            card_scale = 0.52 + 0.48 * spring
            card_opacity = min(1.0, card_ms / 150.0)

            painter.save()
            painter.setOpacity(card_opacity)
            painter.translate(cx, cy - 2)
            painter.scale(card_scale, card_scale)

            card_w, card_h = 336.0, 128.0
            card_rect = QRectF(-card_w / 2, -card_h / 2, card_w, card_h)

            # 卡片柔和悬浮投影（微立体 3D 卡片感）
            painter.setPen(Qt.PenStyle.NoPen)
            for dy, spread, alpha in ((14, 8, 14), (7, 4, 20), (3, 1, 16)):
                painter.setBrush(QColor(92, 72, 36, alpha))
                painter.drawRoundedRect(
                    card_rect.adjusted(-spread, dy - spread * 0.4, spread, dy + spread * 0.4),
                    22.0, 22.0,
                )

            # 更通透的半透明磨砂玻璃面板底色（Frosted Bevel）
            glass_grad = QLinearGradient(0, -card_h / 2, 0, card_h / 2)
            glass_grad.setColorAt(0.0, QColor(255, 254, 250, 212))
            glass_grad.setColorAt(0.55, QColor(252, 248, 240, 196))
            glass_grad.setColorAt(1.0, QColor(246, 239, 226, 206))
            painter.setBrush(QBrush(glass_grad))

            # 边缘流光高光边框（Rim Light）
            rim_grad = QLinearGradient(-card_w / 2, -card_h / 2, card_w / 2, card_h / 2)
            rim_grad.setColorAt(0.0, QColor(255, 255, 255, 248))
            rim_grad.setColorAt(0.42, QColor(225, 194, 130, 205))
            rim_grad.setColorAt(1.0, QColor(186, 152, 92, 145))
            painter.setPen(QPen(QBrush(rim_grad), 1.6))
            painter.drawRoundedRect(card_rect, 22.0, 22.0)

            # 顶部细腻玻璃倒角高光线
            painter.setPen(QPen(QColor(255, 255, 255, 225), 1.2))
            painter.drawLine(
                QPointF(-card_w / 2 + 24, -card_h / 2 + 1.5),
                QPointF(card_w / 2 - 24, -card_h / 2 + 1.5),
            )

            # 顶部项目标题
            caption = self._result_caption
            if self._folder_name:
                short_name = self._folder_name if len(self._folder_name) <= 20 else self._folder_name[:19] + "…"
                caption = f"{short_name} · {caption}"
            painter.setPen(QColor("#7A6B55"))
            painter.setFont(QFont(".AppleSystemUIFont", 12, QFont.Weight.Medium))
            painter.drawText(QRectF(-156, -48, 312, 22), Qt.AlignmentFlag.AlignCenter, caption)

            # 大金额 + 暖金流光重影（Chromatic / Echo Glow Text）
            amount_text = f"¥{self._amount:,.2f}"
            amount_font = QFont(".AppleSystemUIFont", 40, QFont.Weight.Black)
            painter.setFont(amount_font)
            amount_rect = QRectF(-160, -24, 320, 62)

            echo_decay = max(0.0, 1.0 - card_ms / 560.0)
            if echo_decay > 0.01:
                shift = 3.8 * echo_decay
                painter.setPen(QColor(218, 168, 72, int(140 * echo_decay)))
                painter.drawText(amount_rect.translated(-shift, -shift * 0.35), Qt.AlignmentFlag.AlignCenter, amount_text)
                painter.setPen(QColor(188, 122, 64, int(115 * echo_decay)))
                painter.drawText(amount_rect.translated(shift, shift * 0.35), Qt.AlignmentFlag.AlignCenter, amount_text)

            painter.setPen(QColor(210, 170, 92, 72))
            painter.drawText(amount_rect.translated(0, 1.5), Qt.AlignmentFlag.AlignCenter, amount_text)
            painter.setPen(QColor("#231F18"))
            painter.drawText(amount_rect, Qt.AlignmentFlag.AlignCenter, amount_text)

            painter.setPen(QColor("#968872"))
            painter.setFont(QFont(".AppleSystemUIFont", 11))
            painter.drawText(QRectF(-150, 36, 300, 20), Qt.AlignmentFlag.AlignCenter, "点击卡片或拖入新文件夹可切换")
            painter.restore()

        # 5) 少量前景外缘景深粒子（营造穿插 3D 景深层次）
        self._draw_sparkles(painter, foreground=True)
        self._draw_particles(painter, foreground=True)

    def _draw_sparkles(self, painter: QPainter, foreground: bool = False):
        if not self._sparkles:
            return
        painter.save()
        for s in self._sparkles:
            if bool(s.get("foreground")) != foreground:
                continue
            ratio = s["life"] / s["ttl"]
            twinkle = 0.55 + 0.45 * math.sin(s["twinkle"])
            alpha = max(0, min(255, int(235 * min(1.0, ratio * 2.0) * twinkle)))
            c = QColor(s["color"])
            c.setAlpha(alpha)
            trail_c = QColor(s["color"])
            trail_c.setAlpha(int(alpha * 0.48))
            painter.setPen(QPen(trail_c, max(1.0, s["radius"] * 0.72), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(s["prev"], s["pos"])
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(c)
            painter.drawEllipse(s["pos"], s["radius"], s["radius"])
        painter.restore()

    def _draw_particles(self, painter: QPainter, foreground: bool = False):
        if not self._particles:
            return
        painter.save()
        for p in self._particles:
            if bool(p.get("foreground")) != foreground:
                continue
            ratio = p["life"] / p["ttl"]
            alpha = max(0.0, min(1.0, ratio * 2.2))
            sprite = p["sprite"]
            if p["kind"] == "bill":
                w = 32.0 * p["scale"]
                h = w * (sprite.height() / max(sprite.width(), 1))
                sx = 0.35 + 0.65 * abs(math.cos(p["flip_x"]))
                sy = 0.28 + 0.72 * abs(math.cos(p["flip_y"]))
                painter.save()
                painter.setOpacity(alpha)
                painter.translate(p["pos"])
                painter.rotate(p["angle"])
                painter.scale(sx, sy)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(68, 52, 28, int(32 * alpha)))
                painter.drawRoundedRect(QRectF(-w / 2 + 1.0, -h / 2 + 1.6, w, h), 1.0, 1.0)
                painter.drawPixmap(QRectF(-w / 2, -h / 2, w, h), sprite, QRectF(sprite.rect()))
                painter.restore()
            else:
                sz = 15.0 * p["scale"]
                painter.save()
                painter.setOpacity(alpha)
                painter.translate(p["pos"])
                painter.rotate(p["angle"])
                painter.scale(0.32 + 0.68 * abs(math.cos(p["flip_y"])), 1.0)
                painter.drawPixmap(QRectF(-sz / 2, -sz / 2, sz, sz), sprite, QRectF(sprite.rect()))
                painter.restore()
        painter.restore()


GlassHero = MoneyHero


class FeeChip(QFrame):
    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setObjectName("FeeChip")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 11, 16, 11)
        layout.setSpacing(3)
        self.title = QLabel(title)
        self.title.setObjectName("FeeChipTitle")
        self.value = QLabel("0 张 · ¥0.00")
        self.value.setObjectName("FeeChipValue")
        layout.addWidget(self.title)
        layout.addWidget(self.value)

    def set_summary(self, count: int, amount: float, unit: str = "张"):
        self.value.setText(f"{count} {unit} · ¥{amount:,.2f}")
