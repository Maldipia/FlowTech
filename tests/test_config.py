from pathlib import Path

import pytest
import yaml

from tygflow import config
from tygflow.errors import ConfigError


def test_all_six_brands_load_and_are_isolated():
    for bid in config.BRAND_IDS:
        b = config.load_brand(bid)
        assert b.id == bid and b.dir.name == bid
        assert b.hook_keywords


def test_known_ctas_and_ask_pia_gaps():
    assert config.load_brand("sb").cta == "LEGIT. FRESH. YOURS."
    assert config.load_brand("tgb").cta == "10% monthly, pwede na!"
    for bid in ("mhc", "yani", "luntian", "aster"):
        assert config.load_brand(bid).cta is None


def test_platforms_load_with_limits():
    r = config.load_platforms()
    assert r.platforms["instagram_reels"]["hashtags"]["max"] == 5
    assert r.platforms["threads"]["hashtags"]["max"] == 1
    assert r.frame("9:16") == (1080, 1920)
    assert r.frame("4:5") == (1080, 1350)


def test_unknown_brand_rejected():
    with pytest.raises(ConfigError):
        config.load_brand("nope")


def _raw(bid="sb"):
    return yaml.safe_load((config.project_root() / "brands" / bid / "brand.yaml").read_text())


def test_brand_folder_must_hold_its_own_config():
    raw = _raw("sb")
    raw["id"] = "tgb"
    with pytest.raises(ConfigError, match="isolated"):
        config.validate_brand("sb", raw)


def test_secret_keys_are_refused_in_brand_yaml():
    raw = _raw()
    raw["fb_page_token"] = "x"
    with pytest.raises(ConfigError, match="secret"):
        config.validate_brand("sb", raw)


def test_bad_accent_and_caption_position():
    raw = _raw()
    raw["accent"] = "orange"
    with pytest.raises(ConfigError):
        config.validate_brand("sb", raw)
    raw = _raw()
    raw["caption_style"]["position"] = "bottom-ish"
    with pytest.raises(ConfigError):
        config.validate_brand("sb", raw)


def _opts(tmp_path, **kw):
    d = dict(brand="sb", clips_dir=tmp_path)
    d.update(kw)
    return config.RunOptions(**d)


def test_validate_run_ok(tmp_path):
    config.validate_run(_opts(tmp_path), config.load_brand("sb"), config.load_platforms())


@pytest.mark.parametrize("kw,match", [
    ({"style": "vlog"}, "edit style"),
    ({"grade": "sepia"}, "grade"),
    ({"format": "3:2"}, "format"),
    ({"length": 20}, "length"),
    ({"after_render": "metricool"}, "Phase 2"),
    ({"grade": "brand"}, "LUT"),
])
def test_validate_run_rejects(tmp_path, kw, match):
    with pytest.raises(ConfigError, match=match):
        config.validate_run(_opts(tmp_path, **kw), config.load_brand("sb"), config.load_platforms())


def test_end_card_without_cta_asks_pia(tmp_path):
    with pytest.raises(ConfigError, match="ASK PIA"):
        config.validate_run(_opts(tmp_path, brand="mhc"), config.load_brand("mhc"), config.load_platforms())
    config.validate_run(_opts(tmp_path, brand="mhc", end_card=False), config.load_brand("mhc"),
                        config.load_platforms())


def test_sheet_id_from_env(monkeypatch):
    monkeypatch.setenv("FLOW_SHEET_ID_SB", "sheet-123")
    assert config.load_brand("sb").sheet_id == "sheet-123"
