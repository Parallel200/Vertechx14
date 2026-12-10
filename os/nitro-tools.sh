#!/bin/sh
# Download Amazon's NitroTPM tools into os/nitro/ and check them before use.
set -eu
cd "$(dirname "$0")"
sha256=3c74717237353520653fa9fbbd0c88ca843e388ebec8c6881c939f8162f6bd31
mkdir -p nitro
curl -fsS -o nitro/tools.rpm \
  "https://cdn.amazonlinux.com/al2023/blobstore/$sha256/aws-nitro-tpm-tools-2.0.0-1.amzn2023.x86_64.rpm"
echo "$sha256  nitro/tools.rpm" | sha256sum --check --quiet
rpm2cpio nitro/tools.rpm | (cd nitro && cpio -idm --quiet "./usr/bin/*")
