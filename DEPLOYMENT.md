# Deployment and data sources

## Free public demonstration (public data only)

The same `Dockerfile` runs on free container hosts. The image downloads one public CC0 Aperio slide and pre-computes batch results.
The app reads its public HTTPS origin from `WSI_PUBLIC_ORIGIN`, `RENDER_EXTERNAL_URL` (Render) or `SPACE_HOST` (Hugging Face).

* **Render** — New → Blueprint → select the GitHub repository; `render.yaml` creates a free Docker web service with demo accounts
  and a generated admin password (visible in the service's Environment tab). Free instances sleep after 15 min idle (first request ~1 min).
* **Hugging Face Spaces** — create a Space with SDK *Docker*, push this repository to it, and add the secrets
  `WSI_ADMIN_PASSWORD` and `WSI_DEMO=1`. Port 7860 is the default.

The free hosts are **not** HDS-certified and the file system is temporary: use only public or synthetic slides there.


## Windows and S3

The Windows launcher uses loopback HTTP. Set these variables in the PowerShell window used to start the launcher:

```powershell
$env:WSI_S3_BUCKET = 'your-approved-bucket'
$env:WSI_S3_PREFIX = 'public/slides'
$env:AWS_DEFAULT_REGION = 'eu-west-3'
$env:AWS_PROFILE = 'wsi-readonly'
.\Start-Workbench.cmd
```

Configure that profile using your organisation's AWS credential process. A named profile, temporary credentials, or a workload identity can be supplied through the AWS SDK credential chain. For a compatible provider set `WSI_S3_ENDPOINT` to its HTTPS origin and supply the corresponding credentials. The browser receives only a flag indicating that a source is configured. The admin enters an object key such as `public/slides/sample.svs`. The application copies the object to its managed slide directory.

## Linux cloud installation with TLS

1. Prepare a Linux host with Docker Engine and Compose and a DNS record for the gateway. For the public-certificate configuration supplied, TCP 443 must reach Caddy for HTTPS and ACME TLS validation. For an internal network, have the infrastructure team configure Caddy with approved internal certificates and private DNS.
2. Copy `deployment.env.example` to `.env` and set your hostname and directories. Use an encrypted host volume for `WSI_DATA_DIR` and the read-only `WSI_SOURCE_DIR`. Give UID 10001 write access to `WSI_DATA_DIR` and read access to the source directory. Caddy's persistent volumes hold certificate and configuration material and belong on the encrypted host as well.
3. Create a restricted `secrets` directory in the project. Put the initial admin password in `secrets/bootstrap-admin.txt`. Create `secrets/aws-credentials` using the AWS shared credential file format for a narrowly scoped service identity. Leave this file empty when S3 is disabled. On Linux, ensure the container's UID 10001 can read the two secret files while other users cannot. Use your secret manager to materialize or mount them. The bootstrap secret is read only when the first admin is created.
4. Set `WSI_S3_BUCKET`, `WSI_S3_PREFIX` and `AWS_REGION` in `.env` if using S3. For KMS-encrypted objects, grant the service identity decrypt rights on the corresponding key with the platform team's conditions. Keep the bucket private and configure its encryption and transport policy in the provider.
5. Run `docker compose config`, then `docker compose up -d --build`. Check `docker compose logs app gateway` and open `https://<your-domain>/`. Only Caddy publishes a host port. The backend requires the configured origin and sets Secure session cookies in this deployment mode.
6. Verify registration, approval, upload and audit from a client. Test trusted TLS, backups and restoration, disk limits and credential rotation in the actual environment. Keep the source mount read-only and restrict ingress to the approved network.

Sample IAM permission for the read-only object source. Adapt the resources to the provider and workspace. This permission only allows fetching objects from the configured prefix.

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": "s3:GetObject",
    "Resource": "arn:aws:s3:::your-approved-bucket/public/slides/*"
  }]
}
```

## HPC Deployment on Regional Mesocentre (CCuB Dijon / MesoBFC)

For heavy batch analysis and cohort-scale feature extraction across hundreds of whole-slide images, the project provides containerized pipeline support using **Apptainer / Singularity** and the **Slurm** job scheduler.

### 1. Building the Apptainer Container Image (SIF)
On a machine with Apptainer installed (or build server):
```bash
apptainer build wsi-workbench.sif Apptainer.def
```

### 2. Submitting a Batch Analysis Job with Slurm
The repository includes [`slurm_batch_analysis.sh`](slurm_batch_analysis.sh) configured for cluster execution:
```bash
sbatch slurm_batch_analysis.sh /path/to/pseudonymized_slides /path/to/output_results
```
This job:
- Requests dedicated compute cores and memory allocation (`#SBATCH --cpus-per-task=8 --mem=16G`).
- Mounts slide directories into the unprivileged Apptainer container.
- Executes [`batch_analysis.py`](batch_analysis.py) to extract tissue area, nuclei count, and density metrics across all slides in parallel.
- Generates per-slide JSON reports and a consolidated `batch_summary.csv`.

### 3. Comparison of Compute & Hosting Platforms

| Criteria | CHU Datacentre (Hospital) | Regional Mesocentre (CCuB / MesoBFC) | Commercial HDS Cloud (e.g. AWS / OVH) |
|---|---|---|---|
| **Security & Privacy** | Maximum: clinical boundary, air-gapped options, internal auth | Medium-High: multi-tenant academic, isolated Slurm jobs | High: automated compliance, KMS, IAM role policies |
| **Compliance** | Native HDS compliance (Activities 1–6) | Non-HDS: requires pseudonymized data only | Certified HDS provider, requires contract & DPO sign-off |
| **Compute Power** | Limited GPU/HPC nodes, prioritized for PACS | Very High: CPU/GPU cluster, distributed storage, Slurm | High: elastic on-demand scaling, pay-as-you-go |
| **Cost** | Fixed operational cost (internal hospital budget) | Free or subsidized for academic research projects | Variable recurring operational expense (OpEx) |
| **Optimal Use Case** | Master store, clinical viewing, diagnosis, re-identification | Heavy batch analysis, cohort screening, model training | Web GUI hosting, cross-institutional collaborations |

## Backup and workload

Use one application instance with its own persistent data directory. Back up SQLite using a consistent SQLite backup or with the service stopped. Back up the managed slide files and record the read-only source mounts separately. Keep backups encrypted and verify a restoration before clinical review.

The app limits two simultaneous transfers and validates the object size before copying. Size and host disk quotas must fit the intended cohort. A cancelled or invalid transfer is removed during ordinary error handling. After a host crash, reconcile unregistered files in the managed slides directory during maintenance. Place external network filtering, monitoring and rate limits on the gateway where appropriate. The supplied S3 integration is for single-file objects. Keep multi-file slide sets on the read-only mount.

## Verification status

The Windows launcher and local HTTP backend were exercised. The package includes deployment configuration for a provisioned cloud host. Running this configuration with a public domain, real certificate, provider credentials and approved storage requires those resources. Deployment does not confer HDS certification.
