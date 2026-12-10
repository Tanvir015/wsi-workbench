# WSI Workbench — container image (cloud demo, hospital server or HPC base image)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=7860 \
    WSI_MAX_BYTES=536870912

WORKDIR /app
COPY requirements.txt .
# openslide-bin ships the OpenSlide C library as a wheel, so no system packages are needed.
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --uid 1000 --create-home workbench \
    && mkdir -p /data/public /sources \
    && chown -R 1000:1000 /data

COPY --chown=1000:1000 . .

# A larger public Aperio slide (15 374 × 17 497 px, CC0) for the online demonstration.
ADD --chown=1000:1000 https://openslide.cs.cmu.edu/download/openslide-testdata/Aperio/JP2K-33003-1.svs /data/public/JP2K-33003-1.svs

USER 1000
# Pre-compute batch results so the "Batch analysis" page has content on first start.
RUN python batch_analysis.py samples --output /data/batch_results --workers 2 \
    && python batch_analysis.py /data/public --output /data/batch_results --workers 1

EXPOSE 7860
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request,os;urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/api/config')" || exit 1
CMD ["python", "app.py", "--server-mode", "--listen", "0.0.0.0", "--no-browser", "--db", "/data/workbench.sqlite3"]
