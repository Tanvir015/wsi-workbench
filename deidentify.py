"""Create an identifier-stripped tiled TIFF inside the source environment."""
import argparse
import json
import os
from pathlib import Path
import secrets

import numpy as np
from app import levels, read_region, slide_reader
import tifffile

TILE = 256


def tiles(slide, level, width, height):
    for y in range(0, height, TILE):
        for x in range(0, width, TILE):
            w, h = min(TILE, width-x), min(TILE, height-y)
            tile = np.full((TILE, TILE, 3), 255, dtype=np.uint8)
            tile[:h, :w] = np.asarray(read_region(slide, level, x, y, w, h))
            yield tile


def convert(source, output):
    case = secrets.token_hex(20)
    dest = output/(case + ".tif")
    temporary = output/(case + ".partial")
    try:
        with slide_reader(str(source)) as slide, tifffile.TiffWriter(temporary, bigtiff=True) as writer:
            for index, (width, height, _) in enumerate(levels(slide)):
                writer.write(
                    tiles(slide, index, width, height), shape=(height, width, 3), dtype=np.uint8,
                    tile=(TILE, TILE), photometric="rgb", compression="deflate",
                    subfiletype=int(index != 0), metadata=None, software=False, maxworkers=1,
                )
        with slide_reader(str(temporary)) as slide:
            if slide.associated_images:
                raise ValueError("Unexpected associated images in the TIFF.")
        os.replace(temporary, dest)
        return case, dest
    finally:
        temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--local-mapping", type=Path, required=True)
    args = parser.parse_args()
    source = args.source.resolve(strict=True)
    output = args.output.resolve(strict=True)
    mapping = args.local_mapping.resolve()
    if mapping.is_relative_to(output):
        parser.error("Keep the mapping file outside the output folder.")
    # Check the hospital-only mapping is writable before starting the conversion.
    with mapping.open("a", encoding="utf-8") as record:
        case, dest = convert(source, output)
        try:
            record.write(json.dumps({"case": case, "source": str(source)}) + "\n")
            record.flush()
            os.fsync(record.fileno())
        except OSError:
            dest.unlink(missing_ok=True)
            raise
    print(dest.name)
    print("Review pixels for embedded text and obtain approval before release.")


if __name__ == "__main__":
    main()
