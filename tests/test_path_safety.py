from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.security import (
    UnsafePathError,
    ALLOWED_VIDEO_EXTENSIONS,
    resolve_import_path,
    resolve_media_path,
    sanitize_original_name,
    validate_video_extension,
)
from conftest import build_settings


def _mk(path: Path, content: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_resolve_import_path_accepts_relative_and_absolute_inside(tmp_path: Path):
    root = tmp_path / "data" / "imports"
    video = _mk(root / "clip.mp4", b"abc")
    _mk(root / "nested" / "clip2.mkv", b"def")

    resolved, matched = resolve_import_path("clip.mp4", [root])
    assert resolved == video.resolve()
    assert matched == root.resolve()

    resolved_abs, _ = resolve_import_path(str(video), [root])
    assert resolved_abs == video.resolve()

    nested, _ = resolve_import_path("nested/clip2.mkv", [root])
    assert nested == (root / "nested" / "clip2.mkv").resolve()


def test_resolve_import_path_rejects_traversal_and_outside_files(tmp_path: Path):
    root = tmp_path / "data" / "imports"
    _mk(root / "ok.mp4")
    outside = _mk(tmp_path / "data" / "secret.mp4")
    _mk(tmp_path / "data" / "imports_evil" / "evil.mp4")
    _mk(tmp_path / "outside" / "other.mp4")

    for raw in ("../secret.mp4", "sub/../../secret.mp4", "..\\secret.mp4"):
        with pytest.raises(UnsafePathError):
            resolve_import_path(raw, [root])

    for raw in (
        str(outside),
        str(tmp_path / "data" / "imports_evil" / "evil.mp4"),
        str(tmp_path / "outside" / "other.mp4"),
    ):
        with pytest.raises(UnsafePathError):
            resolve_import_path(raw, [root])

    with pytest.raises(FileNotFoundError):
        resolve_import_path("missing.mp4", [root])


def test_resolve_import_path_rejects_directory_bad_extension_and_bad_input(tmp_path: Path):
    root = tmp_path / "data" / "imports"
    (root / "subdir").mkdir(parents=True)
    _mk(root / "note.txt", b"text")
    _mk(root / "noext", b"text")

    with pytest.raises(UnsafePathError):
        resolve_import_path("subdir", [root])
    with pytest.raises(UnsafePathError):
        resolve_import_path("note.txt", [root])
    with pytest.raises(UnsafePathError):
        resolve_import_path("noext", [root])
    for raw in ("", "   ", "a\x00b.mp4"):
        with pytest.raises(UnsafePathError):
            resolve_import_path(raw, [root])


def test_resolve_import_path_rejects_symlink_escape(tmp_path: Path):
    root = tmp_path / "data" / "imports"
    root.mkdir(parents=True)
    outside = _mk(tmp_path / "outside.mp4")
    link = root / "link.mp4"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("当前平台/权限不支持创建符号链接")
    with pytest.raises(UnsafePathError):
        resolve_import_path("link.mp4", [root])


def test_resolve_media_path_accepts_allowed_prefixes_and_rejects_traversal(tmp_path: Path):
    data_dir = tmp_path / "data"
    expected = _mk(data_dir / "videos" / "a.mp4")
    frame = _mk(data_dir / "frames" / "1" / "f.jpg")
    _mk(data_dir / "secret.txt")
    _mk(tmp_path / "outside.txt")
    os.makedirs(data_dir / "imports", exist_ok=True)
    _mk(data_dir / "imports" / "raw.mp4")

    assert resolve_media_path(data_dir, "videos/a.mp4") == expected.resolve()
    assert resolve_media_path(data_dir, "frames/1/f.jpg") == frame.resolve()
    assert resolve_media_path(data_dir, "videos\\a.mp4") == expected.resolve()

    bad_paths = [
        "",
        "../outside.txt",
        "videos/../../secret.txt",
        "videos/../secret.txt",
        "/etc/passwd",
        "\\videos\\a.mp4",
        "C:/Windows/win.ini",
        "C:\\Windows\\win.ini",
        "videos/a.mp4:stream",
        "secret.txt",
        "imports/raw.mp4",
        "videos//a.mp4",
        "videos/./a.mp4",
        "videos/../imports/raw.mp4",
        "videos/a\x00.mp4",
    ]
    for raw in bad_paths:
        with pytest.raises(UnsafePathError):
            resolve_media_path(data_dir, raw)


def test_resolve_media_path_rejects_symlink_outside_data(tmp_path: Path):
    data_dir = tmp_path / "data"
    (data_dir / "videos").mkdir(parents=True)
    outside = _mk(tmp_path / "outside-secret.txt", b"secret")
    link = data_dir / "videos" / "leak.txt"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("当前平台/权限不支持创建符号链接")
    with pytest.raises(UnsafePathError):
        resolve_media_path(data_dir, "videos/leak.txt")


def test_sanitize_name_and_extension_allowlist():
    assert sanitize_original_name("C:\\Users\\a\\片段 1.MP4") == "片段 1.MP4"
    assert sanitize_original_name("../../evil..mp4") == "evil..mp4"
    assert sanitize_original_name("bad\x00\nname.mp4") == "badname.mp4"
    long_name = "a" * 400 + ".mp4"
    cleaned = sanitize_original_name(long_name)
    assert len(cleaned) <= 200 and cleaned.endswith(".mp4")
    assert validate_video_extension(cleaned) == ".mp4"
    for ext in (".mp4", ".MOV", ".mkv", ".avi"):
        assert validate_video_extension("x" + ext) in ALLOWED_VIDEO_EXTENSIONS
    with pytest.raises(UnsafePathError):
        validate_video_extension("evil.exe")
    with pytest.raises(UnsafePathError):
        sanitize_original_name("   ")


def test_media_endpoint_blocks_traversal_and_serves_allowed(tmp_path: Path):
    settings = build_settings(tmp_path)
    settings.ensure_dirs()
    _mk(settings.data_dir / "videos" / "demo.txt", b"hello-media")
    _mk(settings.data_dir / "secret.txt", b"top-secret")
    _mk(settings.data_dir / "imports" / "raw.txt", b"not-public")
    app = create_app(settings)
    with TestClient(app) as client:
        ok = client.get("/media/videos/demo.txt")
        assert ok.status_code == 200
        assert ok.content == b"hello-media"

        for path in (
            "/media/secret.txt",
            "/media/imports/raw.txt",
            "/media/videos/%2e%2e/secret.txt",
            "/media/videos/%2e%2e%2fsecret.txt",
            "/media/videos/..%5csecret.txt",
            "/media/videos/missing.txt",
        ):
            resp = client.get(path)
            assert resp.status_code == 404, (path, resp.status_code, resp.text)
