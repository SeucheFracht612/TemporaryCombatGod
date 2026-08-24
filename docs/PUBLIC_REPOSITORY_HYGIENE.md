# Public repository hygiene

CombatGod must not redistribute Songs of Conquest binaries, decompiled source,
extracted game assets, local reverse-engineering output, or generated build products.
`scripts/check-public-hygiene.py` is a fail-closed release preflight for common
accidental leaks. It complements licensing review; it cannot establish who owns an
otherwise ordinary image or text passage.

## Inspected scopes

The JSON report uses schema `soc-public-repository-hygiene/3` and verifies two
independent scopes:

- `current_tree`: every tracked path plus every non-ignored untracked path, and every
  blob currently staged in the Git index. This catches a release candidate both
  before `git add --all` and after staging, even if a staged payload differs from the
  working-tree copy. Intentionally ignored local game installations,
  reverse-engineering reports, virtual environments, and build output remain outside
  the candidate unless they have already become tracked or staged.
- `reachable_history`: every named Git object reachable from every local ref, not
  only the current branch or index. Deleting an accidentally committed payload does
  not make this check pass; the reachable history must be cleaned before publishing.

For each scope the report records path count, inspected content-source/blob count, and
bytes read. A clean tracked file is intentionally inspected once from the working tree
and once from the index; the two copies need not be identical.
Every violation has stable `scope`, `path`, `object_id`, `rule`, and `reason` fields.
`object_id` is `null` for working-tree files and the Git object ID for a historical
blob. Inspection errors never include blob contents or raw exception text.

## Path and content policy

The path gate rejects game/decompilation directories, bridge/build caches, compiled
artifact suffixes, packages, and archives. The content gate is independent of the
filename and rejects leading signatures for:

- PE/DOS and .NET assemblies, ELF, Mach-O, Java classes, WebAssembly, native
  libraries, debug databases, and dynamic-loader caches;
- Unity asset bundles;
- ZIP-derived packages and common archive/compression formats including 7-Zip, RAR,
  gzip, bzip2, xz, Cabinet, and tar; and
- unrecognized non-Unicode, control-heavy, or NUL-heavy payloads.

Public source/text should be UTF-8. BOM-marked UTF-8, UTF-16, and UTF-32 text is also
accepted. Small directly renderable assets are accepted only when their extension and
leading magic agree: PNG, JPEG, GIF, WebP, BMP, ICO/CUR, WOFF/WOFF2, TTF/OTF, and PDF.
Executable, Unity, and archive signatures are checked first, so an asset suffix cannot
permit one of those payloads. An accepted asset format is not proof that its content is
redistributable; contributors must still provide only project-owned or appropriately
licensed material.

## Resource bounds

The gate classifies complete blobs up to 8 MiB, while executable/archive signature
matching is confined to a 64 KiB header window. It refuses larger individual blobs
without reading their content and caps total bytes read per scope at 256 MiB. Git
history is queried for object type and size before any blob payload is requested. The
gate also caps current candidate paths and reachable named objects. The current-tree
byte cap covers working-tree and staged data together. The exact active bounds are
repeated in the report's `limits` object.

An individual oversized blob is a structured `oversized_blob` policy violation.
Exceeding a scope-wide enumeration or byte budget is an inspection error. Both outcomes
fail the gate; resource pressure never degrades it to a path-only check.

Recognized binary assets are deliberately limited to small, non-container formats.
If CombatGod later needs a larger or different original asset, update the explicit
policy, documentation, and regression tests in the same reviewed change instead of
adding a broad binary exception.

## Running the gate

Run from any directory:

```bash
python3 scripts/check-public-hygiene.py
```

The command writes only its machine-readable JSON report, returns zero only when both
scopes completed and verified, and returns nonzero for violations or inspection errors.
CI checks out full history (`fetch-depth: 0`) so the reachable-history result is
meaningful. A shallow clone can only verify the objects it possesses and is not adequate
release evidence.
