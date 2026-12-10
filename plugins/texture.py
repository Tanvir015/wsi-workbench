"""Example plug-in: tissue texture (grey-level entropy and stain-1 heterogeneity).

Any ``*.py`` file in this folder is loaded at start-up. Register a function with
``analysis.register(name, label)``; it receives the ROI pixels and a context with
the optical density, tissue mask, stain concentrations, grey image and µm/px, and
returns a flat dict of numbers. The values appear in the GUI and the JSON export.
"""
import numpy as np

import analysis


@analysis.register("texture", "Texture")
def texture(pixels, ctx):
    tissue = ctx["tissue"]
    if tissue.sum() < 64:
        return {"entropy_bits": 0.0, "stain1_cv": 0.0}
    grey = ctx["gray"][tissue].astype(np.uint8)
    hist = np.bincount(grey, minlength=256).astype(np.float64)
    p = hist[hist > 0] / hist.sum()
    stain1 = ctx["concentrations"][..., 0][tissue]
    return {
        "entropy_bits": round(float(-(p * np.log2(p)).sum()), 3),
        "stain1_cv": round(float(stain1.std() / max(stain1.mean(), 1e-6)), 3),
    }
