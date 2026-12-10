"""Batch analysis of whole-slide images (workstation or HPC: CCuB / MesoBFC).

The slide is never loaded whole. A low-resolution level is used to find tissue, then
full-resolution tiles are sampled inside the tissue and measured with the same
``analysis`` module as the GUI, so interactive and batch numbers are comparable.

Examples
--------
    python batch_analysis.py samples/CMU-1-Pyramid.tif
    python batch_analysis.py data/public --workers 4 --max-tiles 200
    sbatch slurm_batch_analysis.sh /scratch/pseudo /scratch/results
"""
import argparse
import csv
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import analysis  # noqa: E402
from app import STAIN_INVERSE, DAB_INVERSE, levels, read_region, slide_reader, slide_mpp  # noqa: E402

EXTENSIONS = (".svs", ".tif", ".tiff", ".ndpi", ".scn", ".mrxs", ".bif", ".vms", ".svslide")
BASES = {"he": STAIN_INVERSE, "hdab": DAB_INVERSE}


def analyze_slide(slide_path, tile_size=512, max_tiles=150, stain="he"):
    """Return whole-slide parameters for one WSI."""
    started = time.perf_counter()
    basis = BASES[stain]
    with slide_reader(str(slide_path)) as slide:
        if slide is None:
            raise ValueError(f"Could not open slide: {slide_path}")
        pyramid = levels(slide)
        full_w, full_h, _ = pyramid[0]
        mpp = slide_mpp(slide)
        px_mpp = mpp or analysis.DEFAULTS["assumed_mpp"]

        # Overview: the smallest level that is still at least ~1000 px wide.
        overview_level = len(pyramid) - 1
        for i, (w, _, _) in enumerate(pyramid):
            if w <= 4000:
                overview_level = i
                break
        ow, oh, odown = pyramid[overview_level]
        overview = np.asarray(read_region(slide, overview_level, 0, 0, ow, oh))
        tissue = analysis.tissue_mask(analysis.optical_density(overview), analysis.DEFAULTS["tissue_od"])
        tissue_fraction = float(tissue.mean())
        tissue_px0 = float(tissue.sum()) * odown * odown
        tissue_mm2 = tissue_px0 * px_mpp * px_mpp / 1e6

        # Candidate tiles inside tissue, spread evenly over the slide.
        candidates = []
        for y0 in range(0, full_h, tile_size):
            for x0 in range(0, full_w, tile_size):
                oy = min(oh - 1, int((y0 + tile_size / 2) / odown))
                ox = min(ow - 1, int((x0 + tile_size / 2) / odown))
                if tissue[oy, ox]:
                    candidates.append((x0, y0))
        if len(candidates) > max_tiles:
            pick = np.linspace(0, len(candidates) - 1, max_tiles).astype(int)
            candidates = [candidates[i] for i in pick]

        nuclei = 0
        tissue_sampled = 0
        stain2_px = 0
        coherence = []
        intensity = []
        for x0, y0 in candidates:
            w, h = min(tile_size, full_w - x0), min(tile_size, full_h - y0)
            pixels = np.asarray(read_region(slide, 0, x0, y0, w, h))
            r = analysis.analyze(pixels, basis, preset=stain, mpp=mpp,
                                 include=("tissue", "nuclei", "stain2", "orientation", "intensity"))
            if r["tissue_pixels"] < 0.1 * w * h:
                continue
            tissue_sampled += r["tissue_pixels"]
            nuclei += r["nuclei_count"]
            stain2_px += r["stain2_fraction"] * r["tissue_pixels"]
            coherence.append(r["orientation"]["coherence"])
            intensity.append(r["mean_intensity"])

    sampled_mm2 = tissue_sampled * px_mpp * px_mpp / 1e6
    density = nuclei / sampled_mm2 if sampled_mm2 else 0.0
    return {
        "slide_name": Path(slide_path).name,
        "full_dimensions": [full_w, full_h],
        "pyramid_levels": len(pyramid),
        "mpp": round(px_mpp, 4),
        "calibrated": bool(mpp),
        "stain": stain,
        "tissue_area_px": int(tissue_px0),
        "tissue_area_mm2": round(tissue_mm2, 3),
        "tissue_percentage": round(100 * tissue_fraction, 2),
        "tiles_sampled": len(intensity),
        "nuclei_counted": nuclei,
        "nuclei_per_mm2": round(density, 1),
        "nuclei_density_per_10k_px": round(nuclei / (tissue_sampled / 1e4), 1) if tissue_sampled else 0.0,
        "estimated_total_nuclei": int(density * tissue_mm2),
        "stain2_percentage": round(100 * stain2_px / tissue_sampled, 2) if tissue_sampled else 0.0,
        "orientation_coherence": round(float(np.mean(coherence)), 3) if coherence else 0.0,
        "mean_tissue_intensity": round(float(np.mean(intensity)), 1) if intensity else 0.0,
        "elapsed_seconds": round(time.perf_counter() - started, 2),
    }


def _worker(args):
    path, tile_size, max_tiles, stain = args
    return path, analyze_slide(path, tile_size, max_tiles, stain)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("input", type=Path, nargs="+", help="WSI files or folders of WSIs")
    parser.add_argument("--output", type=Path, default=ROOT/"data"/"batch_results")
    parser.add_argument("--max-tiles", type=int, default=150, help="full-resolution tiles sampled per slide")
    parser.add_argument("--tile-size", type=int, default=512)
    parser.add_argument("--stain", choices=sorted(BASES), default="he")
    parser.add_argument("--workers", type=int,
                        default=int(os.environ.get("SLURM_CPUS_PER_TASK", "0")) or min(4, os.cpu_count() or 1),
                        help="parallel slides (defaults to SLURM_CPUS_PER_TASK on a cluster)")
    args = parser.parse_args()

    slides = []
    for item in args.input:
        if item.is_file():
            slides.append(item)
        elif item.is_dir():
            slides.extend(sorted(p for p in item.iterdir() if p.suffix.lower() in EXTENSIONS))
        else:
            parser.error(f"Input path not found: {item}")
    if not slides:
        print("No slide files found.")
        return
    args.output.mkdir(parents=True, exist_ok=True)
    print(f"{len(slides)} slide(s), {args.workers} worker(s) -> {args.output}")

    results = []
    jobs = [(str(s), args.tile_size, args.max_tiles, args.stain) for s in slides]
    started = time.perf_counter()
    with ProcessPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {pool.submit(_worker, job): job[0] for job in jobs}
        for done, future in enumerate(as_completed(futures), 1):
            name = Path(futures[future]).name
            try:
                path, metrics = future.result()
            except Exception as exc:
                print(f"[{done}/{len(slides)}] {name}: FAILED ({exc})")
                continue
            results.append(metrics)
            (args.output/f"{Path(path).stem}_analysis.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
            print(f"[{done}/{len(slides)}] {name}: tissue {metrics['tissue_percentage']}% · "
                  f"{metrics['nuclei_per_mm2']} nuclei/mm² · {metrics['elapsed_seconds']} s")

    if results:
        results.sort(key=lambda r: r["slide_name"])
        with (args.output/"batch_summary.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(results[0]))
            writer.writeheader()
            writer.writerows(results)
        print(f"Done in {time.perf_counter() - started:.1f} s. Summary: {args.output/'batch_summary.csv'}")


if __name__ == "__main__":
    main()
