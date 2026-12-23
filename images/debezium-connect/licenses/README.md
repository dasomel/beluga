# Licence texts and source manifest (beluga-debezium-connect)

This directory is in the image at `/usr/share/licenses/beluga/`. It concerns the Alpine packages only.

- `spdx/`: the generic text of every SPDX licence identifier and exception named in the image's apk database, from
  SPDX [license-list-data](https://github.com/spdx/license-list-data) v3.29.0, commit
  `31ba1a50e5397e00a304dbadc76531740e89ee48`. `SHA256SUMS` lists their checksums.
- `SOURCES.tsv`: for each package its version, licence expression, origin, `aports` commit, the APKBUILD at that commit
  and where its source files were found. Patches and local files are in the linked `aports` directory.

## What the generic texts do not give

- **Public domain:** `encodings` ("Public Domain") and `tzdata` ("Public-Domain") have no SPDX identifier or text.
  The apk database records only that label; no licence text is supplied for them here.
- **Copyright lines:** the SPDX texts are templates. They do not carry each project's own copyright lines, which MIT,
  BSD and similar licences ask to keep. Those lines are in the upstream sources; they are not collected here.

## Sources

The URLs are third-party locations that Beluga does not control; they can change or disappear. They are not a written
source offer, Beluga ships and mirrors no source code, and this is not legal advice. Whether such pointers meet the
GPL or LGPL conditions has not been assessed.

Regenerate with `scripts/generate_image_source_manifests.py`.
