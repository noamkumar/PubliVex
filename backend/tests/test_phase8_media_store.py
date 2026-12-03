from __future__ import annotations

from pathlib import Path
import uuid

import pytest

from app.config import Settings
from app.storage import (
    InvalidMediaKindError,
    InvalidStorageKeyError,
    LocalMediaStore,
    MediaStorageError,
    build_media_store,
    is_valid_storage_key,
)


def _make_store(tmp_path: Path) -> LocalMediaStore:
    from app.storage import build_storage_kind_dirs

    return LocalMediaStore(build_storage_kind_dirs(tmp_path / "storage"))


def test_media_store_atomic_put_get_stream_sha_delete_and_usage(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    store.ensure_dirs()

    payload = b"encrypted-biometric-frame-bytes-0123456789"
    obj = store.put_bytes("detection_evidence", payload, ext="bin")
    assert is_valid_storage_key(obj.storage_key)
    assert obj.size_bytes == len(payload)
    assert store.exists("detection_evidence", obj.storage_key)
    assert store.stat_bytes("detection_evidence", obj.storage_key) == len(payload)
    assert store.sha256("detection_evidence", obj.storage_key) == obj.checksum
    assert store.get_bytes("detection_evidence", obj.storage_key) == payload
    with store.open_read("detection_evidence", obj.storage_key) as stream:
        assert stream.read() == payload

    assert store.list_keys("detection_evidence") == [obj.storage_key]
    assert store.list_temp_files("detection_evidence") == []

    # put_file streams copy cleanly without clobbering source
    src_video = tmp_path / "incoming.mp4"
    src_video.write_bytes(b"\x00\x00\x00\x18ftypisom" * 64)
    vid_obj = store.put_file("video", src_video, ext="mp4")
    assert is_valid_storage_key(vid_obj.storage_key)
    assert vid_obj.storage_key.endswith(".mp4")
    assert store.get_bytes("video", vid_obj.storage_key) == src_video.read_bytes()

    usage = store.usage_summary()
    assert usage["detection_evidence"]["file_count"] == 1
    assert usage["detection_evidence"]["total_bytes"] == len(payload)
    assert usage["video"]["file_count"] == 1

    assert store.delete("detection_evidence", obj.storage_key) is True
    assert store.delete("detection_evidence", obj.storage_key) is False
    assert not store.exists("detection_evidence", obj.storage_key)


@pytest.mark.parametrize(
    "bad_key",
    [
        "",
        "..",
        "../secret.bin",
        "..\\secret.bin",
        "subdir/abc.bin",
        "subdir\\abc.bin",
        f"{uuid.uuid4().hex}\x00.bin",
        "not-a-hex-uuid.bin",
        f"{uuid.uuid4().hex}",  # missing extension
        f"{uuid.uuid4().hex}.toolongext",
    ],
)
def test_media_store_rejects_traversal_and_malformed_keys(tmp_path: Path, bad_key: str) -> None:
    store = _make_store(tmp_path)
    store.ensure_dirs()
    assert not store.exists("reference_face", bad_key)
    with pytest.raises(InvalidStorageKeyError):
        store.get_bytes("reference_face", bad_key)
    with pytest.raises(InvalidStorageKeyError):
        store.resolve_path("reference_face", bad_key)
    with pytest.raises(InvalidStorageKeyError):
        store.delete("reference_face", bad_key)


def test_media_store_legacy_kind_and_backend_validation(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    obj = store.put_bytes("detected_face_crop", b"abc", ext="bin")
    assert store.exists("detection_evidence", obj.storage_key)

    with pytest.raises(InvalidMediaKindError):
        store.put_bytes("unknown_kind", b"abc", ext="bin")

    with pytest.raises(MediaStorageError):
        store.commit_temp_file("video", tmp_path / "outside.tmp", ext="mp4")

    cfg = Settings(
        DATABASE_URL="sqlite:///./unused.db",
        STORAGE_BACKEND="s3",
    )
    with pytest.raises(RuntimeError, match="local"):
        build_media_store(cfg)


def test_media_store_legacy_direct_path_and_large_stream(tmp_path: Path) -> None:
    """Files written via pre-MediaStore direct filesystem path & >2MiB streams remain readable."""
    store = _make_store(tmp_path)
    store.ensure_dirs()

    # Simulate legacy direct write before MediaStore abstraction
    legacy_key = f"{uuid.uuid4().hex}.jpg"
    legacy_path = tmp_path / "storage" / "detected_faces" / legacy_key
    legacy_bytes = b"\xff\xd8\xff\xe0legacy-pre-phase8-crop"
    legacy_path.write_bytes(legacy_bytes)
    assert store.exists("detection_evidence", legacy_key)
    assert store.get_bytes("detection_evidence", legacy_key) == legacy_bytes

    # Large file >2.5 MiB streamed via put_file and read via chunked open_read
    big_src = tmp_path / "large_clip.mp4"
    big_payload = (b"0123456789abcdef" * 1024) * 160  # 2.5 MiB
    big_src.write_bytes(big_payload)
    big_obj = store.put_file("video", big_src, ext="mp4")
    assert big_obj.size_bytes == len(big_payload)

    chunks: list[bytes] = []
    with store.open_read("video", big_obj.storage_key) as stream:
        while True:
            part = stream.read(262144)
            if not part:
                break
            chunks.append(part)
    assert b"".join(chunks) == big_payload
