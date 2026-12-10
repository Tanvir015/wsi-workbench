# WSI Workbench

Secure, cloud-ready management and automatic analysis of histological whole-slide images (WSIs).
M2 Health AI — Transversal project 2 (UE7).

Whole-slide images are often larger than 1 GB. The workbench never loads them whole: the browser
asks only for the 256 × 256 px tiles visible at the current zoom, read lazily from the slide's native
multi-resolution pyramid with **OpenSlide**. A 269-megapixel slide (0.75 GiB uncompressed) opens in
under 10 ms with ~67 MiB of server memory.

| | |
|---|---|
| **Viewer** | pyramidal tiled viewing, zoom (wheel, buttons, keyboard), pan, minimap, scale bar in µm, magnification readout |
| **Annotate** | rectangular regions of interest, labels, delete, GeoJSON export (QuPath-compatible) |
| **Process** | colour normalisation, stain separation (H&E, H-DAB, custom OD vectors), Gaussian / median / sharpen, threshold, tissue mask, nuclei outlines — shown side by side or drawn on the slide |
| **Analyse** (optional goal) | tissue area & fraction, nuclei count / density / mean area, stain-2 (eosin, collagen, DAB) fraction, fibre orientation & coherence, plug-in measurements |
| **Batch / HPC** (optional goal) | `batch_analysis.py` (parallel), Apptainer container, Slurm job script for CCuB / MesoBFC |
| **Security** | accounts with approval, roles (administrator / clinician / researcher), audit log + CSV export, CSRF & CSP, rate limits, pseudonymisation with review, AES-256-GCM encrypted backups, CI dependency + code + container scanning |

## Run it in VS Code (Windows)

1. Open the folder `WSI-Workbench` in VS Code (`File → Open Folder…`).
2. First time only, in the VS Code terminal:
   ```powershell
   py -3.12 -m venv .venv
   .venv\Scripts\python -m pip install -r requirements.txt
   ```
3. Press **F5** (or *Run and Debug → Run WSI Workbench*). Open <http://127.0.0.1:8765>.
4. Sign in with `admin` and the password from your local `.env` file (`WSI_ADMIN_PASSWORD=…`).
   With `WSI_DEMO=1` the accounts `doctor.demo` and `researcher.demo` are also created (password shown on the sign-in page).

Without VS Code: double-click `Start-Workbench.cmd`. Stop the server with `Ctrl+C`.

Other launch configurations: **Run automated tests**, **Batch analysis**.

## Adding slides

* **Upload** a file from the left sidebar (SVS, TIFF, NDPI, SCN, BIF…).
* Copy slides into `data/public/` — they are registered automatically at start-up.
* Administrators can register a server path or an S3 object (Administration → Import sources).

### The course dataset (Leica GT450 DICOM)

The slide supplied for the course is one DICOM instance (`image-nrkL5Yfr.dcm`, 163 825 × 53 638
pixels, 40×, 0.264 µm/pixel) that holds **only the full-resolution level**. Showing it zoomed out
would mean decoding the whole 8.8-gigapixel image, so it is converted once into a pyramidal TIFF:

```powershell
.venv\Scripts\python prepare_slide.py "C:\path\to\image-nrkL5Yfr.dcm" --output data\dataset\course-dataset-GT450-40x.tif
```
(or VS Code → Run and Debug → **Prepare dataset slide**). It takes a few minutes and writes levels
at 1×, 4×, 16×, 64× and 256×. The output holds pixels and pixel size only, no DICOM header.
`data/dataset/` is registered at start-up and is never committed or put in the public demo.

Public test data: [OpenSlide test data](https://openslide.cs.cmu.edu/download/openslide-testdata/),
[CAMELYON16/17](https://camelyon17.grand-challenge.org/), [TCGA via GDC](https://portal.gdc.cancer.gov/).
Never use identifiable patient slides outside the approved hospital environment.

## Batch analysis

```powershell
.venv\Scripts\python batch_analysis.py data\dataset samples data\public --workers 4
```
Writes `<slide>_analysis.json` per slide and `batch_summary.csv` to `data/batch_results`; the
**Batch analysis** page shows them. On the mesocentre:
```bash
apptainer build wsi-workbench.sif Apptainer.def
sbatch slurm_batch_analysis.sh /scratch/pseudonymised /scratch/results
```

## Project layout

| Path | Purpose |
|---|---|
| `app.py` | HTTP server and REST API: auth, roles, tiles, processing, audit |
| `analysis.py` | stain-agnostic quantitative parameters (shared by GUI and batch) |
| `plugins/` | drop-in measurement plug-ins (`texture.py` is an example) |
| `accounts.py`, `storage.py` | password hashing, sessions, rate limits; upload / server / S3 sources |
| `deidentify.py` | pseudonymisation: clean TIFF pyramid, no label/macro/metadata, random case key |
| `backup.py` | AES-256-GCM encrypted database backups and restore |
| `batch_analysis.py`, `Apptainer.def`, `slurm_batch_analysis.sh` | HPC pipeline |
| `benchmark.py` | load time / tile latency / throughput / memory against a running server |
| `static/` | web interface (HTML, CSS, JavaScript — no framework, no CDN) |
| `Dockerfile`, `compose.yaml`, `Caddyfile`, `render.yaml` | container and cloud deployment |
| `SECURITY.md`, `DEPLOYMENT.md`, `REPORT.md` | security & privacy dossier, deployment guide, report |

## API overview

All endpoints except sign-in require a session cookie; writes require the exact `Origin` and the
`X-WSI-Request: 1` header.

| Method & path | Role | Description |
|---|---|---|
| `POST /api/login`, `/api/register`, `/api/logout` | — | session management |
| `GET /api/slides` | all | slides visible to the user |
| `POST /api/slide/{id}/open`, `GET …/info`, `GET …/thumbnail` | all | pyramid levels, metadata, overview |
| `GET /api/slide/{id}/tile/{level}/{col}/{row}` | all | one JPEG tile |
| `GET/POST /api/slide/{id}/annotations`, `POST …/annotations/delete`, `GET …/annotations.geojson` | all | regions of interest |
| `POST /api/slide/{id}/process` | all | processed ROI as PNG |
| `POST /api/slide/{id}/measure` | all | quantitative parameters (JSON) |
| `POST /api/slide/{id}/export` | clinician, admin | audited PNG export |
| `POST /api/slide/{id}/benchmark` | admin | performance measurement |
| `GET/POST /api/users`, `/api/slide-access`, `/api/slide-review`, `GET /api/audit(.csv)` | admin | administration |

## Tests

```powershell
.venv\Scripts\python test_workbench.py -v
```
10 integration tests: registration/approval, role checks, tiles, every processing mode,
quantitative values, annotations, admin-only routes, security headers & CSRF & input validation,
pseudonymisation (label/macro/metadata removed), encrypted backup round-trip.
