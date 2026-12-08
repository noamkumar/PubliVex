from __future__ import annotations

import io
import json
import logging
from pathlib import Path
import sqlite3
from typing import Any

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import numpy as np
from PIL import Image, ImageDraw
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from ai_engine.worker import FakeFaceEngine
from app.config import Settings
from app.database.base import Base
from app.database.session import build_engine, get_db
from app.main import create_app
from app.models.audit import AuditLog
from app.models.biometric import FaceEmbedding, Person
from app.models.camera import MediaObject
from app.services import person_service
from app.services.biometric_crypto import decrypt_biometric_bytes, encrypt_embedding_vector
from app.services.seed_service import seed_initial_data
from tests.conftest import auth_header


def _textured_rgb_bytes(
    *,
    width: int = 320,
    height: int = 320,
    fmt: str = "JPEG",
    mode: str = "RGB",
    brightness: int = 135,
    orientation: int | None = None,
    gps_ifd: bool = False,
    seed_offset: int = 0,
) -> bytes:
    """Create a synthetic image whose center crop has real contrast for Laplacian sharpness checks."""
    img = Image.new("RGB", (width, height), (brightness, brightness, brightness))
    draw = ImageDraw.Draw(img)
    for idx in range(0, min(width, height) // 2 - 4, 12):
        color = ((idx * 17 + seed_offset) % 255, (idx * 31) % 255, (idx * 53) % 255)
        draw.rectangle([idx, idx, width - idx - 1, height - idx - 1], outline=color, width=2)

    if mode == "RGBA":
        rgba = img.convert("RGBA")
        out_img = rgba
    elif mode == "L":
        out_img = img.convert("L")
    elif mode == "CMYK":
        out_img = img.convert("CMYK")
    else:
        out_img = img

    save_kwargs: dict[str, Any] = {}
    if orientation is not None or gps_ifd:
        exif = Image.Exif()
        if orientation is not None:
            exif[274] = orientation  # Orientation tag
        if gps_ifd:
            exif[34853] = {1: "N"}
            exif[271] = "SecretCameraMake"
            exif[305] = "SecretGPSApp"
        save_kwargs["exif"] = exif

    buf = io.BytesIO()
    if fmt == "JPEG":
        out_img.save(buf, format="JPEG", quality=92, **save_kwargs)
    else:
        out_img.save(buf, format=fmt)
    return buf.getvalue()


def _unit_vec(seed: int, dim: int = 512) -> np.ndarray:
    rng = np.random.default_rng(seed)
    vec = rng.standard_normal(dim).astype(np.float32)
    vec /= np.linalg.norm(vec)
    return vec


def _make_biometric_ctx(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    handler: Any = None,
    model_version: str = "buffalo_l-fake00000001",
    dimension: int = 512,
    rate_limit: int = 20,
    max_pixels: int = 25_000_000,
    max_upload_mb: int = 5,
):
    monkeypatch.setenv("TESTING", "1")
    db_file = tmp_path / "bio_test.db"
    storage_dir = tmp_path / "storage" / "videos"
    storage_dir.mkdir(parents=True, exist_ok=True)
    fernet_secrets = Fernet.generate_key().decode("utf-8")
    fernet_bio = Fernet.generate_key().decode("utf-8")

    settings = Settings(
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        JWT_SECRET="pytest-jwt-secret-key-at-least-32-chars",
        SECRETS_ENCRYPTION_KEY=fernet_secrets,
        BIOMETRIC_ENCRYPTION_KEY=fernet_bio,
        STORAGE_DIR=str(storage_dir),
        FACE_MODEL_DIR=str(tmp_path / "models"),
        FACE_MAX_UPLOAD_MB=max_upload_mb,
        FACE_MAX_PIXELS=max_pixels,
        ENROLL_RATE_LIMIT_PER_MIN=rate_limit,
        SEED_ADMIN_PASSWORD="admin123",
        SEED_OPERATOR_PASSWORD="operator123",
        SEED_EXAMPLE_FACILITIES=False,
    )
    engine = build_engine(settings.DATABASE_URL)
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    with SessionLocal() as db:
        from tests.conftest import clear_test_must_change_password

        seed_initial_data(db, settings)
        clear_test_must_change_password(db)

    fake_engine = FakeFaceEngine(
        handler=handler,
        model_version=model_version,
        dimension=dimension,
    )
    app = create_app(custom_settings=settings, testing_fake_face_engine=fake_engine)

    def override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    return app, engine, SessionLocal, settings, fake_engine


def test_image_intake_guards_exif_orientation_strip_and_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    app, engine, _sl, settings, _fake = _make_biometric_ctx(
        tmp_path, monkeypatch, max_pixels=500_000, max_upload_mb=1
    )
    with TestClient(app) as client:
        op_hdr = auth_header(client, "operator", "operator123")

        # Renamed text -> 422
        r_txt = client.post(
            "/api/face-analysis",
            headers=op_hdr,
            files={"photo": ("fake.jpg", b"not an image at all", "image/jpeg")},
        )
        assert r_txt.status_code == 422
        assert r_txt.json()["error"]["code"] == "INVALID_IMAGE"

        # GIF rejected -> 422 UNSUPPORTED_IMAGE_TYPE
        gif_buf = io.BytesIO()
        Image.new("RGB", (64, 64), (100, 100, 100)).save(gif_buf, format="GIF")
        r_gif = client.post(
            "/api/face-analysis",
            headers=op_hdr,
            files={"photo": ("anim.gif", gif_buf.getvalue(), "image/gif")},
        )
        assert r_gif.status_code == 422
        assert r_gif.json()["error"]["code"] == "UNSUPPORTED_IMAGE_TYPE"

        # WebP rejected -> 422
        webp_buf = io.BytesIO()
        Image.new("RGB", (64, 64), (100, 100, 100)).save(webp_buf, format="WEBP")
        r_webp = client.post(
            "/api/face-analysis",
            headers=op_hdr,
            files={"photo": ("pic.webp", webp_buf.getvalue(), "image/webp")},
        )
        assert r_webp.status_code == 422
        assert r_webp.json()["error"]["code"] == "UNSUPPORTED_IMAGE_TYPE"

        # Truncated JPEG -> 422
        full_jpg = _textured_rgb_bytes(fmt="JPEG")
        r_trunc = client.post(
            "/api/face-analysis",
            headers=op_hdr,
            files={"photo": ("trunc.jpg", full_jpg[: len(full_jpg) // 3], "image/jpeg")},
        )
        assert r_trunc.status_code == 422
        assert r_trunc.json()["error"]["code"] == "INVALID_IMAGE"

        # Oversize streamed (>1 MB) -> 413 IMAGE_TOO_LARGE
        oversize = b"\xff\xd8\xff\xe0" + (b"0" * (1024 * 1024 + 512))
        r_big = client.post(
            "/api/face-analysis",
            headers=op_hdr,
            files={"photo": ("big.jpg", oversize, "image/jpeg")},
        )
        assert r_big.status_code == 413
        assert r_big.json()["error"]["code"] == "IMAGE_TOO_LARGE"

        # Pixel bomb (>500_000 pixels) -> 422 IMAGE_DIMENSIONS_TOO_LARGE
        bomb_buf = io.BytesIO()
        Image.new("RGB", (800, 800), (200, 200, 200)).save(bomb_buf, format="PNG")
        r_bomb = client.post(
            "/api/face-analysis",
            headers=op_hdr,
            files={"photo": ("bomb.png", bomb_buf.getvalue(), "image/png")},
        )
        assert r_bomb.status_code == 422
        assert r_bomb.json()["error"]["code"] == "IMAGE_DIMENSIONS_TOO_LARGE"

        # RGBA PNG, grayscale PNG, CMYK JPEG all normalize cleanly
        for idx, (fmt, mode, name) in enumerate(
            [
                ("PNG", "RGBA", "alpha.png"),
                ("PNG", "L", "gray.png"),
                ("JPEG", "CMYK", "cmyk.jpg"),
            ]
        ):
            raw = _textured_rgb_bytes(width=300, height=300, fmt=fmt, mode=mode, seed_offset=idx * 5)
            r_mode = client.post(
                "/api/face-analysis",
                headers=op_hdr,
                files={"photo": (name, raw, "image/png" if fmt == "PNG" else "image/jpeg")},
            )
            assert r_mode.status_code == 200, r_mode.text
            assert r_mode.json()["can_enroll"] is True

        # EXIF Orientation 6 rotates 400x260 -> 260x400 and strips EXIF/GPS on stored encrypted file
        exif_jpg = _textured_rgb_bytes(
            width=400,
            height=260,
            fmt="JPEG",
            orientation=6,
            gps_ifd=True,
        )
        reg = client.post(
            "/api/persons/register",
            headers=op_hdr,
            files={"photo": ("exif_marker_filename.jpg", exif_jpg, "image/jpeg")},
            data={
                "case_ref": "EXIF-001",
                "display_name": "Exif Oriented Subject",
                "case_type": "other",
                "authorization_confirmed": "true",
            },
        )
        assert reg.status_code == 201, reg.text
        reg_json = reg.json()
        assert reg_json["analysis"]["image"] == {"width": 260, "height": 400}

        ref_resp = client.get(f"/api/persons/{reg_json['person']['id']}/reference-image", headers=op_hdr)
        assert ref_resp.status_code == 200
        assert ref_resp.headers["content-type"] == "image/jpeg"
        assert ref_resp.headers["cache-control"] == "no-store"
        assert ref_resp.headers["x-content-type-options"] == "nosniff"
        stored_pil = Image.open(io.BytesIO(ref_resp.content))
        assert stored_pil.size == (260, 400)
        assert len(stored_pil.getexif()) == 0
        assert b"SecretCameraMake" not in ref_resp.content

        thumb_resp = client.get(f"/api/persons/{reg_json['person']['id']}/thumbnail", headers=op_hdr)
        assert thumb_resp.status_code == 200
        assert max(Image.open(io.BytesIO(thumb_resp.content)).size) <= 128

    engine.dispose()


def test_quality_rules_and_warning_acknowledgement(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    scenario: dict[str, Any] = {"mode": "normal"}

    def _handler(bgr: np.ndarray) -> dict[str, Any]:
        mode = scenario["mode"]
        h, w = bgr.shape[:2]
        cx, cy = w / 2.0, h / 2.0
        good_lm = [(cx - 24, cy - 20), (cx + 24, cy - 20), (cx, cy + 4), (cx - 20, cy + 32), (cx + 20, cy + 32)]
        if mode == "no_face":
            return {"faces": []}
        if mode == "multi_prominent":
            return {
                "faces": [
                    {"bbox": (40, 40, 180, 180), "det_score": 0.95, "landmarks": good_lm},
                    {"bbox": (190, 40, 310, 170), "det_score": 0.91, "landmarks": good_lm},
                ]
            }
        if mode == "bg_tiny":
            return {
                "faces": [
                    {"bbox": (cx - 75, cy - 75, cx + 75, cy + 75), "det_score": 0.95, "landmarks": good_lm},
                    {"bbox": (5, 5, 25, 25), "det_score": 0.85, "landmarks": good_lm},
                ]
            }
        if mode == "small_face":
            return {"faces": [{"bbox": (cx - 25, cy - 25, cx + 25, cy + 25), "det_score": 0.92, "landmarks": good_lm}]}
        if mode == "low_score":
            return {"faces": [{"bbox": (cx - 70, cy - 70, cx + 70, cy + 70), "det_score": 0.45, "landmarks": good_lm}]}
        if mode == "border_and_yaw":
            skewed_lm = [(cx - 24, cy - 20), (cx + 24, cy - 20), (cx + 25, cy + 4), (cx - 20, cy + 32), (cx + 20, cy + 32)]
            return {"faces": [{"bbox": (0, 20, 150, 170), "det_score": 0.95, "landmarks": skewed_lm}]}
        if mode == "bad_emb":
            bad = np.full(512, 0.5 / np.sqrt(512), dtype=np.float32)  # Norm = 0.5
            return {"embedding": bad}
        if mode == "bad_emb_nan":
            bad = _unit_vec(7)
            bad[0] = np.nan
            return {"embedding": bad}
        if mode == "bad_emb_dim":
            return {"embedding": _unit_vec(9, dim=128)}
        if mode == "blur":
            # Smooth center crop below Laplacian sharpness cutoff (40.0)
            return {"aligned_bgr": np.full((112, 112, 3), 128, dtype=np.uint8)}
        if mode == "dark":
            dark_crop = np.full((112, 112, 3), 18, dtype=np.uint8)
            dark_crop[::4, ::4] = 45
            return {"aligned_bgr": dark_crop}
        if mode == "bright":
            bright_crop = np.full((112, 112, 3), 240, dtype=np.uint8)
            bright_crop[::4, ::4] = 215
            return {"aligned_bgr": bright_crop}
        return {}

    app, engine, SessionLocal, settings, _fake = _make_biometric_ctx(
        tmp_path, monkeypatch, handler=_handler, rate_limit=50
    )
    img_bytes = _textured_rgb_bytes(width=340, height=340)

    with TestClient(app) as client:
        op_hdr = auth_header(client, "operator", "operator123")

        for mode_name, expected_code in (
            ("no_face", "NO_FACE_DETECTED"),
            ("multi_prominent", "MULTIPLE_FACES"),
            ("small_face", "FACE_TOO_SMALL"),
            ("low_score", "LOW_DETECTION_CONFIDENCE"),
            ("bad_emb", "INVALID_EMBEDDING"),
            ("bad_emb_nan", "INVALID_EMBEDDING"),
            ("bad_emb_dim", "INVALID_EMBEDDING"),
        ):
            scenario["mode"] = mode_name
            res = client.post(
                "/api/face-analysis",
                headers=op_hdr,
                files={"photo": ("test.jpg", img_bytes, "image/jpeg")},
            )
            assert res.status_code == 200
            body = res.json()
            assert body["can_enroll"] is False
            assert expected_code in {f["code"] for f in body["hard_failures"]}

            reg = client.post(
                "/api/persons/register",
                headers=op_hdr,
                files={"photo": ("test.jpg", img_bytes, "image/jpeg")},
                data={
                    "case_ref": f"FAIL-{mode_name}",
                    "display_name": "Failure Case",
                    "case_type": "other",
                    "authorization_confirmed": "true",
                },
            )
            assert reg.status_code == 422
            assert reg.json()["error"]["code"] == expected_code

        with SessionLocal() as db:
            assert db.scalars(select(Person)).all() == []
            assert db.scalars(select(MediaObject)).all() == []
            assert db.scalars(select(FaceEmbedding)).all() == []
        assert list(settings.storage_reference_faces_dir.iterdir()) == []

        # Warnings pass analysis (can_enroll=True) but register requires acknowledge_warnings=true
        for warn_mode, expected_warn in (
            ("bg_tiny", "BACKGROUND_FACES_IGNORED"),
            ("border_and_yaw", "FACE_NEAR_BORDER"),
            ("blur", "LOW_SHARPNESS"),
            ("dark", "BRIGHTNESS_OUT_OF_RANGE"),
            ("bright", "BRIGHTNESS_OUT_OF_RANGE"),
        ):
            scenario["mode"] = warn_mode
            an = client.post(
                "/api/face-analysis",
                headers=op_hdr,
                files={"photo": ("warn.jpg", img_bytes, "image/jpeg")},
            )
            assert an.status_code == 200
            assert an.json()["can_enroll"] is True
            assert expected_warn in {w["code"] for w in an.json()["warnings"]}

            blocked = client.post(
                "/api/persons/register",
                headers=op_hdr,
                files={"photo": ("warn.jpg", img_bytes, "image/jpeg")},
                data={
                    "case_ref": f"WARN-{warn_mode}",
                    "display_name": "Warn Case",
                    "case_type": "criminal",
                    "authorization_confirmed": "true",
                    "acknowledge_warnings": "false",
                },
            )
            assert blocked.status_code == 422
            assert blocked.json()["error"]["code"] == "QUALITY_WARNINGS_NOT_ACKNOWLEDGED"
            assert blocked.json()["error"]["warnings"]

            ok = client.post(
                "/api/persons/register",
                headers=op_hdr,
                files={"photo": ("warn.jpg", img_bytes, "image/jpeg")},
                data={
                    "case_ref": f"WARN-{warn_mode}",
                    "display_name": "Warn Case",
                    "case_type": "criminal",
                    "authorization_confirmed": "true",
                    "acknowledge_warnings": "true",
                },
            )
            assert ok.status_code == 201

    engine.dispose()


def test_rbac_encryption_search_reenrollment_rollback_and_leakage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    vec_a = _unit_vec(101)
    vec_b = _unit_vec(202)
    current_vec = {"vec": vec_a}

    def _handler(_bgr: np.ndarray) -> dict[str, Any]:
        return {"embedding": current_vec["vec"]}

    app, engine, SessionLocal, settings, fake_engine = _make_biometric_ctx(
        tmp_path, monkeypatch, handler=_handler
    )

    secret_note = "CONFIDENTIAL_NOTE_TOKEN_7788"
    secret_name = "SENSITIVE_PERSON_NAME_9911"
    secret_filename = "SECRET_UPLOAD_FILENAME_4422.png"

    with caplog.at_level(logging.DEBUG):
        with TestClient(app) as client:
            # Unauthenticated checks
            assert client.get("/api/persons").status_code == 401
            assert client.get("/api/persons/1/reference-image").status_code == 401
            assert client.get("/api/persons/1/thumbnail").status_code == 401
            assert client.post("/api/face-engine/warmup").status_code == 401
            assert client.get("/storage/reference_faces/fake.bin").status_code == 404

            op_hdr = auth_header(client, "operator", "operator123")
            admin_hdr = auth_header(client, "admin", "admin123")

            # Operator cannot warmup; admin can
            assert client.post("/api/face-engine/warmup", headers=op_hdr).status_code == 403
            warm = client.post("/api/face-engine/warmup", headers=admin_hdr)
            assert warm.status_code == 200
            assert warm.json()["state"] == "ready"

            # Profile-only creation -> not_enrolled
            p_only = client.post(
                "/api/persons",
                headers=op_hdr,
                json={"case_ref": "CASE_50.LITERAL", "display_name": "Wildcard 50% _ Literal", "case_type": "other"},
            )
            assert p_only.status_code == 201
            assert p_only.json()["enrollment_status"] == "not_enrolled"

            img1 = _textured_rgb_bytes(width=320, height=320, fmt="PNG", seed_offset=1)
            img2 = _textured_rgb_bytes(width=320, height=320, fmt="PNG", seed_offset=99)

            # Missing authorization_confirmed -> 422
            no_auth = client.post(
                "/api/persons/register",
                headers=op_hdr,
                files={"photo": (secret_filename, img1, "image/png")},
                data={
                    "case_ref": "PVX-REAL-001",
                    "display_name": secret_name,
                    "case_type": "missing_child",
                    "notes": secret_note,
                    "authorization_confirmed": "false",
                },
            )
            assert no_auth.status_code == 422
            assert no_auth.json()["error"]["code"] == "AUTHORIZATION_REQUIRED"

            # Register valid profile + photo
            created = client.post(
                "/api/persons/register",
                headers=op_hdr,
                files={"photo": (secret_filename, img1, "image/png")},
                data={
                    "case_ref": "PVX-REAL-001",
                    "display_name": secret_name,
                    "case_type": "missing_child",
                    "notes": secret_note,
                    "authorization_confirmed": "true",
                },
            )
            assert created.status_code == 201, created.text
            p1_id = created.json()["person"]["id"]

            # Case-insensitive duplicate case_ref blocked
            dup = client.post(
                "/api/persons/register",
                headers=op_hdr,
                files={"photo": ("other.png", img2, "image/png")},
                data={
                    "case_ref": "pvx-real-001",
                    "display_name": "Duplicate Attempt",
                    "case_type": "other",
                    "authorization_confirmed": "true",
                },
            )
            assert dup.status_code == 409
            assert dup.json()["error"]["code"] == "DUPLICATE_CASE_REF"

            # Immutable case_ref on PATCH
            patch_bad = client.patch(
                f"/api/persons/{p1_id}",
                headers=op_hdr,
                json={"case_ref": "PVX-CHANGED"},
            )
            assert patch_bad.status_code == 422
            assert patch_bad.json()["error"]["code"] == "IMMUTABLE_CASE_REF"

            # SQL LIKE escaping for % and _ in search query
            s_pct = client.get("/api/persons", headers=op_hdr, params={"q": "50% _"})
            assert s_pct.status_code == 200
            assert [item["case_ref"] for item in s_pct.json()["items"]] == ["CASE_50.LITERAL"]

            # Direct hard delete blocked in operational mode (demo exposes simplified DELETE with enroll permission)
            orig_mode = app.state.mobile_runtime.settings.DEPLOYMENT_MODE
            app.state.mobile_runtime.settings.DEPLOYMENT_MODE = "operational"
            try:
                assert client.delete(f"/api/persons/{p1_id}", headers=admin_hdr).status_code == 403
            finally:
                app.state.mobile_runtime.settings.DEPLOYMENT_MODE = orig_mode

            # Verify encryption at rest on disk (no JPEG header, decryptable with BIO key only)
            with SessionLocal() as db:
                media_rows = list(db.scalars(select(MediaObject).where(MediaObject.media_type == "reference_face")).all())
                assert len(media_rows) == 1
                assert media_rows[0].original_filename is None
                disk_path = settings.storage_reference_faces_dir / media_rows[0].storage_key
                raw_disk = disk_path.read_bytes()
                assert not raw_disk.startswith(b"\xff\xd8")
                decrypted_jpg = decrypt_biometric_bytes(raw_disk, settings)
                assert decrypted_jpg.startswith(b"\xff\xd8\xff")
                with pytest.raises(Exception):
                    Fernet(settings.SECRETS_ENCRYPTION_KEY.encode("utf-8")).decrypt(raw_disk)

                emb_row = db.scalar(select(FaceEmbedding).where(FaceEmbedding.person_id == p1_id))
                assert emb_row is not None
                assert not emb_row.vector_data.startswith(b"\x00\x00")
                assert len(emb_row.vector_data) != 512 * 4

                # Partial unique index prevents two active FaceEmbeddings for the same person
                second_active = FaceEmbedding(
                    person_id=p1_id,
                    source_media_id=media_rows[0].id,
                    model_name="buffalo_l/w600k_r50",
                    model_version="buffalo_l-fake00000001",
                    dimension=512,
                    detector_name="det",
                    detector_version="v1",
                    alignment_spec="arcface_112x112_5pt_similarity",
                    embedding_normalization="L2",
                    similarity_metric="cosine",
                    vector_data=encrypt_embedding_vector(vec_a.tobytes(), 512, settings),
                    is_active=True,
                )
                db.add(second_active)
                with pytest.raises(IntegrityError):
                    db.flush()
                db.rollback()

            # Atomic rollback on simulated DB failure during register -> zero extra rows & zero leftover files
            before_files = set(p.name for p in settings.storage_reference_faces_dir.iterdir())
            orig_commit = SessionLocal

            def _failing_write(*_args, **_kwargs):
                raise RuntimeError("Simulated DB flush error")

            monkeypatch.setattr("app.services.person_service.record_audit_log", _failing_write)
            with pytest.raises(RuntimeError, match="Simulated DB flush error"):
                client.post(
                    "/api/persons/register",
                    headers=op_hdr,
                    files={"photo": ("rb.png", img2, "image/png")},
                    data={
                        "case_ref": "ROLLBACK-TEST",
                        "display_name": "Should Rollback",
                        "case_type": "other",
                        "authorization_confirmed": "true",
                    },
                )
            monkeypatch.undo()
            monkeypatch.setenv("TESTING", "1")
            assert set(p.name for p in settings.storage_reference_faces_dir.iterdir()) == before_files
            with SessionLocal() as db:
                assert db.scalar(select(Person).where(Person.case_ref == "ROLLBACK-TEST")) is None

            # Duplicate/similar profile warning on another person (same image & same embedding)
            r_dup_warn = client.post(
                "/api/persons/register",
                headers=op_hdr,
                files={"photo": ("same.png", img1, "image/png")},
                data={
                    "case_ref": "PVX-REAL-002",
                    "display_name": "Other Person Profile",
                    "case_type": "other",
                    "authorization_confirmed": "true",
                },
            )
            assert r_dup_warn.status_code == 422
            warn_codes = {w["code"] for w in r_dup_warn.json()["error"]["warnings"]}
            assert "SAME_IMAGE_OTHER_PERSON" in warn_codes
            assert "SIMILAR_PROFILE_WARNING" in warn_codes
            assert any(
                "not a probability; human review required" in w["message"]
                for w in r_dup_warn.json()["error"]["warnings"]
            )

            # Re-enrollment rules on PVX-REAL-001
            r_no_rep = client.post(
                f"/api/persons/{p1_id}/enroll",
                headers=op_hdr,
                files={"photo": ("img2.png", img2, "image/png")},
                data={"authorization_confirmed": "true"},
            )
            assert r_no_rep.status_code == 409
            assert r_no_rep.json()["error"]["code"] == "ALREADY_ENROLLED"

            r_short_reason = client.post(
                f"/api/persons/{p1_id}/enroll",
                headers=op_hdr,
                files={"photo": ("img2.png", img2, "image/png")},
                data={"authorization_confirmed": "true", "replace": "true", "replace_reason": "bad"},
            )
            assert r_short_reason.status_code == 422
            assert r_short_reason.json()["error"]["code"] == "REPLACE_REASON_REQUIRED"

            r_same_img = client.post(
                f"/api/persons/{p1_id}/enroll",
                headers=op_hdr,
                files={"photo": ("img1.png", img1, "image/png")},
                data={"authorization_confirmed": "true", "replace": "true", "replace_reason": "Valid reason text"},
            )
            assert r_same_img.status_code == 409
            assert r_same_img.json()["error"]["code"] == "SAME_IMAGE_AS_CURRENT"

            current_vec["vec"] = vec_b
            r_reenroll = client.post(
                f"/api/persons/{p1_id}/enroll",
                headers=op_hdr,
                files={"photo": ("img2.png", img2, "image/png")},
                data={
                    "authorization_confirmed": "true",
                    "replace": "true",
                    "replace_reason": "Updated frontal photo",
                },
            )
            assert r_reenroll.status_code == 200
            assert r_reenroll.json()["person"]["replace_count"] == 1
            with SessionLocal() as db:
                all_embs = list(db.scalars(select(FaceEmbedding).where(FaceEmbedding.person_id == p1_id)).all())
                assert len(all_embs) == 2
                assert sum(1 for e in all_embs if e.is_active) == 1
                old_emb = [e for e in all_embs if not e.is_active][0]
                new_emb = [e for e in all_embs if e.is_active][0]
                old_media = db.scalar(select(MediaObject).where(MediaObject.id == old_emb.source_media_id))
                new_media = db.scalar(select(MediaObject).where(MediaObject.id == new_emb.source_media_id))
                assert old_media is not None and old_media.is_active is False
                assert new_media is not None and new_media.is_active is True
                assert len(list(settings.storage_reference_faces_dir.iterdir())) == 2  # Old file kept

            # Deactivate preserves biometric data and blocks re-enroll; reactivate unlocks
            deact = client.post(
                f"/api/persons/{p1_id}/deactivate",
                headers=op_hdr,
                json={"reason": "Case temporarily closed"},
            )
            assert deact.status_code == 200
            assert deact.json()["status"] == "inactive"
            assert deact.json()["has_reference_image"] is True

            blocked_inactive = client.post(
                f"/api/persons/{p1_id}/enroll",
                headers=op_hdr,
                files={"photo": ("img1.png", img1, "image/png")},
                data={"authorization_confirmed": "true", "replace": "true", "replace_reason": "Attempt while inactive"},
            )
            assert blocked_inactive.status_code == 409
            assert blocked_inactive.json()["error"]["code"] == "PERSON_INACTIVE"

            react = client.post(f"/api/persons/{p1_id}/reactivate", headers=op_hdr)
            assert react.status_code == 200
            assert react.json()["status"] == "active"

            # Trigger needs_reenrollment dynamically when engine model version updates
            fake_engine.model_version = "buffalo_l-upgraded-v2"
            app.state.mobile_runtime.face_engine._meta["model_version"] = "buffalo_l-upgraded-v2"
            detail_after_upgrade = client.get(f"/api/persons/{p1_id}", headers=op_hdr).json()
            assert detail_after_upgrade["enrollment_status"] == "needs_reenrollment"

            # Fetch full reference image (triggers reference_image_viewed audit) + check response hygiene
            ref_view = client.get(f"/api/persons/{p1_id}/reference-image", headers=op_hdr)
            assert ref_view.status_code == 200
            assert ref_view.headers["cache-control"] == "no-store"

            # Ensure response does not leak raw vectors, keys, paths, or 'identity confirmed' claims
            dumped = json.dumps(detail_after_upgrade)
            assert "vector_data" not in dumped
            assert settings.BIOMETRIC_ENCRYPTION_KEY not in dumped
            assert str(tmp_path) not in dumped
            assert "identity confirmed" not in dumped.lower()

            # Reference view audit entry created and no PII/filenames/notes/vectors in AuditLog or logs
            with SessionLocal() as db:
                audits = list(db.scalars(select(AuditLog)).all())
                assert any(a.action == "reference_image_viewed" for a in audits)
                for a in audits:
                    details_txt = json.dumps(a.details or {})
                    assert secret_name not in details_txt
                    assert secret_note not in details_txt
                    assert secret_filename not in details_txt
                    assert settings.BIOMETRIC_ENCRYPTION_KEY not in details_txt
                    assert "vector_data" not in details_txt

    log_blob = "\n".join(rec.getMessage() for rec in caplog.records)
    assert secret_name not in log_blob
    assert secret_note not in log_blob
    assert secret_filename not in log_blob
    assert settings.BIOMETRIC_ENCRYPTION_KEY not in log_blob
    assert settings.SECRETS_ENCRYPTION_KEY not in log_blob

    engine.dispose()


def test_face_enrollment_rate_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    app, engine, _sl, _settings, _fake = _make_biometric_ctx(tmp_path, monkeypatch, rate_limit=3)
    img_bytes = _textured_rgb_bytes()

    with TestClient(app) as client:
        op_hdr = auth_header(client, "operator", "operator123")
        for _ in range(3):
            res = client.post(
                "/api/face-analysis",
                headers=op_hdr,
                files={"photo": ("rl.jpg", img_bytes, "image/jpeg")},
            )
            assert res.status_code == 200

        blocked = client.post(
            "/api/face-analysis",
            headers=op_hdr,
            files={"photo": ("rl.jpg", img_bytes, "image/jpeg")},
        )
        assert blocked.status_code == 429
        assert blocked.json()["error"]["code"] == "RATE_LIMITED"

    engine.dispose()


def _assert_no_biometric_or_secret_leaks(obj: Any, *, forbidden_strings: list[str], path: str = "$") -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            assert k not in {"vector_data", "storage_key", "file_path", "original_filename"}, (
                f"Forbidden key {k!r} at {path}"
            )
            if k in {"vector", "embedding"} and isinstance(v, list):
                pytest.fail(f"Raw embedding array leaked at {path}.{k}")
            _assert_no_biometric_or_secret_leaks(v, forbidden_strings=forbidden_strings, path=f"{path}.{k}")
    elif isinstance(obj, list):
        if len(obj) >= 64 and all(isinstance(x, (int, float)) for x in obj):
            pytest.fail(f"Large numeric array (likely embedding vector) leaked at {path}")
        for idx, item in enumerate(obj):
            _assert_no_biometric_or_secret_leaks(item, forbidden_strings=forbidden_strings, path=f"{path}[{idx}]")
    elif isinstance(obj, str):
        for s in forbidden_strings:
            if s and s in obj:
                pytest.fail(f"Forbidden substring {s!r} leaked at {path}: {obj!r}")
        if obj.endswith(".bin"):
            pytest.fail(f"Storage filename .bin leaked at {path}: {obj!r}")


def test_false_content_length_streaming_cap():
    import asyncio
    from fastapi import UploadFile
    from starlette.datastructures import Headers
    from app.errors import AppError
    from app.services.image_intake import stream_image_upload_bytes

    payload = b"x" * (1024 * 1024 + 256)
    upload = UploadFile(
        file=io.BytesIO(payload),
        filename="lie.jpg",
        headers=Headers({"content-length": "100", "content-type": "image/jpeg"}),
    )
    with pytest.raises(AppError) as exc_info:
        asyncio.run(stream_image_upload_bytes(upload, max_mb=1))
    assert exc_info.value.status_code == 413
    assert exc_info.value.code == "IMAGE_TOO_LARGE"


def test_pagination_filters_app_restart_file_write_rollback_and_full_leakage_scan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    vecs = {i: _unit_vec(300 + i) for i in range(10)}
    counter = {"idx": 0}

    def _handler(_bgr: np.ndarray) -> dict[str, Any]:
        counter["idx"] += 1
        return {"embedding": vecs[counter["idx"] % 10]}

    app, engine, SessionLocal, settings, _fake = _make_biometric_ctx(
        tmp_path, monkeypatch, handler=_handler, rate_limit=50
    )
    secret_file = "CLIENT_REAL_NAME_LEAK_GUARD.png"
    forbidden = [
        settings.BIOMETRIC_ENCRYPTION_KEY,
        settings.SECRETS_ENCRYPTION_KEY,
        str(tmp_path),
        secret_file,
    ]
    scanned_responses: list[Any] = []

    with TestClient(app) as client:
        # Exhaustive 401 checks without token
        for method, ep in (
            ("POST", "/api/face-analysis"),
            ("POST", "/api/persons"),
            ("POST", "/api/persons/register"),
            ("POST", "/api/persons/1/enroll"),
            ("GET", "/api/persons"),
            ("GET", "/api/persons/1"),
            ("PATCH", "/api/persons/1"),
            ("POST", "/api/persons/1/deactivate"),
            ("POST", "/api/persons/1/reactivate"),
            ("GET", "/api/persons/1/reference-image"),
            ("GET", "/api/persons/1/thumbnail"),
            ("POST", "/api/face-engine/warmup"),
        ):
            r = client.request(method, ep)
            assert r.status_code == 401, f"{method} {ep} returned {r.status_code}"

        op_hdr = auth_header(client, "operator", "operator123")
        img_a = _textured_rgb_bytes(width=320, height=320, fmt="PNG", seed_offset=11)
        img_b = _textured_rgb_bytes(width=320, height=320, fmt="PNG", seed_offset=22)

        # Create 2 profile-only records and 3 enrolled records across case types
        p_only = client.post(
            "/api/persons",
            headers=op_hdr,
            json={"case_ref": "PAG-ONLY-1", "display_name": "Profile Only One", "case_type": "other"},
        )
        assert p_only.status_code == 201
        p_only_id = p_only.json()["id"]
        scanned_responses.append(p_only.json())

        # 404 when no reference image exists
        assert client.get(f"/api/persons/{p_only_id}/reference-image", headers=op_hdr).status_code == 404
        assert client.get(f"/api/persons/{p_only_id}/thumbnail", headers=op_hdr).status_code == 404

        enrolled_ids: list[int] = []
        for idx, (ref, ctype, raw_img) in enumerate(
            [
                ("PAG-MC-1", "missing_child", img_a),
                ("PAG-CR-2", "criminal", img_b),
                ("PAG-OT-3", "other", _textured_rgb_bytes(width=320, height=320, fmt="PNG", seed_offset=33)),
                ("PAG-CR-4", "criminal", _textured_rgb_bytes(width=320, height=320, fmt="PNG", seed_offset=44)),
            ]
        ):
            res = client.post(
                "/api/persons/register",
                headers=op_hdr,
                files={"photo": (secret_file, raw_img, "image/png")},
                data={
                    "case_ref": ref,
                    "display_name": f"Subject {idx}",
                    "case_type": ctype,
                    "authorization_confirmed": "true",
                    "acknowledge_warnings": "true",
                },
            )
            assert res.status_code == 201, res.text
            scanned_responses.append(res.json())
            enrolled_ids.append(res.json()["person"]["id"])

        # Deactivate one criminal record
        deact = client.post(
            f"/api/persons/{enrolled_ids[1]}/deactivate",
            headers=op_hdr,
            json={"reason": "Filter verification"},
        )
        assert deact.status_code == 200
        scanned_responses.append(deact.json())

        # Pagination check (5 total profiles, page_size=2 -> 2, 2, 1)
        pg1 = client.get("/api/persons", headers=op_hdr, params={"page": 1, "page_size": 2})
        pg2 = client.get("/api/persons", headers=op_hdr, params={"page": 2, "page_size": 2})
        pg3 = client.get("/api/persons", headers=op_hdr, params={"page": 3, "page_size": 2})
        assert pg1.json()["total"] == 5
        assert len(pg1.json()["items"]) == 2
        assert len(pg2.json()["items"]) == 2
        assert len(pg3.json()["items"]) == 1
        scanned_responses.extend([pg1.json(), pg2.json(), pg3.json()])

        # Filters check
        f_inactive = client.get("/api/persons", headers=op_hdr, params={"status": "inactive"}).json()
        assert [i["case_ref"] for i in f_inactive["items"]] == ["PAG-CR-2"]
        f_not_enr = client.get("/api/persons", headers=op_hdr, params={"enrollment_status": "not_enrolled"}).json()
        assert [i["case_ref"] for i in f_not_enr["items"]] == ["PAG-ONLY-1"]
        f_mc = client.get("/api/persons", headers=op_hdr, params={"case_type": "missing_child"}).json()
        assert [i["case_ref"] for i in f_mc["items"]] == ["PAG-MC-1"]

        # Thumbnail does not emit reference_image_viewed audit row
        with SessionLocal() as db:
            before_views = sum(1 for a in db.scalars(select(AuditLog)).all() if a.action == "reference_image_viewed")
        t_resp = client.get(f"/api/persons/{enrolled_ids[0]}/thumbnail", headers=op_hdr)
        assert t_resp.status_code == 200
        with SessionLocal() as db:
            after_views = sum(1 for a in db.scalars(select(AuditLog)).all() if a.action == "reference_image_viewed")
        assert after_views == before_views

        # File-write failure leaves 0 DB rows
        with SessionLocal() as db:
            before_persons = len(db.scalars(select(Person)).all())
            before_media = len(db.scalars(select(MediaObject)).all())
            before_embs = len(db.scalars(select(FaceEmbedding)).all())

        orig_open = Path.open

        def _fail_temp_open(self_path: Path, *args: Any, **kwargs: Any):
            if ".tmp-" in self_path.name:
                raise OSError("Simulated disk full")
            return orig_open(self_path, *args, **kwargs)

        monkeypatch.setattr(Path, "open", _fail_temp_open)
        r_io_err = client.post(
            "/api/persons/register",
            headers=op_hdr,
            files={"photo": (secret_file, img_a, "image/png")},
            data={
                "case_ref": "IO-ERR-01",
                "display_name": "Should Not Persist",
                "case_type": "other",
                "authorization_confirmed": "true",
                "acknowledge_warnings": "true",
            },
        )
        monkeypatch.undo()
        monkeypatch.setenv("TESTING", "1")
        assert r_io_err.status_code == 500
        assert r_io_err.json()["error"]["code"] == "BIOMETRIC_STORAGE_ERROR"
        scanned_responses.append(r_io_err.json())

        with SessionLocal() as db:
            assert len(db.scalars(select(Person)).all()) == before_persons
            assert len(db.scalars(select(MediaObject)).all()) == before_media
            assert len(db.scalars(select(FaceEmbedding)).all()) == before_embs

        # Collect analysis, health, error, update, reactivate payloads for recursive leak scan
        an_resp = client.post(
            "/api/face-analysis",
            headers=op_hdr,
            files={"photo": (secret_file, img_a, "image/png")},
        )
        scanned_responses.append(an_resp.json())
        scanned_responses.append(client.get("/api/system/health").json())
        scanned_responses.append(client.get(f"/api/persons/{enrolled_ids[0]}", headers=op_hdr).json())
        scanned_responses.append(
            client.patch(
                f"/api/persons/{enrolled_ids[0]}",
                headers=op_hdr,
                json={"notes": "Updated safe note"},
            ).json()
        )
        scanned_responses.append(client.post(f"/api/persons/{enrolled_ids[1]}/reactivate", headers=op_hdr).json())

        for payload in scanned_responses:
            _assert_no_biometric_or_secret_leaks(payload, forbidden_strings=forbidden)

    engine.dispose()

    # App restart survival: new FastAPI instance + SQLite engine reads persisted enrolled profile & decrypts image
    fake_2 = FakeFaceEngine(handler=_handler)
    app_2 = create_app(custom_settings=settings, testing_fake_face_engine=fake_2)
    engine_2 = build_engine(settings.DATABASE_URL)
    SL2 = sessionmaker(bind=engine_2, autoflush=False, autocommit=False, expire_on_commit=False)

    def _override_2():
        db = SL2()
        try:
            yield db
        finally:
            db.close()

    app_2.dependency_overrides[get_db] = _override_2
    with TestClient(app_2) as client_2:
        op_hdr_2 = auth_header(client_2, "operator", "operator123")
        admin_hdr_2 = auth_header(client_2, "admin", "admin123")
        detail_before_warm = client_2.get(f"/api/persons/{enrolled_ids[0]}", headers=op_hdr_2)
        assert detail_before_warm.status_code == 200
        assert detail_before_warm.json()["enrollment_status"] == "unknown (engine not loaded)"

        assert client_2.post("/api/face-engine/warmup", headers=admin_hdr_2).status_code == 200
        detail_2 = client_2.get(f"/api/persons/{enrolled_ids[0]}", headers=op_hdr_2)
        assert detail_2.status_code == 200
        assert detail_2.json()["enrollment_status"] == "enrolled"
        ref_2 = client_2.get(f"/api/persons/{enrolled_ids[0]}/reference-image", headers=op_hdr_2)
        assert ref_2.status_code == 200
        assert ref_2.content.startswith(b"\xff\xd8\xff")
    engine_2.dispose()
