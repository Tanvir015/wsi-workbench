"""Quantitative histology parameters shared by the GUI and the batch pipeline.

Everything here works on an RGB numpy array (one ROI or one tile) and is
stain-agnostic: the stain basis is passed in, so the same code serves H&E,
H-DAB, Masson trichrome or any custom optical-density pair.

Measurements
------------
tissue      tissue area and fraction (optical-density mask, glass removed)
nuclei      nuclei count, density, mean area (stain-1 channel, Otsu + labelling)
stain2      stain-2 positive fraction (eosin / collagen / DAB, depending on stain)
orientation dominant fibre orientation and coherence (structure tensor)
intensity   mean intensity and fraction of pixels below a grey threshold

Extra measurements can be registered as plug-ins, see ``plugins/README.md``.
"""
import importlib.util
import math
from pathlib import Path

import numpy as np
from scipy import ndimage as ndi

ROOT = Path(__file__).resolve().parent

DEFAULTS = {
    "tissue_od": 0.15,       # mean optical density above which a pixel is tissue
    "nucleus_min_um2": 12.0,  # smallest nucleus kept (µm²)
    "nucleus_max_um2": 400.0,  # objects larger than this are treated as clumps
    "assumed_mpp": 0.5,       # µm per pixel when the slide carries no calibration
    "stain2_threshold": 0.25,  # stain-2 concentration counted as positive
}

STAIN_NAMES = {
    "he": ("Hematoxylin", "Eosin"),
    "hdab": ("Hematoxylin", "DAB"),
    "custom": ("Stain 1", "Stain 2"),
}

PLUGINS = {}


def register(name, label):
    """Decorator for plug-in measurements: fn(pixels, ctx) -> dict of values."""
    def wrap(fn):
        PLUGINS[name] = {"label": label, "fn": fn}
        return fn
    return wrap


