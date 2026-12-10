"""Build a viewable pyramidal TIFF from a slide that has only its full-resolution level.

Some exports, for example a single DICOM instance from a Leica GT450 scanner, hold only the
base level. A viewer then has to decode the whole slide to show it zoomed out. This tool reads
the base level once, in strips, and writes a tiled, JPEG-compressed BigTIFF with levels at
1x, 4x, 16x, 64x and 256x downsampling, which OpenSlide opens as a normal pyramid.

The output carries only pixels and the pixel size: no DICOM header, label or macro image, so it
is also free of the identifiers that the source file may contain.

    python prepare_slide.py image.dcm --output data/dataset/course-slide.tif
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys
import tempfile
import time

import numpy as np
import openslide
import tifffile

TILE = 256
FACTOR = 4          # downsampling between pyramid levels
BLOCK = 8192        # width of one parallel read inside a strip


def to_rgb(region):
    """OpenSlide returns RGBA; transparent pixels (outside the scanned area) become white."""
    rgba = np.asarray(region)
    rgb = rgba[..., :3].copy()
    rgb[rgba[..., 3] == 0] = 255
    return rgb


def shrink(array):
    """Average FACTOR x FACTOR blocks; the input dimensions must be multiples of FACTOR."""
    h, w, _ = array.shape
    blocks = array.reshape(h // FACTOR, FACTOR, w // FACTOR, FACTOR, 3).astype(np.uint16)
    return (blocks.sum(axis=(1, 3)) // (FACTOR * FACTOR)).astype(np.uint8)


def pad(array, multiple):
    h, w, _ = array.shape
    ph, pw = -h % multiple, -w % multiple
    if not ph and not pw:
        return array
    return np.pad(array, ((0, ph), (0, pw), (0, 0)), constant_values=255)


def tiles_from(array, height, width):
    for y in range(0, height, TILE):
        for x in range(0, width, TILE):
            tile = np.full((TILE, TILE, 3), 255, dtype=np.uint8)
            part = array[y:y + TILE, x:x + TILE]
            tile[:part.shape[0], :part.shape[1]] = part
            yield tile


def base_tiles(slide, width, height, padded_width, reduced, pool, progress):
    """Yield level-0 tiles row by row and fill the 4x level as a side effect."""
    for y in range(0, height, TILE):
        rows = min(TILE, height - y)
        strip = np.full((TILE, padded_width, 3), 255, dtype=np.uint8)
        jobs = [(x, min(BLOCK, width - x)) for x in range(0, width, BLOCK)]
        parts = pool.map(lambda job: to_rgb(slide.read_region((job[0], y), 0, (job[1], rows))), jobs)
        for (x, w), part in zip(jobs, parts):
            strip[:rows, x:x + w] = part
        reduced[y // FACTOR:(y + TILE) // FACTOR] = shrink(strip)
        for x in range(0, width, TILE):
            yield strip[:, x:x + TILE]
        progress(y + rows, height)


def convert(source, dest, quality=85, workers=None):
    workers = workers or min(8, os.cpu_count() or 2)
    with openslide.OpenSlide(str(source)) as slide:
        width, height = slide.dimensions
        try:
            mpp = float(slide.properties.get(openslide.PROPERTY_NAME_MPP_X, "") or 0) or None
        except ValueError:
            mpp = None
        padded_width = width + (-width % TILE)
        padded_height = height + (-height % TILE)
        started = time.time()

        def progress(done, total):
            elapsed = time.time() - started
            print(f"\r  base level {100 * done / total:5.1f}%  {elapsed:6.0f} s", end="", flush=True)

        def options(scale):
            extra = {}
            if mpp:  # TIFF resolution in pixels per centimetre -> openslide.mpp-x
                extra = {"resolution": (1e4 / (mpp * scale), 1e4 / (mpp * scale)), "resolutionunit": "CENTIMETER"}
            return dict(tile=(TILE, TILE), photometric="rgb", compression="jpeg",
                        compressionargs={"level": quality}, metadata=None, software=False,
                        maxworkers=workers, **extra)

        temporary = dest.with_suffix(".partial")
        with tempfile.TemporaryDirectory(dir=dest.parent, ignore_cleanup_errors=True) as scratch:
            reduced = np.lib.format.open_memmap(
                Path(scratch)/"level1.npy", mode="w+", dtype=np.uint8,
                shape=(padded_height // FACTOR, padded_width // FACTOR, 3))
            try:
                with tifffile.TiffWriter(temporary, bigtiff=True) as writer, \
                        ThreadPoolExecutor(workers) as pool:
                    writer.write(base_tiles(slide, width, height, padded_width, reduced, pool, progress),
                                 shape=(height, width, 3), dtype=np.uint8, **options(1))
                    print()
                    level, scale = reduced, FACTOR
                    while True:
                        h, w = -(-height // scale), -(-width // scale)
                        writer.write(tiles_from(level, h, w), shape=(h, w, 3), dtype=np.uint8,
                                     subfiletype=1, **options(scale))
                        print(f"  level 1/{scale}: {w} x {h}")
                        if max(h, w) <= 2048:
                            break
                        level, scale = shrink(pad(np.asarray(level[:h, :w]), FACTOR)), scale * FACTOR
                level = reduced = None  # release the memory-mapped scratch file before cleanup
                with openslide.OpenSlide(str(temporary)) as check:
                    assert check.dimensions == (width, height), "pyramid check failed"
                    levels = check.level_count
                os.replace(temporary, dest)
            finally:
                if temporary.exists():
                    temporary.unlink()
    return {"width": width, "height": height, "levels": levels, "mpp": mpp,
            "seconds": round(time.time() - started, 1), "bytes": dest.stat().st_size}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", type=Path, help="slide readable by OpenSlide (e.g. a DICOM .dcm)")
    parser.add_argument("--output", type=Path, required=True, help="destination .tif")
    parser.add_argument("--quality", type=int, default=85, help="JPEG quality (default 85)")
    parser.add_argument("--workers", type=int, help="parallel readers and encoders")
    args = parser.parse_args()
    source = args.source.resolve(strict=True)
    dest = args.output.resolve()
    if dest.suffix.lower() not in (".tif", ".tiff"):
        parser.error("The output must be a .tif file.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with openslide.OpenSlide(str(source)) as slide:
        print(f"{source.name}: {slide.dimensions[0]} x {slide.dimensions[1]} px, "
              f"{slide.level_count} level(s), vendor {slide.properties.get('openslide.vendor')}")
    result = convert(source, dest, args.quality, args.workers)
    print(f"Wrote {dest} ({result['bytes'] / 2**20:.0f} MiB, {result['levels']} levels) "
          f"in {result['seconds']} s")


if __name__ == "__main__":
    sys.exit(main())
