# Seforim release ownership contract

These two standard-library-only validators are vendored from
[Otzaria/SeforimLibrary at 6f330cad85398c14e7e2c55ea8c8a1e35392e0f2](https://github.com/Otzaria/SeforimLibrary/tree/6f330cad85398c14e7e2c55ea8c8a1e35392e0f2/.github/scripts):

- `validate_build_provenance.py`
- `verify_release_asset_ownership.py`

S2 uses the same DB / announcement / index ownership contract as the producer.
Keep these files synchronized with upstream; do not replace the owner checks
with filename-prefix or signed-asset-subset allowances.

The only compatibility change from that revision is accepting the optional
index provenance field `seforimDbUncompressedBytes` when it is a positive
integer (excluding booleans). Older index provenance may omit it. The
compressed DB archive SHA remains the authoritative DB binding; the build
provenance does not carry an authoritative uncompressed DB size.

The S2 adapter validates the full REST release snapshot and exact signed DB
descriptors before calling these helpers. It verifies the downloaded build
provenance against its signed size and SHA, loads the canonical provenance,
and requires the provenance-owned DB descriptors to equal the signed set.
