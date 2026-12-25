#!/usr/bin/env bash
# Install the pinned tools: Python ones into <directory>, knip beside this file.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
into=${1:?usage: install.sh <directory>}

uv venv --quiet --python 3.14 "$into"
VIRTUAL_ENV=$into uv pip install --quiet --require-hashes -r "$here/requirements.txt"
npm ci --prefix "$here" --ignore-scripts --no-audit --no-fund --silent

case "$(uname -s)-$(uname -m)" in
  Linux-x86_64) platform=linux_amd64 ;;
  Linux-aarch64 | Linux-arm64) platform=linux_arm64 ;;
  Darwin-arm64) platform=darwin_arm64 ;;
  *) echo "no pinned tflint for $(uname -s) $(uname -m)" >&2; exit 1 ;;
esac
archive=tflint_$platform.zip
curl --fail --silent --show-error --location --retry 3 --output "$into/$archive" \
  "https://github.com/terraform-linters/tflint/releases/download/v0.66.0/$archive"
expected=$(awk -v name="$archive" '$2 == name { print $1 }' "$here/tflint.sha256")
actual=$(python3 -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' "$into/$archive")
if [[ -z $expected || $actual != "$expected" ]]; then
  echo "tflint archive does not match its pinned hash" >&2
  exit 1
fi
python3 -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extract("tflint", sys.argv[2])' "$into/$archive" "$into/bin"
chmod +x "$into/bin/tflint"
