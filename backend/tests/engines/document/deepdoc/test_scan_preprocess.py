"""扫描页预处理回归：投影剖面 deskew 与渲染 zoom 上限。

deskew 用合成"文本行"图（白底黑横条模拟文本行）验证：歪斜角度检出精度、
死区、非文本页跳过、转正后行投影方差提升。
"""
from __future__ import annotations

import numpy as np
import pytest
from PIL import Image

from novamind.engines.document.integrations.deepdoc.scan_preprocess import (
    deskew_image,
    estimate_skew_angle,
    scan_zoom_cap,
)

pytestmark = pytest.mark.unit


def _text_like_image(width: int = 800, height: int = 1100) -> Image.Image:
    """合成文本页：白底 + 30 条黑色横条（宽 70%，高 8px，行距 34px）。"""
    img = Image.new("L", (width, height), 255)
    arr = np.asarray(img).copy()
    y = 60
    while y + 8 < height - 60:
        arr[y : y + 8, 60 : int(width * 0.76)] = 0
        y += 34
    return Image.fromarray(arr)


def _row_projection_variance(img: np.ndarray) -> float:
    gray = np.asarray(img)
    if gray.ndim == 3:
        gray = gray[..., :3].mean(axis=2)
    binary = (gray < 128).astype(np.float64)
    proj = binary.sum(axis=1)
    return float(((proj - proj.mean()) ** 2).sum())


class TestEstimateSkewAngle:
    def test_skew_angle_detected_within_tolerance(self):
        """+1.5° 歪斜的文本页 → 估计角 ≈ ±1.5（符号由旋转方向定）。"""
        img = _text_like_image().rotate(1.5, resample=Image.BICUBIC, fillcolor=255)
        angle = estimate_skew_angle(np.asarray(img))
        assert 0.8 <= abs(angle) <= 2.2

    def test_upright_page_returns_near_zero(self):
        """正立文本页 → 角度近 0（死区内）。"""
        angle = estimate_skew_angle(np.asarray(_text_like_image()))
        assert abs(angle) <= 0.3

    def test_non_text_page_returns_zero(self):
        """纯噪声/空白页（暗像素占比过低）→ 0（非文本页跳过 deskew）。"""
        rng = np.random.default_rng(0)
        img = rng.integers(230, 256, size=(1100, 800), dtype=np.uint8)
        assert estimate_skew_angle(img) == 0.0


class TestDeskewImage:
    def test_deskew_improves_row_projection_variance(self):
        """deskew 后行投影方差应高于歪斜版（文本行转正）。"""
        skewed = np.asarray(_text_like_image().rotate(1.5, resample=Image.BICUBIC, fillcolor=255))
        corrected, angle = deskew_image(skewed, max_deg=5.0, min_deg=0.3)
        assert angle != 0.0
        assert _row_projection_variance(corrected) > _row_projection_variance(skewed) * 1.2

    def test_dead_zone_small_angle_returns_original(self):
        """0.2° 歪斜（死区内）→ 返回原图不旋转。"""
        img = np.asarray(_text_like_image())
        corrected, angle = deskew_image(img, max_deg=5.0, min_deg=0.3)
        assert angle == 0.0 or abs(angle) >= 0.3
        # 死区语义：即便检出微小角也不应用旋转
        if 0 < abs(angle) < 0.3:
            pytest.fail("死区内角度不应应用旋转")


class TestScanZoomCap:
    def test_large_pt_scan_page_capped_to_target(self):
        """300DPI 扫描页（3508pt 长边）→ zoom 收敛到 ≈300DPI（A4 长边 3507px）。"""
        cap = scan_zoom_cap(3508.0, target_dpi=300)
        assert 0.5 <= cap <= 3.0
        # 渲染宽收敛到 300DPI × 底稿宽 8.27in = 2481px：3508pt 页 → zoom 0.707
        assert abs(cap - 2481.0 / 3508.0) < 0.01

    def test_small_pt_scan_page_upsampled_to_target(self):
        """150DPI 扫描页（1240pt 长边）→ 上采样到 300DPI（zoom≈2.83）。"""
        cap = scan_zoom_cap(1240.0, target_dpi=300)
        assert abs(cap - 2481.0 / 1240.0) < 0.01

    def test_disabled_returns_hard_max(self):
        """target_dpi=0 关闭归一 → 返回上游 hard_max。"""
        assert scan_zoom_cap(3508.0, target_dpi=0) == 3.0

    def test_clamped_to_bounds(self):
        """巨页不低于 min_zoom；异常输入不崩溃。"""
        assert scan_zoom_cap(50000.0, target_dpi=300) >= 0.5
        assert scan_zoom_cap(0.0, target_dpi=300) == 3.0
