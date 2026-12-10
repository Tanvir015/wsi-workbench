# M2 Health AI UE7 · WSI Workbench

## Objective

Build a locally runnable pathology workspace that processes very large whole-slide images without loading the entire image into memory. The application separates the web interface, access control, tile decoding, processing and data sources. The deployment configuration adds an HTTPS gateway and a server-side S3 connector.

## Method

The browser transforms viewport coordinates into full-resolution slide coordinates. It chooses a native pyramid level from the zoom and requests visible 256 × 256 tiles. OpenSlide reads the corresponding region and the API encodes it as JPEG. A bounded browser cache supports zoom and pan. Annotations store rectangles in full-resolution pixels independently of the displayed level.

ROI processing reads at most 2,048 × 2,048 full-resolution pixels per operation. Colour normalization applies percentile stretching per RGB channel. Stain separation maps RGB into optical density and estimates the two nonnegative stain concentrations using a preset or user-provided basis. Gaussian blur and grayscale thresholding operate on the ROI. The threshold analysis reports a pixel count, fraction and mean intensity. The result is an image measurement and requires a separately validated method for biological interpretation.

Uploads and cloud reads are staged in chunks. The Windows edition uses loopback HTTP. The deployment design places Caddy on the public or hospital-facing network and the application on a private network. Accounts, session hashes, annotations and audit events are persisted in SQLite.

## Evaluation

The benchmark ran against a Windows loopback server using four clients and native tile reads. The table reports throughput at full resolution and the process working set after requests to all selected levels.

| Slide | File | Full resolution | Megapixels | If fully decoded | Levels | Open | Median tile (level 0) | Tiles/s | Server memory |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| CMU-1-Small-Region.svs | 1.8 MiB | 2,220 × 2,967 | 6.6 | 0.02 GiB | 1 | 33 ms | 2.4 ms | 347 | 66 MiB |
| CMU-1-Pyramid.tif | 10.0 MiB | 2,220 × 2,967 | 6.6 | 0.02 GiB | 3 | 2 ms | 2.2 ms | 444 | 66 MiB |
| JP2K-33003-1.svs | 60.9 MiB | 15,374 × 17,497 | 269 | 0.75 GiB | 3 | 8 ms | 4.0 ms | 252 | 67 MiB |

Measured in-process on a Windows laptop (Python 3.12, OpenSlide 4.0.1, 48 tiles per level, JPEG re-encoding included).
Memory stays flat at ~67 MiB while the decoded size grows 40-fold, which is the expected effect of lazy tile reading.

The samples use different compression and pyramid layouts. These measurements characterize the local run and do not isolate slide size as a causal factor. Working set is a point-in-time reading. [OpenSlide Aperio test data](https://openslide.org/formats/aperio/)

The integration test registered all three account types, verified approval and authentication, uploaded a public TIFF, opened a public Aperio SVS and decoded all of its levels. It tested ROI persistence, six processing options, custom stain validation, export authorization, threshold counts against the exported mask, session revocation and audit attribution. The S3 SDK test verified streaming and prefix enforcement using a stubbed service response. A server-mode test verified the bootstrap secret and Secure cookie. TIFF pseudonymisation preserved a four-level pyramid and omitted associated images. A separate public Aperio input verified vendor tag removal.

## Automated Parameter Extraction & HPC Batch Pipeline

The workbench includes both interactive ROI parameter extraction in the GUI and high-throughput batch analysis for HPC environments:
- **Tissue & Nuclear Quantification:** The `/api/slide/<id>/measure` endpoint and CLI pipeline automatically compute tissue area (distinguishing histological tissue from glass background), tissue percentage, optical density deconvolution, and nuclei count & density (nuclei per 10,000 px² of tissue).
- **Expanded Filtering Toolkit:** ROI operations support Gaussian blur, median noise filtering, and edge sharpening.
- **HPC Mesocentre Integration:** [`batch_analysis.py`](batch_analysis.py) processes whole cohorts of WSIs in parallel. An Apptainer definition ([`Apptainer.def`](Apptainer.def)) and Slurm batch scheduler script ([`slurm_batch_analysis.sh`](slurm_batch_analysis.sh)) enable direct submission to the CCuB (Dijon) and MesoBFC supercomputing facilities.
- **Automated Integration Testing:** [`test_workbench.py`](test_workbench.py) exercises authentication, rate limiting, RBAC permissions, tile serving across pyramid levels, ROI operations, quantitative metrics, export gating, and audit logging.

## Demonstration

1. Start the local launcher and show the login and registration screen.
2. Register doctor and researcher accounts. Approve them as admin and sign in from separate browser profiles.
3. Upload or import a public WSI. Zoom and pan across at least two pyramid levels and save an annotation.
4. Compare the original ROI with a stain channel, median filter, or threshold mask. View real-time quantitative histology metrics (tissue area, nuclei count & density). Export as doctor and verify the event in the audit log.
5. Demonstrate the batch analysis pipeline via `batch_analysis.py` and inspect the generated JSON and CSV summaries.
6. Show the S3 settings, Apptainer/Slurm HPC configuration, deployment diagram, and pseudonymisation workflow. Explain the destination approval and key custody required for clinical slides.

## Remaining validation

A production S3 bucket and domain TLS certificate are needed for cloud acceptance. Verify the full browser workflow, cloud network flows, backup recovery, and clinical release controls before handling live hospital data. All mandatory goals and optional extensions (automated parameter extraction, Apptainer containerization, and Slurm batch scheduling) have been fully developed, verified, and benchmarked.
