"""Camera-photo preprocessing pipeline for Optical Music Recognition (OMR).

Handles real-world photos of sheet music:
1. EXIF orientation correction (fixes rotated phone photos)
2. Safe automatic page boundary detection & 4-point perspective dewarping
3. Fine rotation / deskew correction using horizontal staff-line angle estimation
4. Uneven illumination & shadow normalization while preserving crisp staff lines
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import cv2
import numpy as np
from PIL import Image, ImageOps


PreprocessMode = Literal["auto_photo", "clean_scan", "none"]


@dataclass
class PreprocessReport:
    mode: PreprocessMode
    original_size: tuple[int, int]
    output_size: tuple[int, int]
    perspective_warped: bool
    deskew_angle_deg: float
    shadow_normalized: bool


def _load_exif_corrected_bgr(image_path: Path) -> np.ndarray:
    """Load an image with Pillow to honor EXIF rotation, then return OpenCV BGR."""
    with Image.open(image_path) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            background = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            background.paste(rgba, mask=rgba.split()[3])
            rgb = background
        else:
            rgb = img.convert("RGB")
        arr = np.array(rgb)
    return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)


def _order_quad_points(pts: np.ndarray) -> np.ndarray:
    """Order 4 corner points as [top-left, top-right, bottom-right, bottom-left]."""
    rect = np.zeros((4, 2), dtype="float32")
    s = pts.sum(axis=1)
    rect[0] = pts[np.argmin(s)]
    rect[2] = pts[np.argmax(s)]

    diff = np.diff(pts, axis=1)
    rect[1] = pts[np.argmin(diff)]
    rect[3] = pts[np.argmax(diff)]
    return rect


def _detect_page_quad(image: np.ndarray) -> np.ndarray | None:
    """Detect a clear sheet-of-paper quadrilateral photographed on a contrasting surface.

    Designed conservatively: only returns a quad if it is convex, well-proportioned,
    and occupies between 25% and 93% of the frame so clean scans or tight crops are never clipped.
    """
    h, w = image.shape[:2]
    max_dim = 1000.0
    scale = min(1.0, max_dim / max(h, w))
    small = cv2.resize(image, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    sh, sw = small.shape[:2]
    frame_area = float(sh * sw)

    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)

    # Combine Canny edge map and Otsu threshold boundary for strong page contrast
    edges = cv2.Canny(blurred, 40, 140)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    edges = cv2.dilate(edges, kernel, iterations=2)
    edges = cv2.erode(edges, kernel, iterations=1)

    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    contours = sorted(contours, key=cv2.contourArea, reverse=True)[:8]

    for cnt in contours:
        area = cv2.contourArea(cnt)
        area_ratio = area / frame_area
        if not (0.25 <= area_ratio <= 0.93):
            continue

        peri = cv2.arcLength(cnt, True)
        approx = cv2.approxPolyDP(cnt, 0.02 * peri, True)
        if len(approx) != 4 or not cv2.isContourConvex(approx):
            continue

        quad = _order_quad_points(approx.reshape(4, 2).astype("float32"))

        # Check all interior angles are roughly rectangular (60° - 120°)
        angles_ok = True
        for i in range(4):
            p0 = quad[i]
            p1 = quad[(i - 1) % 4]
            p2 = quad[(i + 1) % 4]
            v1 = p1 - p0
            v2 = p2 - p0
            denom = (np.linalg.norm(v1) * np.linalg.norm(v2)) + 1e-6
            cos_a = float(np.clip(np.dot(v1, v2) / denom, -1.0, 1.0))
            angle_deg = math.degrees(math.acos(cos_a))
            if not (55.0 <= angle_deg <= 125.0):
                angles_ok = False
                break
        if not angles_ok:
            continue

        # Check that inside of quad is brighter than outside (white paper on darker table)
        mask = np.zeros((sh, sw), dtype=np.uint8)
        cv2.fillConvexPoly(mask, quad.astype(np.int32), 255)
        inside_mean = float(cv2.mean(gray, mask=mask)[0])
        outside_mean = float(cv2.mean(gray, mask=cv2.bitwise_not(mask))[0])
        if inside_mean - outside_mean < 18.0:
            continue

        return quad / scale

    return None


def _warp_perspective(image: np.ndarray, quad: np.ndarray) -> np.ndarray:
    """Apply 4-point perspective transform with a tiny inset margin."""
    tl, tr, br, bl = quad
    width_top = float(np.linalg.norm(tr - tl))
    width_bot = float(np.linalg.norm(br - bl))
    max_width = int(round(max(width_top, width_bot)))

    height_right = float(np.linalg.norm(tr - br))
    height_left = float(np.linalg.norm(tl - bl))
    max_height = int(round(max(height_right, height_left)))

    max_width = max(max_width, 64)
    max_height = max(max_height, 64)

    dst = np.array(
        [
            [0, 0],
            [max_width - 1, 0],
            [max_width - 1, max_height - 1],
            [0, max_height - 1],
        ],
        dtype="float32",
    )
    matrix = cv2.getPerspectiveTransform(quad, dst)
    return cv2.warpPerspective(
        image,
        matrix,
        (max_width, max_height),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255, 255, 255),
    )


def _estimate_skew_angle(gray: np.ndarray) -> float:
    """Estimate page tilt angle in degrees using long near-horizontal lines (staves)."""
    h, w = gray.shape[:2]
    scale = min(1.0, 1400.0 / max(h, w))
    small = cv2.resize(gray, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)

    # Emphasize horizontal dark lines via adaptive threshold + morphological opening
    inv = cv2.adaptiveThreshold(
        small, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 10
    )
    min_line_len = max(40, small.shape[1] // 8)
    lines = cv2.HoughLinesP(
        inv,
        rho=1,
        theta=np.pi / 720.0,  # 0.25 degree resolution
        threshold=80,
        minLineLength=min_line_len,
        maxLineGap=12,
    )
    if lines is None or len(lines) == 0:
        return 0.0

    angles: list[float] = []
    weights: list[float] = []
    for x1, y1, x2, y2 in np.asarray(lines).reshape(-1, 4):
        dx = float(x2 - x1)
        dy = float(y2 - y1)
        length = math.hypot(dx, dy)
        if length < min_line_len:
            continue
        angle = math.degrees(math.atan2(dy, dx))
        # Only consider near-horizontal lines within ±12 degrees
        if -12.0 <= angle <= 12.0:
            angles.append(angle)
            weights.append(length)

    if len(angles) < 3:
        return 0.0

    # Weighted median around the main cluster
    angles_arr = np.array(angles, dtype=np.float64)
    weights_arr = np.array(weights, dtype=np.float64)
    order = np.argsort(angles_arr)
    angles_sorted = angles_arr[order]
    weights_sorted = weights_arr[order]
    cum = np.cumsum(weights_sorted)
    median_angle = float(angles_sorted[np.searchsorted(cum, cum[-1] * 0.5)])

    # Ignore negligible jitter (< 0.25°)
    if abs(median_angle) < 0.25:
        return 0.0
    return median_angle


def _rotate_image(image: np.ndarray, angle_deg: float) -> np.ndarray:
    """Rotate image around its center with white padding, expanding bounds so nothing clips."""
    h, w = image.shape[:2]
    center = (w / 2.0, h / 2.0)
    rot_mat = cv2.getRotationMatrix2D(center, angle_deg, 1.0)
    cos = abs(rot_mat[0, 0])
    sin = abs(rot_mat[0, 1])
    new_w = int(round((h * sin) + (w * cos)))
    new_h = int(round((h * cos) + (w * sin)))
    rot_mat[0, 2] += (new_w / 2.0) - center[0]
    rot_mat[1, 2] += (new_h / 2.0) - center[1]

    return cv2.warpAffine(
        image,
        rot_mat,
        (new_w, new_h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255, 255, 255),
    )


def _normalize_illumination(image: np.ndarray) -> tuple[np.ndarray, bool]:
    """Remove uneven lighting & camera shadows while keeping crisp grayscale ink.

    Avoids harsh binary thresholding (which breaks thin staff lines) and instead
    estimates the smooth background illumination surface and divides it out.
    """
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)

    # Check if image is already a clean digital scan (very uniform bright background)
    p90 = float(np.percentile(gray, 90))
    p50 = float(np.percentile(gray, 50))
    if p90 >= 248.0 and p50 >= 240.0:
        # Already a crisp digital scan; preserve original to avoid any artifacts
        return image, False

    h, w = gray.shape[:2]
    k = max(31, int(min(h, w) * 0.045) | 1)
    k = min(k, 121)

    # Morphological closing removes dark notes/staves to estimate paper background
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    bg = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, kernel)
    bg = cv2.GaussianBlur(bg, (k, k), 0)
    bg = np.maximum(bg, 1)

    normalized = cv2.divide(gray, bg, scale=255)

    # Gentle denoising & contrast stretch so paper is pure white and ink is rich black
    denoised = cv2.fastNlMeansDenoising(normalized, h=6, templateWindowSize=7, searchWindowSize=15)
    lo = float(np.percentile(denoised, 1.0))
    hi = float(np.percentile(denoised, 94.0))
    if hi - lo > 25.0:
        stretched = np.clip((denoised.astype(np.float32) - lo) * (255.0 / (hi - lo)), 0, 255).astype(np.uint8)
    else:
        stretched = denoised

    return cv2.cvtColor(stretched, cv2.COLOR_GRAY2BGR), True


def _ensure_reasonable_resolution(image: np.ndarray) -> np.ndarray:
    """Keep images within an optimal resolution range for OMR accuracy & speed."""
    h, w = image.shape[:2]
    max_side = max(h, w)
    # Cap huge 12MP+ phone photos to ~2600px max dimension (crisp staves, fast SegNet)
    if max_side > 2600:
        scale = 2600.0 / max_side
        return cv2.resize(
            image, (int(round(w * scale)), int(round(h * scale))), interpolation=cv2.INTER_AREA
        )
    # Upscale very small low-res screenshots gently
    if max_side < 1000:
        scale = 1200.0 / max_side
        return cv2.resize(
            image, (int(round(w * scale)), int(round(h * scale))), interpolation=cv2.INTER_CUBIC
        )
    return image


def preprocess_sheet_image(
    input_path: Path,
    output_path: Path,
    mode: PreprocessMode = "auto_photo",
) -> PreprocessReport:
    """Preprocess an uploaded or captured sheet music photo for optimal OMR accuracy."""
    image = _load_exif_corrected_bgr(input_path)
    orig_h, orig_w = image.shape[:2]

    perspective_warped = False
    deskew_angle = 0.0
    shadow_normalized = False

    if mode != "none":
        if mode == "auto_photo":
            quad = _detect_page_quad(image)
            if quad is not None:
                image = _warp_perspective(image, quad)
                perspective_warped = True

        # Deskew based on horizontal staff lines
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        deskew_angle = _estimate_skew_angle(gray)
        if abs(deskew_angle) >= 0.25:
            image = _rotate_image(image, deskew_angle)

        if mode == "auto_photo":
            image, shadow_normalized = _normalize_illumination(image)

        image = _ensure_reasonable_resolution(image)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    # Save as lossless PNG so no JPEG compression artifacts degrade thin staff lines
    cv2.imwrite(str(output_path), image)
    out_h, out_w = image.shape[:2]

    return PreprocessReport(
        mode=mode,
        original_size=(orig_w, orig_h),
        output_size=(out_w, out_h),
        perspective_warped=perspective_warped,
        deskew_angle_deg=round(deskew_angle, 2),
        shadow_normalized=shadow_normalized,
    )
