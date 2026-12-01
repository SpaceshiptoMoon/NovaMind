"""扫描页预处理：小角 deskew（投影剖面方差法）与渲染 zoom 上限计算。

deskew 原理（OCR 预处理标准做法，Tesseract/ScanTailor 同款）：文字行水平时
行投影直方图出现尖锐峰（方差最大），逐候选角度旋转二值图取投影方差最大的
角度。仅适用小角歪斜（扫描仪/拍照 ±5° 内）；任意角度透视和大曲率 dewarp
（拍照书本页）需要深度模型，不在本模块射程（记录待办）。

失败方向安全：非文本页（文字像素占比过低）与亚死区角度返回原图不旋转；
估计/旋转异常由调用方兜底跳过——不转只影响本已难识别的页。
"""
from __future__ import annotations

import numpy as np

# 估计用降采样宽度（角度搜索在 600px 宽二值图上做，毫秒级）
_ESTIMATE_WIDTH_PX = 600
# 文本页判定：二值化后暗像素占比下限（纯图/空白页跳过 deskew）
_TEXT_PIXEL_RATIO_MIN = 0.02
# 死区：小于该角度视为噪声不旋转
DEFAULT_MIN_DEG = 0.3
# 页 pt 长边 → 渲染 zoom 上限的底稿宽度假设（英寸；A4/letter 宽 8.27-8.5）
_BASE_WIDTH_IN = 8.27


def scan_zoom_cap(page_long_pt: float, target_dpi: int, *, hard_max: float = 3.0, min_zoom: float = 0.5) -> float:
    """无文字层页的渲染 zoom 上限：渲染长边收敛到目标 DPI 等效像素。

    扫描 PDF 的页 pt 尺寸 = 扫描像素（1px=1pt），固定 zoom=3 对大 pt 扫描页
    是数倍上采样（实测 3508pt 页 → 10524px 渲染，OCR 前后处理成本随渲染像素
    超线性增长，V1 10 页 56.6s）。zoom 上限 = 目标 DPI × 底稿宽（假设 8.27in）
    ÷ 页 pt 长边，夹在 [min_zoom, hard_max]。

    Args:
        page_long_pt: 页 pt 长边。
        target_dpi: 目标 DPI（0 或负 = 不限，返回 hard_max）。
        hard_max: 上游 zoom 上限（递进重试的天花板）。
        min_zoom: 下限（防极小页渲染过小）。

    Returns:
        收敛后的渲染 zoom。
    """
    if target_dpi <= 0:
        return hard_max
    target_long_px = float(target_dpi) * _BASE_WIDTH_IN
    if page_long_pt <= 0:
        return hard_max
    return min(hard_max, max(min_zoom, target_long_px / page_long_pt))


def estimate_skew_angle(img: np.ndarray, max_deg: float = 5.0) -> float:
    """投影剖面方差法估计小角歪斜（度）。

    返回值语义：使 `deskew_image` 转正所需的 rotate 角度（PIL 逆时针为正）。
    非文本页（暗像素占比 < 2%）返回 0.0。

    Args:
        img: H×W 灰度或 RGB uint8 数组。
        max_deg: 搜索角度上限。

    Returns:
        估计歪斜角（度，保留两位小数）。
    """
    from PIL import Image

    gray = np.asarray(img)
    if gray.ndim == 3:
        gray = gray[..., :3].mean(axis=2)
    h, w = gray.shape
    scale = min(1.0, _ESTIMATE_WIDTH_PX / max(w, 1))
    if scale < 1.0:
        small = np.asarray(
            Image.fromarray(gray).resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.BILINEAR)
        )
    else:
        small = gray

    # 非文本页门（双条件）：文档文字页灰度 std ≈ 40-60（强双峰），均匀噪声
    # std < 10（实测噪声 fixture 0.29 报告的教训：仅 mean 阈值时噪声约半数
    # 像素判"暗"，投影搜索随机选到 max_deg 边缘角）；暗像素占比按 (p5+p95)/2
    # 阈值统计（自适应底色），文本页 ≈ 10-25% 远超 2% 下限。
    if float(small.std()) < 15.0:
        return 0.0
    p5, p95 = np.percentile(small, [5, 95])
    thr = (float(p5) + float(p95)) / 2
    dark_ratio = float((small < thr).mean())
    if dark_ratio < _TEXT_PIXEL_RATIO_MIN:
        return 0.0

    binary = (small < thr).astype(np.uint8) * 255

    pil = Image.fromarray(binary)

    def _score(angle_deg: float) -> float:
        rot = np.asarray(pil.rotate(angle_deg, resample=Image.BILINEAR, fillcolor=0), dtype=np.float64)
        proj = rot.sum(axis=1)
        return float(((proj - proj.mean()) ** 2).sum())

    coarse = [round(a, 2) for a in np.arange(-max_deg, max_deg + 0.25, 0.5)]
    best_angle, best_score = 0.0, _score(0.0)
    for a in coarse:
        s = _score(a)
        if s > best_score:
            best_angle, best_score = a, s
    fine = [round(a, 2) for a in np.arange(best_angle - 0.5, best_angle + 0.51, 0.1) if abs(a) <= max_deg]
    for a in fine:
        s = _score(a)
        if s > best_score:
            best_angle, best_score = a, s
    return round(best_angle, 2)


def deskew_image(
    img: np.ndarray,
    *,
    max_deg: float = 5.0,
    min_deg: float = DEFAULT_MIN_DEG,
) -> tuple[np.ndarray, float]:
    """小角 deskew：估计歪斜角并转正（死区内不旋转）。

    Args:
        img: 页图（H×W×3 uint8）。
        max_deg: 搜索角度上限。
        min_deg: 死区（小于该角度不旋转）。

    Returns:
        (校正后页图, 实际应用的旋转角) 二元组；死区/非文本页返回 (原图, 0.0)。
    """
    from PIL import Image

    src = np.asarray(img)
    angle = estimate_skew_angle(src, max_deg=max_deg)
    if abs(angle) < min_deg:
        return img, 0.0
    fill = 255 if src.ndim == 2 else (255, 255, 255)
    pil = Image.fromarray(src)
    corrected = pil.rotate(angle, resample=Image.BICUBIC, fillcolor=fill)
    return np.asarray(corrected), angle
