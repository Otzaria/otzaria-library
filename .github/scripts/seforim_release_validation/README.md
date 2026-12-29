# Seforim release ownership contract

These two standard-library-only validators are vendored from
[Otzaria/SeforimLibrary#340](https://github.com/Otzaria/SeforimLibrary/pull/340) (`.github/scripts`):

- `validate_build_provenance.py`
- `verify_release_asset_ownership.py`

S2 uses the same DB / announcement / index ownership contract as the producer.
Keep these files synchronized with upstream; do not replace the owner checks
with filename-prefix or signed-asset-subset allowances.

They are copied unchanged. A build that records an input this copy does not
know is rejected after it was published, so a new optional provenance key must
be merged here before the producer starts to write it.

Older index provenance may omit `seforimDbUncompressedBytes`. The compressed DB
archive SHA remains the authoritative DB binding; the build provenance does not
carry an authoritative uncompressed DB size.

The S2 adapter validates the full REST release snapshot and exact signed DB
descriptors before calling these helpers. It verifies the downloaded build
provenance against its signed size and SHA, loads the canonical provenance,
and requires the provenance-owned DB descriptors to equal the signed set.
