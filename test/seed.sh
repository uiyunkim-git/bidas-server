#!/bin/sh
# Fills the test stack with buckets and folders shaped like the live ones, so
# the screens and the permission tests run against realistic paths. Tiny files
# only: this is about structure, not volume.
set -eu
cd "$(dirname "$0")/.."
. ./test/.env.test

docker run --rm --network "${COMPOSE_NET:-bidas-test_bidas}" \
    -e U="$MINIO_ROOT_USER" -e P="$MINIO_ROOT_PASSWORD" \
    --entrypoint /bin/sh "${MINIO_IMAGE:-minio/minio:latest}" -c '
set -eu
mc alias set t http://minio:9000 "$U" "$P" >/dev/null
echo "sample" > /tmp/s.dat

add() {   # add <bucket> <folder>...
  b=$1; shift
  mc mb --ignore-existing "t/$b" >/dev/null
  for f in "$@"; do
    mc cp -q /tmp/s.dat "t/$b/$f/sample_001.fastq.gz" >/dev/null
    mc cp -q /tmp/s.dat "t/$b/$f/sample_002.fastq.gz" >/dev/null
    mc cp -q /tmp/s.dat "t/$b/$f/batch2/sample_003.fastq.gz" >/dev/null
    mc cp -q /tmp/s.dat "t/$b/$f/MANIFEST.md" >/dev/null
  done
}

add neuropathology-consortium Cerebellum Cingulate_Cortex Hippocampus \
    Orbitofrontal_Cortex Prefrontal_Cortex Whole_Genome_Sequencing
add array-collection Caudate_Nucleus Choroid_Plexus Cingulate_Cortex \
    Hippocampus Midbrain-snRNAseq Nucleus_Accumbens Prefrontal_Cortex \
    Prefrontal_Cortex_Exome_Sequencing STG
add depression-collection Cingulate_Cortex Prefrontal_Cortex
add new-collection Choroid_Plexus Hippocampus Prefrontal_Cortex
add combined-collection Liver_data
add shared examples reference_scripts demographics

echo "--- buckets ---"
mc ls t
'
