"""Measure local HTTP latency, tile throughput and optional server working set."""
import argparse
import json
import os
import statistics
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--slide", default="demo")
    parser.add_argument("--pid", type=int, help="Optional Windows server PID for working-set samples")
    args = parser.parse_args()
    password = os.getenv("WSI_ADMIN_PASSWORD")
    if not password:
        from getpass import getpass
        password = getpass("Admin password: ")
    origin = f"http://127.0.0.1:{args.port}"
    headers = {"Origin": origin, "X-WSI-Request": "1", "Content-Type": "application/json"}
    login = Request(origin + "/api/login",
                    json.dumps({"username": "admin", "password": password}).encode(), headers)
    try:
        with urlopen(login, timeout=15) as response:
            headers["Cookie"] = response.headers["Set-Cookie"].split(";", 1)[0]
    except Exception as exc:
        print(f"Error connecting or authenticating with {origin}: {exc}")
        return

    def call(path, data=None):
        request = Request(origin + "/api/slide/" + args.slide + "/" + path, data, headers)
        with urlopen(request, timeout=60) as response:
            return response.read()

    def memory():
        if args.pid is None:
            return None
        try:
            if os.name == "nt":
                sample = subprocess.check_output([
                    "powershell.exe", "-NoProfile", "-Command",
                    f"(Get-Process -Id {args.pid}).WorkingSet64",
                ], text=True)
                return round(int(sample.strip()) / 1024**2, 1)
            else:
                with open(f"/proc/{args.pid}/status") as f:
                    for line in f:
                        if line.startswith("VmRSS:"):
                            return round(int(line.split()[1]) / 1024, 1)
        except Exception:
            return None
        return None

    start = time.perf_counter()
    slide = json.loads(call("open", b"{}"))
    result = {"slide": args.slide, "open_ms": round(1000*(time.perf_counter()-start), 1),
              "working_set_before_mib": memory(), "levels": []}
    size = slide["tile"]
    indices = sorted({0, len(slide["levels"])//2, len(slide["levels"])-1})
    for level in indices:
        width, height, _ = slide["levels"][level]
        cols, rows = (width+size-1)//size, (height+size-1)//size
        tiles = [(x, y) for y in range(min(4, rows)) for x in range(min(8, cols))]
        tiles *= max(1, 32//len(tiles))

        def measure(tile):
            x, y = tile
            start = time.perf_counter()
            data = call(f"tile/{level}/{x}/{y}")
            return time.perf_counter()-start, len(data)

        start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=4) as pool:
            samples = list(pool.map(measure, tiles))
        elapsed = time.perf_counter()-start
        result["levels"].append({
            "level": level, "dimensions": [width, height], "tiles": len(samples),
            "median_ms": round(1000*statistics.median(t for t, _ in samples), 1),
            "tiles_per_sec": round(len(samples)/elapsed, 1),
            "jpeg_bytes": sum(n for _, n in samples),
        })
    result["working_set_after_mib"] = memory()
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
