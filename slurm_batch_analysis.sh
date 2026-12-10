#!/bin/bash
# ==============================================================================
# Slurm Job Script: High-Throughput WSI Batch Analysis on CCuB / MesoBFC
# M2 Health AI - Project 2: Histological Whole-Slide Image Analysis
# ==============================================================================
#
# Resource allocation:
#SBATCH --job-name=wsi_batch
#SBATCH --output=logs/slurm_%j.out
#SBATCH --error=logs/slurm_%j.err
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=16G
#SBATCH --time=02:00:00
#SBATCH --partition=batch

set -euo pipefail

# Print runtime information
echo "=== Slurm Job: ${SLURM_JOB_NAME} (ID: ${SLURM_JOB_ID}) ==="
echo "Node: $(hostname)"
echo "Date: $(date -u '+%Y-%m-%d %H:%M:%S UTC')"
echo "Allocated CPUs: ${SLURM_CPUS_PER_TASK}"
echo "Allocated Memory: ${SLURM_MEM_PER_NODE:-16G}"

# Create logs and output directories
mkdir -p logs data/batch_results

# Define directories and inputs
SLIDE_INPUT="${1:-samples/CMU-1-Pyramid.tif}"
OUTPUT_DIR="${2:-data/batch_results}"
CONTAINER_SIF="wsi-workbench.sif"

export OMP_NUM_THREADS="${SLURM_CPUS_PER_TASK}"
export OPENBLAS_NUM_THREADS="${SLURM_CPUS_PER_TASK}"
export MKL_NUM_THREADS="${SLURM_CPUS_PER_TASK}"

# 1. Run using Apptainer / Singularity if SIF container is built
if command -v apptainer &> /dev/null && [ -f "${CONTAINER_SIF}" ]; then
    echo "Running batch analysis via Apptainer (${CONTAINER_SIF})..."
    apptainer run --app batch \
        --bind "$(dirname "$(realpath "${SLIDE_INPUT}")"):$(dirname "$(realpath "${SLIDE_INPUT}")"):ro" \
        --bind "${OUTPUT_DIR}:/data/batch_results" \
        "${CONTAINER_SIF}" \
        "$(realpath "${SLIDE_INPUT}")" \
        --output "/data/batch_results" \
        --max-tiles 250 --workers "${SLURM_CPUS_PER_TASK}"

elif command -v singularity &> /dev/null && [ -f "${CONTAINER_SIF}" ]; then
    echo "Running batch analysis via Singularity (${CONTAINER_SIF})..."
    singularity run --app batch \
        --bind "$(dirname "$(realpath "${SLIDE_INPUT}")"):$(dirname "$(realpath "${SLIDE_INPUT}")"):ro" \
        --bind "${OUTPUT_DIR}:/data/batch_results" \
        "${CONTAINER_SIF}" \
        "$(realpath "${SLIDE_INPUT}")" \
        --output "/data/batch_results" \
        --max-tiles 250 --workers "${SLURM_CPUS_PER_TASK}"

# 2. Fallback to direct Python if running directly on the compute node
elif command -v python3 &> /dev/null; then
    echo "Running batch analysis via Python 3 directly on compute node..."
    python3 batch_analysis.py "${SLIDE_INPUT}" --output "${OUTPUT_DIR}" --max-tiles 250 --workers "${SLURM_CPUS_PER_TASK}"

else
    echo "ERROR: Neither Apptainer/Singularity nor Python 3 found on compute node." >&2
    exit 1
fi

echo "=== Job Completed Successfully ==="
echo "End date: $(date -u '+%Y-%m-%d %H:%M:%S UTC')"
