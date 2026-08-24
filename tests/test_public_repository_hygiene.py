from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "scripts/check-public-hygiene.py"


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "CombatGod Hygiene Test")
    _git(repo, "config", "user.email", "hygiene@example.invalid")
    _git(repo, "config", "commit.gpgsign", "false")


def _commit_all(repo: Path, message: str) -> None:
    _git(repo, "add", "--all")
    _git(repo, "commit", "-q", "-m", message)


def _check(repo: Path) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    completed = subprocess.run(
        [sys.executable, str(CHECK), "--root", str(repo)],
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return completed, json.loads(completed.stdout)


def _portable_executable_bytes() -> bytes:
    payload = bytearray(256)
    payload[:2] = b"MZ"
    payload[60:64] = (128).to_bytes(4, byteorder="little")
    payload[128:132] = b"PE\0\0"
    return bytes(payload)


def test_public_repository_contains_no_tracked_game_or_decompilation_artifacts() -> None:
    completed, report = _check(ROOT)

    assert completed.returncode == 0, completed.stderr or report["violations"]
    assert report["schema"] == "soc-public-repository-hygiene/3"
    assert report["verified"] is True
    assert report["violations"] == []
    assert report["inspection_errors"] == []
    assert report["checks"]["current_tree"]["completed"] is True
    assert report["checks"]["current_tree"]["verified"] is True
    assert report["checks"]["current_tree"]["path_count"] > 0
    assert report["checks"]["current_tree"]["blob_count"] > 0
    assert report["checks"]["current_tree"]["content_bytes_read"] > 0
    assert report["checks"]["reachable_history"]["completed"] is True
    assert report["checks"]["reachable_history"]["verified"] is True
    assert report["checks"]["reachable_history"]["path_count"] > 0
    assert report["checks"]["reachable_history"]["blob_count"] > 0
    assert report["checks"]["reachable_history"]["content_bytes_read"] > 0
    assert report["limits"]["magic_prefix_bytes"] > 0
    assert report["limits"]["max_public_blob_bytes"] > 0


def test_deleted_forbidden_blob_remains_a_history_violation(tmp_path: Path) -> None:
    repo = tmp_path / "history-leak"
    _init_repo(repo)
    forbidden_paths = {
        "reverse/decompiled/SongsOfConquest.dll": b"TOP_SECRET_BLOB_CONTENT",
        "bridge/SocRlBridge/obj/project.assets.json": b"generated build metadata",
        "build/package/manifest.json": b"generated package metadata",
    }
    for relative, content in forbidden_paths.items():
        forbidden = repo / relative
        forbidden.parent.mkdir(parents=True, exist_ok=True)
        forbidden.write_bytes(content)
    _commit_all(repo, "accidentally add game and build artifacts")

    for relative in forbidden_paths:
        (repo / relative).unlink()
    _commit_all(repo, "delete artifacts from current tree")

    completed, report = _check(repo)

    assert completed.returncode == 1
    assert report["verified"] is False
    assert report["checks"]["current_tree"] == {
        "completed": True,
        "path_count": 0,
        "blob_count": 0,
        "content_bytes_read": 0,
        "verified": True,
    }
    assert report["checks"]["reachable_history"]["completed"] is True
    assert report["checks"]["reachable_history"]["verified"] is False
    historical_violations = {
        violation["path"]
        for violation in report["violations"]
        if violation["scope"] == "reachable_history"
    }
    assert set(forbidden_paths) <= historical_violations
    assert "TOP_SECRET_BLOB_CONTENT" not in completed.stdout
    assert "TOP_SECRET_BLOB_CONTENT" not in completed.stderr


def test_clean_history_with_c_quoted_special_paths_passes(tmp_path: Path) -> None:
    repo = tmp_path / "clean-history"
    _init_repo(repo)
    safe = repo / "docs" / "ümlaut and newline\nnotes.txt"
    safe.parent.mkdir(parents=True)
    safe.write_text("project-owned notes", encoding="utf-8")
    _commit_all(repo, "add safe project notes")
    safe.write_text("updated project-owned notes", encoding="utf-8")
    _commit_all(repo, "update safe project notes")

    completed, report = _check(repo)

    assert completed.returncode == 0, completed.stderr or report
    assert report["verified"] is True
    assert report["checks"]["current_tree"]["verified"] is True
    assert report["checks"]["reachable_history"]["verified"] is True
    assert report["inspection_errors"] == []


def test_current_tracked_tree_gate_still_rejects_staged_artifact(tmp_path: Path) -> None:
    repo = tmp_path / "current-tree-leak"
    _init_repo(repo)
    readme = repo / "README.md"
    readme.write_text("clean", encoding="utf-8")
    _commit_all(repo, "clean baseline")
    forbidden = repo / "BepInEx" / "plugins" / "CombatGod.dll"
    forbidden.parent.mkdir(parents=True)
    forbidden.write_bytes(b"not redistributable")
    _git(repo, "add", "--force", forbidden.relative_to(repo).as_posix())

    completed, report = _check(repo)

    assert completed.returncode == 1
    assert report["checks"]["current_tree"]["verified"] is False
    assert report["checks"]["reachable_history"]["verified"] is True
    assert any(
        violation["scope"] == "current_tree"
        and violation["path"] == "BepInEx/plugins/CombatGod.dll"
        for violation in report["violations"]
    )


def test_untracked_commit_candidate_is_checked_before_git_add(tmp_path: Path) -> None:
    repo = tmp_path / "untracked-candidate"
    _init_repo(repo)
    readme = repo / "README.md"
    readme.write_text("clean", encoding="utf-8")
    _commit_all(repo, "clean baseline")
    forbidden = repo / "release-candidate.exe"
    forbidden.write_bytes(b"untracked-binary")

    completed, report = _check(repo)

    assert completed.returncode == 1
    assert report["checks"]["current_tree"]["verified"] is False
    assert report["checks"]["reachable_history"]["verified"] is True
    assert any(
        violation["scope"] == "current_tree"
        and violation["path"] == "release-candidate.exe"
        for violation in report["violations"]
    )


def test_disguised_executable_archive_and_game_magic_is_rejected(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "disguised-binaries"
    _init_repo(repo)
    readme = repo / "README.md"
    readme.write_text("clean baseline", encoding="utf-8")
    _commit_all(repo, "clean baseline")
    payloads = {
        "payloads/managed-runtime.dat": _portable_executable_bytes(),
        "payloads/native-runtime.dat": b"\x7fELF" + (b"\0" * 124),
        "payloads/apple-runtime.dat": b"\xcf\xfa\xed\xfe" + (b"\0" * 124),
        "payloads/dependency-container.dat": b"PK\x03\x04" + (b"\0" * 124),
        "payloads/game-content.dat": b"UnityFS\0" + (b"\0" * 120),
    }
    for relative, content in payloads.items():
        target = repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    completed, report = _check(repo)

    assert completed.returncode == 1
    assert report["checks"]["current_tree"]["verified"] is False
    assert report["checks"]["reachable_history"]["verified"] is True
    rules_by_path = {
        violation["path"]: violation["rule"]
        for violation in report["violations"]
        if violation["scope"] == "current_tree"
    }
    assert rules_by_path == {
        "payloads/apple-runtime.dat": "executable_mach_o",
        "payloads/dependency-container.dat": "archive_zip",
        "payloads/game-content.dat": "game_unity_bundle",
        "payloads/managed-runtime.dat": "executable_pe",
        "payloads/native-runtime.dat": "executable_elf",
    }
    assert all(
        set(violation) == {"scope", "path", "object_id", "rule", "reason"}
        for violation in report["violations"]
    )


def test_deleted_disguised_binary_blob_remains_a_content_history_violation(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "historical-content-leak"
    _init_repo(repo)
    leaked = repo / "docs" / "innocent-notes.dat"
    leaked.parent.mkdir(parents=True)
    secret_marker = b"DO_NOT_PRINT_PROPRIETARY_PAYLOAD"
    leaked.write_bytes(b"\x7fELF" + (b"\0" * 64) + secret_marker)
    _commit_all(repo, "accidentally add renamed native payload")
    leaked.unlink()
    _commit_all(repo, "remove renamed native payload")

    completed, report = _check(repo)

    assert completed.returncode == 1
    assert report["checks"]["current_tree"]["verified"] is True
    assert report["checks"]["reachable_history"]["verified"] is False
    violations = [
        violation
        for violation in report["violations"]
        if violation["scope"] == "reachable_history"
        and violation["path"] == "docs/innocent-notes.dat"
    ]
    assert len(violations) == 1
    assert violations[0]["rule"] == "executable_elf"
    assert len(violations[0]["object_id"]) in {40, 64}
    assert secret_marker.decode("ascii") not in completed.stdout
    assert secret_marker.decode("ascii") not in completed.stderr


def test_staged_binary_is_checked_when_working_tree_copy_is_safe(tmp_path: Path) -> None:
    repo = tmp_path / "staged-content-leak"
    _init_repo(repo)
    staged = repo / "docs" / "changed-after-add.dat"
    staged.parent.mkdir(parents=True)
    staged.write_bytes(_portable_executable_bytes())
    _git(repo, "add", staged.relative_to(repo).as_posix())
    staged.write_text("the working-tree copy is harmless\n", encoding="utf-8")

    completed, report = _check(repo)

    assert completed.returncode == 1
    violation = next(
        violation
        for violation in report["violations"]
        if violation["scope"] == "current_tree"
        and violation["path"] == "docs/changed-after-add.dat"
        and violation["rule"] == "executable_pe"
    )
    assert len(violation["object_id"]) in {40, 64}
    assert violation["reason"].startswith("staged content:")
    assert report["checks"]["reachable_history"]["verified"] is True


def test_opaque_nul_and_non_unicode_payloads_are_rejected(tmp_path: Path) -> None:
    repo = tmp_path / "opaque-payloads"
    _init_repo(repo)
    readme = repo / "README.md"
    readme.write_text("clean baseline", encoding="utf-8")
    _commit_all(repo, "clean baseline")
    opaque = repo / "opaque"
    opaque.mkdir()
    # Place the opaque payload after the magic-header window to prove that the
    # bounded gate classifies the complete accepted-size blob, not only its prefix.
    (opaque / "nul-heavy.dat").write_bytes(
        (b"ordinary preface\n" * 5_000) + (b"\0\x01" * 10_000)
    )
    (opaque / "invalid-utf8.dat").write_bytes(b"\x80\x81\x82\x83" * 48)

    completed, report = _check(repo)

    assert completed.returncode == 1
    rules_by_path = {
        violation["path"]: violation["rule"]
        for violation in report["violations"]
        if violation["scope"] == "current_tree"
    }
    assert rules_by_path["opaque/nul-heavy.dat"] == "opaque_nul_content"
    assert rules_by_path["opaque/invalid-utf8.dat"] == "opaque_non_text_content"


def test_utf8_bom_unicode_and_recognized_small_assets_pass(tmp_path: Path) -> None:
    repo = tmp_path / "legitimate-content"
    _init_repo(repo)
    docs = repo / "docs"
    docs.mkdir()
    (docs / "utf8.md").write_text("Grüße from CombatGod\n", encoding="utf-8")
    (docs / "mz-prefix.md").write_text(
        "MZ is ordinary prose unless a valid PE header follows.\n", encoding="utf-8"
    )
    (docs / "utf16.txt").write_bytes("legitimate text\n".encode("utf-16"))
    (docs / "diagram.png").write_bytes(
        b"\x89PNG\r\n\x1a\n" + (b"\0" * 128)
    )
    (docs / "architecture.pdf").write_bytes(
        b"%PDF-1.7\n" + (b"\0" * 128)
    )
    _commit_all(repo, "add original documentation assets")

    completed, report = _check(repo)

    assert completed.returncode == 0, completed.stderr or report
    assert report["verified"] is True
    assert report["violations"] == []
    assert report["checks"]["current_tree"]["blob_count"] == 10
    assert report["checks"]["reachable_history"]["blob_count"] == 5


def test_asset_magic_requires_a_matching_asset_suffix(tmp_path: Path) -> None:
    repo = tmp_path / "mismatched-asset"
    _init_repo(repo)
    disguised = repo / "payload.dat"
    disguised.write_bytes(b"\x89PNG\r\n\x1a\n" + (b"\0" * 128))

    completed, report = _check(repo)

    assert completed.returncode == 1
    violation = next(
        violation
        for violation in report["violations"]
        if violation["scope"] == "current_tree"
        and violation["path"] == "payload.dat"
    )
    assert violation["rule"] in {"opaque_nul_content", "opaque_non_text_content"}


def test_oversized_current_blob_is_rejected_without_reading_its_payload(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "oversized-payload"
    _init_repo(repo)
    oversized = repo / "oversized.dat"
    with oversized.open("wb") as stream:
        stream.truncate((8 * 1024 * 1024) + 1)

    completed, report = _check(repo)

    assert completed.returncode == 1
    assert report["checks"]["current_tree"]["blob_count"] == 1
    assert report["checks"]["current_tree"]["content_bytes_read"] == 0
    assert report["limits"]["max_public_blob_bytes"] == 8 * 1024 * 1024
    assert any(
        violation["scope"] == "current_tree"
        and violation["path"] == "oversized.dat"
        and violation["rule"] == "oversized_blob"
        for violation in report["violations"]
    )


def test_empty_git_history_is_a_completed_clean_check(tmp_path: Path) -> None:
    repo = tmp_path / "empty-history"
    _init_repo(repo)

    completed, report = _check(repo)

    assert completed.returncode == 0
    assert report["verified"] is True
    assert report["checks"] == {
        "current_tree": {
            "completed": True,
            "path_count": 0,
            "blob_count": 0,
            "content_bytes_read": 0,
            "verified": True,
        },
        "reachable_history": {
            "completed": True,
            "path_count": 0,
            "blob_count": 0,
            "content_bytes_read": 0,
            "verified": True,
        },
    }


def test_non_repository_fails_closed_with_json_only(tmp_path: Path) -> None:
    completed, report = _check(tmp_path)

    assert completed.returncode == 1
    assert report["schema"] == "soc-public-repository-hygiene/3"
    assert report["verified"] is False
    assert report["violations"] == []
    assert report["inspection_errors"]
    assert report["inspection_errors"][0]["scope"] == "repository"
    assert completed.stderr == ""


def test_hygiene_checker_lists_forbidden_contracts_explicitly() -> None:
    source = CHECK.read_text(encoding="utf-8")

    assert '"reverse"' in source
    assert '"decompiled"' in source
    assert '"SongsOfConquest_Data"' in source
    assert '"BepInEx"' in source
    assert '".dll"' in source
    assert '".pdb"' in source
    assert '["rev-list", "--objects", "--all"]' in source
    assert '"executable_pe"' in source
    assert '"executable_elf"' in source
    assert '"executable_mach_o"' in source
    assert '"archive_zip"' in source
    assert '"game_unity_bundle"' in source
    assert '["cat-file", "blob"' in source
