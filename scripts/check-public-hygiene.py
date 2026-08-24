#!/usr/bin/env python3
"""Fail closed when a public tree or its reachable history contains game material."""

from __future__ import annotations

import argparse
import codecs
import json
import os
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping


REPORT_SCHEMA = "soc-public-repository-hygiene/3"

# These bounds make the release gate safe to run on an accidentally hostile
# repository. Files above the per-blob limit are themselves a policy violation;
# exceeding a scope-wide inspection limit is an inspection error and therefore
# also fails closed.
MAGIC_PREFIX_BYTES = 64 * 1024
MAX_PUBLIC_BLOB_BYTES = 8 * 1024 * 1024
MAX_SCOPE_CONTENT_BYTES = 256 * 1024 * 1024
MAX_CURRENT_PATHS = 100_000
MAX_HISTORY_NAMED_OBJECTS = 200_000

FORBIDDEN_SUFFIXES = frozenset(
    {
        ".dll",
        ".pdb",
        ".mdb",
        ".exe",
        ".so",
        ".dylib",
        ".bundle",
        ".assets",
        ".pyc",
        ".pyo",
        ".class",
        ".wasm",
        ".o",
        ".obj",
        ".a",
        ".lib",
        ".jar",
        ".war",
        ".ear",
        ".apk",
        ".aar",
        ".zip",
        ".7z",
        ".rar",
        ".tar",
        ".gz",
        ".bz2",
        ".xz",
        ".nupkg",
        ".whl",
    }
)
FORBIDDEN_PARTS = frozenset(
    {
        "reverse",
        "decompiled",
        "decompilation",
        "SongsOfConquest_Data",
        "Songs of Conquest",
        "BepInEx",
    }
)
_FORBIDDEN_PARTS_CASEFOLDED = frozenset(part.casefold() for part in FORBIDDEN_PARTS)
FORBIDDEN_BUILD_PARTS = frozenset({"build", "dist", "__pycache__", ".pytest_cache"})
FORBIDDEN_BRIDGE_BUILD_PARTS = frozenset({"bin", "obj"})


@dataclass(frozen=True, slots=True)
class HistoricalNamedObject:
    object_id: bytes
    path: PurePosixPath


@dataclass(frozen=True, slots=True)
class CurrentIndexEntry:
    object_id: bytes
    path: PurePosixPath
    mode: bytes
    stage: int


@dataclass(frozen=True, slots=True)
class GitObjectMetadata:
    object_type: str
    size: int


@dataclass(frozen=True, slots=True)
class ContentFinding:
    rule: str
    reason: str


@dataclass(frozen=True, slots=True)
class ContentInspection:
    violations: tuple[dict[str, Any], ...]
    blob_count: int
    bytes_read: int


@dataclass(frozen=True, slots=True)
class InspectionFailure(RuntimeError):
    scope: str
    public_reason: str


