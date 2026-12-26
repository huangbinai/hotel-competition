"""Smoke verification for offline A3-Ultra hotel head-screen MP4 generator."""
from __future__ import annotations

import hashlib
from pathlib import Path

import av
import yaml
from PIL import Image

from modules.module_a_nav.head_screen import generate_hotel_head_screen as gen


def _md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def test_registry_has_21_aligned_assets() -> None:
    registry = gen.build_registry(gen.DEFAULT_QR, official_review_qr=False)
    names = [s.name for s in registry]
    assert len(names) == 21
    assert len(set(names)) == 21
    exprs = [n for n in names if n.startswith("hotel_expr_")]
    assert set(exprs) == {
        "hotel_expr_neutral", "hotel_expr_smile", "hotel_expr_welcome",
        "hotel_expr_happy", "hotel_expr_love", "hotel_expr_celebrate",
        "hotel_expr_wink", "hotel_expr_guiding", "hotel_expr_listening",
        "hotel_expr_farewell", "hotel_expr_apology",
    }
    assert {n for n in names if n.startswith("hotel_ota_qr_")} == {
        "hotel_ota_qr_zh", "hotel_ota_qr_en", "hotel_ota_qr_ja", "hotel_ota_qr_ko",
    }


def test_ota_copy_respects_review_compliance_flag() -> None:
    default_copy = gen.build_ota_copy(official_review_qr=False)
    assert "查看酒店" in default_copy["zh"].title
    assert "离店后" in default_copy["zh"].sub
    assert "扫码前往评价" not in default_copy["zh"].cta

    official_copy = gen.build_ota_copy(official_review_qr=True)
    assert official_copy["zh"].cta == "扫码前往评价"


def test_encode_mp4_matches_a3u_emoticon_spec(tmp_path: Path) -> None:
    registry = gen.build_registry(gen.DEFAULT_QR, official_review_qr=False)
    spec_map = {s.name: s for s in registry}

    for name in ("hotel_expr_welcome", "hotel_ota_qr_zh"):
        spec = spec_map[name]
        asset_dir = tmp_path / name
        asset_dir.mkdir()
        mp4_path = asset_dir / "emoticon.mp4"
        cover_path = asset_dir / "cover.png"
        yaml_path = asset_dir / "description.yaml"

        hero = gen.encode_mp4(mp4_path, spec)
        hero.resize(gen.COVER_SIZE, Image.Resampling.LANCZOS).save(cover_path, format="PNG")
        digest = gen.file_md5(mp4_path)
        gen.write_description_yaml(yaml_path, spec, digest)

        assert mp4_path.stat().st_size > 10_000
        with av.open(str(mp4_path)) as container:
            assert len(container.streams.video) == 1
            assert len(container.streams.audio) == 0
            v = container.streams.video[0]
            assert v.codec_context.name == "h264"
            assert v.width == 1344
            assert v.height == 608
            assert v.pix_fmt == "yuv420p"
            assert float(v.average_rate) == 30.0
            assert "High" in str(v.codec_context.profile) or str(v.codec_context.profile).lower() == "high"

        with Image.open(cover_path) as cov:
            assert cov.size == (248, 112)

        meta = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        assert meta["name"] == name
        assert meta["total_time"] == spec.duration
        assert meta["md5"] == _md5(mp4_path)
        assert meta["scenes"] == ["normal-emoticon_list"]
        assert meta["usagerights"] == ["AimMaster", "Agent"]