def load_plugins(folder=ROOT/"plugins"):
    for path in sorted(folder.glob("*.py")):
        if path.name.startswith("_"):
            continue
        spec = importlib.util.spec_from_file_location(f"wsi_plugin_{path.stem}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)


def optical_density(pixels):
    return -np.log((pixels.astype(np.float32) + 1.0) / 256.0)


def otsu(values, bins=128):
    values = values[np.isfinite(values)]
    if values.size < 16:
        return float(values.mean()) if values.size else 0.0
    hist, edges = np.histogram(values, bins=bins)
    centers = (edges[:-1] + edges[1:]) / 2
    weight1 = np.cumsum(hist)
    weight2 = np.cumsum(hist[::-1])[::-1]
    mean1 = np.cumsum(hist * centers) / np.maximum(weight1, 1)
    mean2 = (np.cumsum((hist * centers)[::-1]) / np.maximum(weight2[::-1], 1))[::-1]
    variance = weight1[:-1] * weight2[1:] * (mean1[:-1] - mean2[1:]) ** 2
    return float(centers[:-1][np.argmax(variance)])


def tissue_mask(od, threshold):
    mask = od.mean(axis=2) > threshold
    mask = ndi.binary_closing(mask, iterations=2)
    mask = ndi.binary_fill_holes(mask)
    return ndi.binary_opening(mask, iterations=1)


def concentrations(od, inverse_basis):
    return np.maximum(od @ inverse_basis, 0)


def segment_nuclei(stain1, tissue, mpp, params):
    """Return (labels, count, areas_px) for nuclei found in the stain-1 channel."""
    smooth = ndi.gaussian_filter(stain1, 1.0)
    inside = smooth[tissue]
    if inside.size < 64:
        return np.zeros(stain1.shape, np.int32), 0, np.array([])
    threshold = max(otsu(inside), 0.25)
    mask = (smooth > threshold) & tissue
    mask = ndi.binary_opening(mask, iterations=1)
    mask = ndi.binary_fill_holes(mask)
    labels, n = ndi.label(mask)
    if n == 0:
        return labels, 0, np.array([])
    areas = ndi.sum_labels(mask, labels, np.arange(1, n + 1))
    px_area = mpp * mpp
    min_px = params["nucleus_min_um2"] / px_area
    max_px = params["nucleus_max_um2"] / px_area
    keep = areas >= min_px
    lookup = np.zeros(n + 1, bool)
    lookup[1:] = keep
    labels = np.where(lookup[labels], labels, 0)
    kept = areas[keep]
    if kept.size == 0:
        return labels, 0, kept
    # Clumps of touching nuclei: estimate how many typical nuclei they hold.
    typical = float(np.median(kept[kept <= max_px])) if np.any(kept <= max_px) else max_px
    count = int(np.sum(np.where(kept > max_px, np.round(kept / typical), 1)))
    return labels, count, kept


def orientation(gray, tissue, sigma=2.0):
    """Structure-tensor fibre orientation: dominant angle (0–180°), coherence, histogram."""
    g = ndi.gaussian_filter(gray, 1.0)
    gx = ndi.sobel(g, axis=1)
    gy = ndi.sobel(g, axis=0)
    jxx = ndi.gaussian_filter(gx * gx, sigma)
    jyy = ndi.gaussian_filter(gy * gy, sigma)
    jxy = ndi.gaussian_filter(gx * gy, sigma)
    weight = tissue.astype(np.float32)
    a, b, c = (float((j * weight).sum()) for j in (jxx, jyy, jxy))
    if a + b <= 1e-9:
        return {"angle_deg": None, "coherence": 0.0, "histogram": [0.0] * 18}
    # Gradients point across fibres, so the fibre direction is perpendicular.
    angle = (math.degrees(0.5 * math.atan2(2 * c, a - b)) + 90.0) % 180.0
    coherence = math.sqrt((a - b) ** 2 + 4 * c * c) / (a + b)
    local = (np.degrees(0.5 * np.arctan2(2 * jxy, jxx - jyy)) + 90.0) % 180.0
    energy = np.sqrt((jxx - jyy) ** 2 + 4 * jxy ** 2) * weight
    hist, _ = np.histogram(local, bins=18, range=(0, 180), weights=energy)
    total = hist.sum()
    hist = (hist / total).tolist() if total > 0 else [0.0] * 18
    # Image rows grow downwards; report angles counter-clockwise from the x axis.
    return {"angle_deg": round((180.0 - angle) % 180.0, 1), "coherence": round(coherence, 3),
            "histogram": [round(v, 4) for v in hist[::-1]]}


def analyze(pixels, inverse_basis, *, preset="he", mpp=None, threshold=130, params=None,
            include=("tissue", "nuclei", "stain2", "orientation", "intensity")):
    """Compute the measurement set on an RGB uint8 array."""
    params = {**DEFAULTS, **(params or {})}
    calibrated = bool(mpp)
    mpp = float(mpp) if mpp else params["assumed_mpp"]
    pixels = np.asarray(pixels)[..., :3]
    h, w = pixels.shape[:2]
    total = h * w
    od = optical_density(pixels)
    tissue = tissue_mask(od, params["tissue_od"])
    tissue_px = int(tissue.sum())
    tissue_mm2 = tissue_px * mpp * mpp / 1e6
    gray = pixels.astype(np.float32) @ np.array([0.299, 0.587, 0.114], np.float32)
    names = STAIN_NAMES.get(preset, STAIN_NAMES["custom"])
    result = {
        "width": w, "height": h, "total_pixels": total,
        "mpp": round(mpp, 4), "calibrated": calibrated,
        "stain_names": list(names),
    }
    conc = concentrations(od, inverse_basis)
    if "tissue" in include:
        result.update({
            "tissue_pixels": tissue_px,
            "tissue_fraction": tissue_px / total,
            "tissue_area_mm2": round(tissue_mm2, 5),
        })
    if "nuclei" in include:
        labels, count, areas = segment_nuclei(conc[..., 0], tissue, mpp, params)
        density_mm2 = count / tissue_mm2 if tissue_mm2 > 0 else 0.0
        result.update({
            "nuclei_count": count,
            "nuclei_density": round(count / max(tissue_px / 10000.0, 1e-9), 1) if tissue_px else 0.0,
            "nuclei_per_mm2": round(density_mm2, 1),
            "nucleus_mean_area_um2": round(float(areas.mean()) * mpp * mpp, 1) if areas.size else 0.0,
        })
    if "stain2" in include:
        positive = (conc[..., 1] > params["stain2_threshold"]) & tissue
        result.update({
            "stain2_fraction": float(positive.sum() / tissue_px) if tissue_px else 0.0,
            "stain1_mean_od": round(float(conc[..., 0][tissue].mean()), 3) if tissue_px else 0.0,
            "stain2_mean_od": round(float(conc[..., 1][tissue].mean()), 3) if tissue_px else 0.0,
        })
    if "orientation" in include:
        result["orientation"] = orientation(gray, tissue)
    if "intensity" in include:
        dark = int(np.count_nonzero(gray <= threshold))
        result.update({
            "dark_pixels": dark,
            "fraction": dark / total,
            "mean_intensity": float(gray.mean()),
        })
    ctx = {"od": od, "tissue": tissue, "concentrations": conc, "gray": gray, "mpp": mpp,
           "params": params}
    plugins = {}
    for name, plugin in PLUGINS.items():
        try:
            plugins[name] = {"label": plugin["label"], "values": plugin["fn"](pixels, ctx)}
        except Exception as exc:  # a faulty plug-in must not break the core analysis
            plugins[name] = {"label": plugin["label"], "error": str(exc)}
    if plugins:
        result["plugins"] = plugins
    return result


def overlay(pixels, inverse_basis, kind, *, mpp=None, params=None):
    """Return an RGB array with tissue or nuclei outlines drawn on the ROI."""
    params = {**DEFAULTS, **(params or {})}
    mpp = float(mpp) if mpp else params["assumed_mpp"]
    pixels = np.asarray(pixels)[..., :3].copy()
    od = optical_density(pixels)
    tissue = tissue_mask(od, params["tissue_od"])
    if kind == "tissue_mask":
        edge = tissue ^ ndi.binary_erosion(tissue, iterations=2)
        shade = pixels.astype(np.float32)
        shade[~tissue] = shade[~tissue] * 0.35 + np.array([40, 40, 40]) * 0.65
        out = shade.astype(np.uint8)
        out[edge] = (0, 150, 136)
        return out
    labels, _, _ = segment_nuclei(concentrations(od, inverse_basis)[..., 0], tissue, mpp, params)
    mask = labels > 0
    edge = mask ^ ndi.binary_erosion(mask)
    out = pixels
    out[mask] = (0.55 * out[mask] + 0.45 * np.array([255, 196, 0])).astype(np.uint8)
    out[edge] = (20, 20, 20)
    return out


load_plugins()