def _run_git(
    root: Path,
    args: list[str],
    *,
    scope: str,
    input_data: bytes | None = None,
) -> bytes:
    try:
        completed = subprocess.run(
            ["git", "-c", "core.quotePath=true", "-C", str(root), *args],
            check=False,
            input=input_data,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as exc:
        raise InspectionFailure(scope, "git could not be executed") from exc
    if completed.returncode != 0:
        raise InspectionFailure(
            scope,
            f"git inspection failed with exit status {completed.returncode}",
        )
    return completed.stdout


def _require_repository(root: Path) -> None:
    output = _run_git(
        root,
        ["rev-parse", "--is-inside-work-tree"],
        scope="repository",
    )
    if output.strip() != b"true":
        raise InspectionFailure("repository", "root is not a git work tree")


def current_candidate_paths(root: Path) -> tuple[PurePosixPath, ...]:
    """Return tracked and non-ignored untracked paths in the working tree.

    A release preflight commonly runs before ``git add``.  Looking only at the
    index would let an ordinary later ``git add --all`` introduce a forbidden
    artifact that the successful preflight never inspected.  Ignored local game,
    reverse-engineering, and build paths stay out of scope unless they are already
    tracked (in which case ``--cached`` still reports them).
    """

    output = _run_git(
        root,
        ["ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        scope="current_tree",
    )
    paths = (
        _checked_relative_path(_decode_path(raw), scope="current_tree")
        for raw in output.split(b"\0")
        if raw
    )
    result = _unique_paths(paths)
    if len(result) > MAX_CURRENT_PATHS:
        raise InspectionFailure(
            "current_tree", "current candidate path count exceeds the inspection limit"
        )
    return result


def current_deleted_paths(root: Path) -> frozenset[PurePosixPath]:
    """Return tracked paths intentionally absent from the working tree."""

    output = _run_git(
        root,
        ["ls-files", "-z", "--deleted"],
        scope="current_tree",
    )
    return frozenset(
        _checked_relative_path(_decode_path(raw), scope="current_tree")
        for raw in output.split(b"\0")
        if raw
    )


def current_index_entries(root: Path) -> tuple[CurrentIndexEntry, ...]:
    """Return every staged Git object, including all unmerged index stages."""

    output = _run_git(
        root,
        ["ls-files", "-z", "--stage"],
        scope="current_tree",
    )
    result: list[CurrentIndexEntry] = []
    for record_number, record in enumerate(output.split(b"\0"), start=1):
        if not record:
            continue
        metadata, separator, raw_path = record.partition(b"\t")
        fields = metadata.split(b" ")
        if not separator or not raw_path or len(fields) != 3:
            raise InspectionFailure(
                "current_tree",
                f"git index output is malformed at record {record_number}",
            )
        mode, object_id, raw_stage = fields
        if (
            len(mode) != 6
            or any(byte not in b"01234567" for byte in mode)
            or not _valid_object_id(object_id)
            or raw_stage not in {b"0", b"1", b"2", b"3"}
        ):
            raise InspectionFailure(
                "current_tree",
                f"git index output is malformed at record {record_number}",
            )
        result.append(
            CurrentIndexEntry(
                object_id=object_id.lower(),
                path=_checked_relative_path(
                    _decode_path(raw_path), scope="current_tree"
                ),
                mode=mode,
                stage=int(raw_stage),
            )
        )
    unique = tuple(
        sorted(
            set(result),
            key=lambda entry: (
                entry.path.as_posix(),
                entry.stage,
                entry.object_id,
            ),
        )
    )
    if len(unique) > MAX_CURRENT_PATHS:
        raise InspectionFailure(
            "current_tree", "current index entry count exceeds the inspection limit"
        )
    return unique


def historical_named_objects(root: Path) -> tuple[HistoricalNamedObject, ...]:
    """Return every named object reachable from any ref.

    Git C-quotes paths containing control or non-ASCII bytes; parsing that
    representation here keeps newline and arbitrary-byte filenames record-safe.
    Object payloads are inspected separately only after their type and size have
    been validated.
    """

    output = _run_git(
        root,
        ["rev-list", "--objects", "--all"],
        scope="reachable_history",
    )
    result: list[HistoricalNamedObject] = []
    for line_number, line in enumerate(output.splitlines(), start=1):
        if not line:
            raise InspectionFailure(
                "reachable_history",
                f"git object path output is malformed at record {line_number}",
            )
        object_id, separator, raw_path = line.partition(b" ")
        if not _valid_object_id(object_id):
            raise InspectionFailure(
                "reachable_history",
                f"git object path output is malformed at record {line_number}",
            )
        if not separator or not raw_path:
            # Commits, tags, and the root tree have no repository-relative name.
            continue
        try:
            decoded = _decode_rev_list_path(raw_path)
            result.append(
                HistoricalNamedObject(
                    object_id=object_id.lower(),
                    path=_checked_relative_path(
                        decoded, scope="reachable_history"
                    ),
                )
            )
        except (UnicodeError, ValueError) as exc:
            raise InspectionFailure(
                "reachable_history",
                f"git object path output is malformed at record {line_number}",
            ) from exc
    unique = tuple(
        sorted(
            set(result),
            key=lambda entry: (entry.path.as_posix(), entry.object_id),
        )
    )
    if len(unique) > MAX_HISTORY_NAMED_OBJECTS:
        raise InspectionFailure(
            "reachable_history",
            "reachable named-object count exceeds the inspection limit",
        )
    return unique


def historical_paths(root: Path) -> tuple[PurePosixPath, ...]:
    """Return every repository path named by a reachable Git object."""

    return _unique_paths(entry.path for entry in historical_named_objects(root))


def _valid_object_id(value: bytes) -> bool:
    return len(value) in {40, 64} and all(
        byte in b"0123456789abcdefABCDEF" for byte in value
    )


def _decode_rev_list_path(value: bytes) -> str:
    if value.startswith(b'"'):
        if len(value) < 2 or not value.endswith(b'"'):
            raise ValueError("unterminated quoted git path")
        value = _unquote_git_bytes(value[1:-1])
    return _decode_path(value)


def _unquote_git_bytes(value: bytes) -> bytes:
    escapes = {
        ord("a"): 7,
        ord("b"): 8,
        ord("t"): 9,
        ord("n"): 10,
        ord("v"): 11,
        ord("f"): 12,
        ord("r"): 13,
        ord('"'): ord('"'),
        ord("\\"): ord("\\"),
    }
    result = bytearray()
    index = 0
    while index < len(value):
        byte = value[index]
        if byte != ord("\\"):
            result.append(byte)
            index += 1
            continue
        index += 1
        if index >= len(value):
            raise ValueError("trailing escape in git path")
        escaped = value[index]
        if escaped in escapes:
            result.append(escapes[escaped])
            index += 1
            continue
        if ord("0") <= escaped <= ord("7"):
            end = index
            while (
                end < len(value)
                and end < index + 3
                and ord("0") <= value[end] <= ord("7")
            ):
                end += 1
            result.append(int(value[index:end], 8))
            index = end
            continue
        raise ValueError("unsupported escape in git path")
    return bytes(result)


def _decode_path(value: bytes) -> str:
    return value.decode("utf-8", errors="surrogateescape")


def _checked_relative_path(value: str, *, scope: str) -> PurePosixPath:
    if not value or "\0" in value:
        raise InspectionFailure(scope, "git returned an empty or NUL-containing path")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or path.as_posix() != value
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise InspectionFailure(scope, "git returned a non-canonical repository path")
    return path


def _unique_paths(paths: Iterable[PurePosixPath]) -> tuple[PurePosixPath, ...]:
    return tuple(sorted(set(paths), key=lambda path: path.as_posix()))


def _violation(
    *,
    scope: str,
    path: PurePosixPath,
    rule: str,
    reason: str,
    object_id: bytes | None = None,
) -> dict[str, Any]:
    return {
        "scope": scope,
        "path": path.as_posix(),
        "object_id": object_id.decode("ascii") if object_id is not None else None,
        "rule": rule,
        "reason": reason,
    }


def _forbidden_magic(sample: bytes) -> ContentFinding | None:
    if sample.startswith(b"MZ") and len(sample) >= 64:
        pe_offset = int.from_bytes(sample[60:64], byteorder="little", signed=False)
        if (
            pe_offset <= len(sample) - 4
            and sample[pe_offset : pe_offset + 4] == b"PE\0\0"
        ):
            return ContentFinding(
                "executable_pe",
                "DOS/PE executable image magic is present",
            )
    if sample.startswith(b"\x7fELF"):
        return ContentFinding("executable_elf", "ELF executable image magic is present")
    if sample[:4] in {
        b"\xfe\xed\xfa\xce",
        b"\xce\xfa\xed\xfe",
        b"\xfe\xed\xfa\xcf",
        b"\xcf\xfa\xed\xfe",
        b"\xca\xfe\xba\xbf",
        b"\xbf\xba\xfe\xca",
    }:
        return ContentFinding(
            "executable_mach_o",
            "Mach-O executable image magic is present",
        )
    if sample.startswith(b"\xca\xfe\xba\xbe") or sample.startswith(
        b"\xbe\xba\xfe\xca"
    ):
        # CAFEBABE is both the Java class magic and one of the Mach-O universal
        # binary magics. Both formats are prohibited by the same public policy.
        return ContentFinding(
            "compiled_cafebabe",
            "Java class or Mach-O universal-binary magic is present",
        )
    if sample.startswith(b"\x00asm"):
        return ContentFinding(
            "executable_webassembly", "WebAssembly module magic is present"
        )
    if sample.startswith(b"BSJB"):
        return ContentFinding(
            "compiled_dotnet_metadata",
            ".NET metadata or portable-PDB magic is present",
        )
    if sample.startswith(b"Microsoft C/C++ MSF 7.00\r\n\x1aDS\0"):
        return ContentFinding(
            "compiled_program_database", "native program-database magic is present"
        )
    if sample.startswith((b"UnityFS\0", b"UnityWeb\0", b"UnityRaw\0")):
        return ContentFinding(
            "game_unity_bundle", "Unity asset-bundle magic is present"
        )
    if sample.startswith(b"dyld_v1"):
        return ContentFinding(
            "compiled_dyld_cache", "Mach-O dynamic-loader cache magic is present"
        )
    if sample.startswith(b"!<arch>\n"):
        return ContentFinding(
            "compiled_archive", "native static-library archive magic is present"
        )

    archive_magics = (
        (b"PK\x03\x04", "archive_zip", "ZIP archive magic is present"),
        (b"PK\x05\x06", "archive_zip", "empty ZIP archive magic is present"),
        (b"PK\x07\x08", "archive_zip", "spanned ZIP archive magic is present"),
        (b"7z\xbc\xaf\x27\x1c", "archive_7zip", "7-Zip archive magic is present"),
        (b"Rar!\x1a\x07", "archive_rar", "RAR archive magic is present"),
        (b"\x1f\x8b", "archive_gzip", "gzip archive magic is present"),
        (b"BZh", "archive_bzip2", "bzip2 archive magic is present"),
        (b"\xfd7zXZ\x00", "archive_xz", "xz archive magic is present"),
        (b"MSCF", "archive_cabinet", "Microsoft Cabinet archive magic is present"),
    )
    for magic, rule, reason in archive_magics:
        if sample.startswith(magic):
            return ContentFinding(rule, reason)
    if (
        len(sample) >= 263
        and sample[257:263] in {b"ustar\0", b"ustar "}
        and all(byte in b"\0 01234567" for byte in sample[148:156])
    ):
        return ContentFinding("archive_tar", "tar archive magic is present")
    return None


def _is_recognized_small_asset(path: PurePosixPath, sample: bytes) -> bool:
    """Recognize bounded, directly renderable assets rather than all binaries.

    Extension and magic must agree. Executable, game, and archive signatures are
    checked before this function, so renaming one of those payloads cannot use an
    asset suffix as an escape hatch.
    """

    suffix = path.suffix.casefold()
    if suffix == ".png":
        return sample.startswith(b"\x89PNG\r\n\x1a\n")
    if suffix in {".jpg", ".jpeg"}:
        return sample.startswith(b"\xff\xd8\xff")
    if suffix == ".gif":
        return sample.startswith((b"GIF87a", b"GIF89a"))
    if suffix == ".webp":
        return (
            len(sample) >= 12
            and sample.startswith(b"RIFF")
            and sample[8:12] == b"WEBP"
        )
    if suffix == ".bmp":
        return sample.startswith(b"BM")
    if suffix == ".ico":
        return sample.startswith(b"\x00\x00\x01\x00")
    if suffix == ".cur":
        return sample.startswith(b"\x00\x00\x02\x00")
    if suffix == ".woff":
        return sample.startswith(b"wOFF")
    if suffix == ".woff2":
        return sample.startswith(b"wOF2")
    if suffix == ".ttf":
        return sample.startswith((b"\x00\x01\x00\x00", b"true", b"typ1"))
    if suffix == ".otf":
        return sample.startswith(b"OTTO")
    if suffix == ".pdf":
        return sample.startswith(b"%PDF-")
    return False


def _decode_text_content(content: bytes) -> str:
    # Check UTF-32 before UTF-16: their little-endian BOMs share the first two
    # bytes. The decoder is finalized because accepted-size blobs are inspected
    # completely; a truncated final code unit is malformed public text.
    encodings = (
        (codecs.BOM_UTF32_LE, "utf-32"),
        (codecs.BOM_UTF32_BE, "utf-32"),
        (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16"),
        (codecs.BOM_UTF8, "utf-8-sig"),
    )
    encoding = "utf-8"
    for bom, candidate in encodings:
        if content.startswith(bom):
            encoding = candidate
            break
    decoder = codecs.getincrementaldecoder(encoding)(errors="strict")
    return decoder.decode(content, final=True)


def _nul_heavy(sample: bytes) -> bool:
    nul_count = sample.count(0)
    return len(sample) >= 16 and nul_count >= 4 and nul_count * 16 >= len(sample)


def _classify_content(path: PurePosixPath, content: bytes) -> ContentFinding | None:
    header = content[:MAGIC_PREFIX_BYTES]
    forbidden = _forbidden_magic(header)
    if forbidden is not None:
        return forbidden
    if _is_recognized_small_asset(path, header):
        return None

    nul_heavy = _nul_heavy(content)
    try:
        text = _decode_text_content(content)
    except UnicodeError:
        if nul_heavy:
            return ContentFinding(
                "opaque_nul_content",
                "unrecognized content is NUL-heavy and not valid Unicode text",
            )
        return ContentFinding(
            "opaque_non_text_content",
            "unrecognized content is not valid UTF-8 or BOM-marked Unicode text",
        )

    # BOM-marked UTF-16/32 source naturally contains many zero bytes. Successful
    # decoding plus this control check distinguishes it from word-aligned binary.
    disallowed_controls = sum(
        1
        for character in text
        if (
            ord(character) < 32
            and character not in {"\t", "\n", "\r", "\f"}
        )
        or 127 <= ord(character) <= 159
    )
    if disallowed_controls:
        rule = "opaque_nul_content" if nul_heavy else "opaque_control_content"
        return ContentFinding(
            rule,
            "unrecognized content contains opaque control or NUL-heavy data",
        )
    return None


def _path_violation(relative: PurePosixPath) -> str | None:
    # Git uses '/', including on Windows. Treat literal backslashes as separators as
    # well so a Linux-authored path cannot bypass the public Windows checkout gate.
    policy_path = PurePosixPath(relative.as_posix().replace("\\", "/"))
    parts = tuple(part.casefold() for part in policy_path.parts)
    part_set = set(parts)
    suffix = policy_path.suffix.casefold()
    if part_set & _FORBIDDEN_PARTS_CASEFOLDED:
        return "game installation or decompilation path is present"
    if suffix in FORBIDDEN_SUFFIXES:
        return f"compiled/binary artifact with suffix {suffix!r} is present"
    if part_set & FORBIDDEN_BUILD_PARTS:
        return "generated build/cache output path is present"
    if (
        parts[:2] == ("bridge", "socrlbridge")
        and part_set & FORBIDDEN_BRIDGE_BUILD_PARTS
    ):
        return "bridge build output path is present"
    return None


def _violations(
    paths: Iterable[PurePosixPath],
    *,
    scope: str,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for relative in paths:
        reason = _path_violation(relative)
        if reason is not None:
            result.append(
                _violation(
                    scope=scope,
                    path=relative,
                    rule="forbidden_path",
                    reason=reason,
                )
            )
    return result


def _symlink_violations(
    root: Path, paths: Iterable[PurePosixPath]
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for relative in paths:
        absolute = root.joinpath(*relative.parts)
        try:
            is_symlink = absolute.is_symlink()
        except (OSError, UnicodeError) as exc:
            raise InspectionFailure(
                "current_tree", "tracked symlinks could not be inspected"
            ) from exc
        if not is_symlink:
            continue
        try:
            absolute.resolve(strict=True).relative_to(root)
        except (OSError, RuntimeError, UnicodeError, ValueError):
            result.append(
                _violation(
                    scope="current_tree",
                    path=relative,
                    rule="unsafe_symlink",
                    reason="tracked symlink resolves outside the repository or is broken",
                )
            )
    return result


def _current_content_inspection(
    root: Path,
    paths: Iterable[PurePosixPath],
    *,
    deleted_paths: frozenset[PurePosixPath],
) -> ContentInspection:
    violations: list[dict[str, Any]] = []
    blob_count = 0
    bytes_read = 0
    open_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    open_flags |= getattr(os, "O_NOFOLLOW", 0)

    for relative in paths:
        absolute = root.joinpath(*relative.parts)
        try:
            file_status = absolute.lstat()
        except FileNotFoundError as exc:
            if relative in deleted_paths:
                continue
            raise InspectionFailure(
                "current_tree", "a current candidate disappeared during inspection"
            ) from exc
        except OSError as exc:
            raise InspectionFailure(
                "current_tree", "current candidate metadata could not be inspected"
            ) from exc

        if stat.S_ISLNK(file_status.st_mode):
            # Symlink safety is checked separately. Reading it here could inspect
            # a target outside the candidate tree rather than the Git link blob.
            continue
        if not stat.S_ISREG(file_status.st_mode):
            violations.append(
                _violation(
                    scope="current_tree",
                    path=relative,
                    rule="unsupported_file_type",
                    reason="current candidate is not a regular file or symlink",
                )
            )
            continue

        try:
            resolved = absolute.resolve(strict=True)
            resolved.relative_to(root)
        except (OSError, RuntimeError, UnicodeError, ValueError):
            violations.append(
                _violation(
                    scope="current_tree",
                    path=relative,
                    rule="unsafe_path_resolution",
                    reason="current candidate resolves outside the repository",
                )
            )
            continue

        descriptor: int | None = None
        try:
            descriptor = os.open(absolute, open_flags)
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode):
                violations.append(
                    _violation(
                        scope="current_tree",
                        path=relative,
                        rule="unsupported_file_type",
                        reason="current candidate changed to a non-regular file",
                    )
                )
                continue
            blob_count += 1
            if before.st_size > MAX_PUBLIC_BLOB_BYTES:
                violations.append(
                    _violation(
                        scope="current_tree",
                        path=relative,
                        rule="oversized_blob",
                        reason=(
                            "file exceeds the maximum public blob size of "
                            f"{MAX_PUBLIC_BLOB_BYTES} bytes"
                        ),
                    )
                )
                continue

            wanted = before.st_size
            if bytes_read + wanted > MAX_SCOPE_CONTENT_BYTES:
                raise InspectionFailure(
                    "current_tree",
                    "current content exceeds the scope-wide inspection byte limit",
                )
            chunks: list[bytes] = []
            remaining = wanted
            while remaining:
                chunk = os.read(descriptor, remaining)
                if not chunk:
                    raise InspectionFailure(
                        "current_tree", "a current candidate changed during inspection"
                    )
                chunks.append(chunk)
                remaining -= len(chunk)
            after = os.fstat(descriptor)
            if (
                before.st_dev,
                before.st_ino,
                before.st_size,
                before.st_mtime_ns,
            ) != (
                after.st_dev,
                after.st_ino,
                after.st_size,
                after.st_mtime_ns,
            ):
                raise InspectionFailure(
                    "current_tree", "a current candidate changed during inspection"
                )
            sample = b"".join(chunks)
            bytes_read += len(sample)
        except InspectionFailure:
            raise
        except OSError as exc:
            raise InspectionFailure(
                "current_tree", "current candidate content could not be inspected"
            ) from exc
        finally:
            if descriptor is not None:
                os.close(descriptor)

        finding = _classify_content(relative, sample)
        if finding is not None:
            violations.append(
                _violation(
                    scope="current_tree",
                    path=relative,
                    rule=finding.rule,
                    reason=finding.reason,
                )
            )

    return ContentInspection(tuple(violations), blob_count, bytes_read)


def _git_object_metadata(
    root: Path, object_ids: Iterable[bytes]
) -> Mapping[bytes, GitObjectMetadata]:
    requested = tuple(sorted(set(object_ids)))
    if not requested:
        return {}
    output = _run_git(
        root,
        ["cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)"],
        scope="reachable_history",
        input_data=b"".join(object_id + b"\n" for object_id in requested),
    )
    lines = output.splitlines()
    if len(lines) != len(requested):
        raise InspectionFailure(
            "reachable_history", "git object metadata output is incomplete"
        )
    result: dict[bytes, GitObjectMetadata] = {}
    for expected, line in zip(requested, lines, strict=True):
        fields = line.split(b" ")
        if len(fields) != 3 or fields[0].lower() != expected:
            raise InspectionFailure(
                "reachable_history", "git object metadata output is malformed"
            )
        try:
            object_type = fields[1].decode("ascii")
            size = int(fields[2].decode("ascii"))
        except (UnicodeError, ValueError) as exc:
            raise InspectionFailure(
                "reachable_history", "git object metadata output is malformed"
            ) from exc
        if object_type not in {"blob", "tree", "commit", "tag"} or size < 0:
            raise InspectionFailure(
                "reachable_history", "git object metadata output is malformed"
            )
        result[expected] = GitObjectMetadata(object_type=object_type, size=size)
    return result


def _index_content_inspection(
    root: Path,
    entries: Iterable[CurrentIndexEntry],
    *,
    bytes_already_read: int,
) -> ContentInspection:
    entries_by_object: dict[bytes, list[CurrentIndexEntry]] = {}
    for entry in entries:
        # An intent-to-add index entry has an all-zero object ID. Its working-tree
        # bytes are already inspected, and there is no staged object to request.
        if all(byte == ord("0") for byte in entry.object_id):
            continue
        entries_by_object.setdefault(entry.object_id, []).append(entry)
    metadata = _git_object_metadata(root, entries_by_object)
    violations: list[dict[str, Any]] = []
    bytes_read = 0
    blob_count = 0

    for object_id in sorted(entries_by_object):
        details = metadata[object_id]
        object_entries = tuple(
            sorted(
                set(entries_by_object[object_id]),
                key=lambda entry: (entry.path.as_posix(), entry.stage),
            )
        )
        if details.object_type != "blob":
            for entry in object_entries:
                violations.append(
                    _violation(
                        scope="current_tree",
                        path=entry.path,
                        object_id=object_id,
                        rule="unsupported_git_object",
                        reason="current index entry does not reference a Git blob",
                    )
                )
            continue
        blob_count += 1
        if details.size > MAX_PUBLIC_BLOB_BYTES:
            for entry in object_entries:
                violations.append(
                    _violation(
                        scope="current_tree",
                        path=entry.path,
                        object_id=object_id,
                        rule="oversized_blob",
                        reason=(
                            "staged blob exceeds the maximum public blob size of "
                            f"{MAX_PUBLIC_BLOB_BYTES} bytes"
                        ),
                    )
                )
            continue
        if bytes_already_read + bytes_read + details.size > MAX_SCOPE_CONTENT_BYTES:
            raise InspectionFailure(
                "current_tree",
                "working-tree and staged content exceed the inspection byte limit",
            )
        content = _run_git(
            root,
            ["cat-file", "blob", object_id.decode("ascii")],
            scope="current_tree",
        )
        if len(content) != details.size:
            raise InspectionFailure(
                "current_tree", "staged Git blob length does not match metadata"
            )
        bytes_read += len(content)
        for entry in object_entries:
            finding = _classify_content(entry.path, content)
            if finding is not None:
                violations.append(
                    _violation(
                        scope="current_tree",
                        path=entry.path,
                        object_id=object_id,
                        rule=finding.rule,
                        reason=f"staged content: {finding.reason}",
                    )
                )

    return ContentInspection(tuple(violations), blob_count, bytes_read)


def _history_content_inspection(
    root: Path, entries: Iterable[HistoricalNamedObject]
) -> ContentInspection:
    entries_by_object: dict[bytes, list[PurePosixPath]] = {}
    all_entries = tuple(entries)
    for entry in all_entries:
        entries_by_object.setdefault(entry.object_id, []).append(entry.path)
    metadata = _git_object_metadata(root, entries_by_object)
    blob_ids = tuple(
        sorted(
            object_id
            for object_id, details in metadata.items()
            if details.object_type == "blob"
        )
    )
    violations: list[dict[str, Any]] = []
    bytes_read = 0

    for object_id in blob_ids:
        details = metadata[object_id]
        paths = tuple(sorted(set(entries_by_object[object_id]), key=str))
        if details.size > MAX_PUBLIC_BLOB_BYTES:
            for path in paths:
                violations.append(
                    _violation(
                        scope="reachable_history",
                        path=path,
                        object_id=object_id,
                        rule="oversized_blob",
                        reason=(
                            "historical blob exceeds the maximum public blob size of "
                            f"{MAX_PUBLIC_BLOB_BYTES} bytes"
                        ),
                    )
                )
            continue
        if bytes_read + details.size > MAX_SCOPE_CONTENT_BYTES:
            raise InspectionFailure(
                "reachable_history",
                "reachable blob content exceeds the scope-wide inspection byte limit",
            )
        content = _run_git(
            root,
            ["cat-file", "blob", object_id.decode("ascii")],
            scope="reachable_history",
        )
        if len(content) != details.size:
            raise InspectionFailure(
                "reachable_history", "git blob content length does not match metadata"
            )
        bytes_read += len(content)
        for path in paths:
            finding = _classify_content(path, content)
            if finding is not None:
                violations.append(
                    _violation(
                        scope="reachable_history",
                        path=path,
                        object_id=object_id,
                        rule=finding.rule,
                        reason=finding.reason,
                    )
                )

    return ContentInspection(tuple(violations), len(blob_ids), bytes_read)


def hygiene_report(root: Path) -> dict[str, Any]:
    try:
        root = root.resolve()
    except OSError:
        return _failed_report("repository", "repository root could not be resolved")

    checks = {
        "current_tree": _empty_check(),
        "reachable_history": _empty_check(),
    }
    violations: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    try:
        _require_repository(root)
    except InspectionFailure as exc:
        errors.append({"scope": exc.scope, "reason": exc.public_reason})
        return _report(checks, violations, errors)

    try:
        current = current_candidate_paths(root)
        deleted = current_deleted_paths(root)
        index_entries = current_index_entries(root)
        current_violations = _violations(current, scope="current_tree")
        current_violations.extend(_symlink_violations(root, current))
        current_content = _current_content_inspection(
            root, current, deleted_paths=deleted
        )
        current_violations.extend(current_content.violations)
        index_content = _index_content_inspection(
            root,
            index_entries,
            bytes_already_read=current_content.bytes_read,
        )
        current_violations.extend(index_content.violations)
        violations.extend(current_violations)
        checks["current_tree"] = {
            "completed": True,
            "path_count": len(current),
            "blob_count": current_content.blob_count + index_content.blob_count,
            "content_bytes_read": (
                current_content.bytes_read + index_content.bytes_read
            ),
            "verified": not current_violations,
        }
    except InspectionFailure as exc:
        errors.append({"scope": exc.scope, "reason": exc.public_reason})

    try:
        named_history = historical_named_objects(root)
        history_paths = _unique_paths(entry.path for entry in named_history)
        history_violations = _violations(
            history_paths, scope="reachable_history"
        )
        history_content = _history_content_inspection(root, named_history)
        history_violations.extend(history_content.violations)
        violations.extend(history_violations)
        checks["reachable_history"] = {
            "completed": True,
            "path_count": len(history_paths),
            "blob_count": history_content.blob_count,
            "content_bytes_read": history_content.bytes_read,
            "verified": not history_violations,
        }
    except InspectionFailure as exc:
        errors.append({"scope": exc.scope, "reason": exc.public_reason})

    return _report(checks, violations, errors)


def _empty_check() -> dict[str, Any]:
    return {
        "completed": False,
        "path_count": 0,
        "blob_count": 0,
        "content_bytes_read": 0,
        "verified": False,
    }


def _failed_report(scope: str, reason: str) -> dict[str, Any]:
    checks = {
        "current_tree": _empty_check(),
        "reachable_history": _empty_check(),
    }
    return _report(checks, [], [{"scope": scope, "reason": reason}])


def _report(
    checks: dict[str, dict[str, Any]],
    violations: list[dict[str, Any]],
    errors: list[dict[str, str]],
) -> dict[str, Any]:
    verified = (
        not violations
        and not errors
        and all(check["completed"] and check["verified"] for check in checks.values())
    )
    return {
        "schema": REPORT_SCHEMA,
        "verified": verified,
        "limits": {
            "magic_prefix_bytes": MAGIC_PREFIX_BYTES,
            "max_public_blob_bytes": MAX_PUBLIC_BLOB_BYTES,
            "max_scope_content_bytes": MAX_SCOPE_CONTENT_BYTES,
            "max_current_paths": MAX_CURRENT_PATHS,
            "max_history_named_objects": MAX_HISTORY_NAMED_OBJECTS,
        },
        "checks": checks,
        "violations": violations,
        "inspection_errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="repository root (defaults to the script's parent repository)",
    )
    args = parser.parse_args(argv)
    try:
        report = hygiene_report(args.root)
    except Exception:
        # The public gate itself must fail closed and keep machine-readable output.
        # Do not include exception text: a Git/filesystem exception can contain path
        # or platform details unrelated to the public report contract.
        report = _failed_report("repository", "unexpected repository inspection failure")
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["verified"] else 1


if __name__ == "__main__":
    sys.exit(main())
