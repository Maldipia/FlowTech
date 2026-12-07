import pytest

from tygflow import captions, config, copyrules
from tygflow.cutlist import Segment

RULES = config.load_platforms().platforms
NINE16 = ["instagram_reels", "facebook_reels", "tiktok", "youtube_shorts"]


def test_words_retimed_onto_output_timeline():
    t = {"c01": {"segments": [{"start": 0, "end": 5, "text": "a b c", "words": [
        {"start": 1.0, "end": 1.2, "word": "a"}, {"start": 3.0, "end": 3.2, "word": "b"},
        {"start": 4.5, "end": 4.7, "word": "c"}]}]}}
    segs = [Segment("c01", 2.5, 3.5, rec_in=0.0, role="hook"), Segment("c01", 4.0, 5.0, rec_in=1.0)]
    w = captions.map_words(segs, t)
    assert [x["word"] for x in w] == ["b", "c"]
    assert w[0]["start"] == pytest.approx(0.5)
    assert w[1]["start"] == pytest.approx(1.5)


def test_cues_respect_length_and_do_not_overlap():
    words = [{"word": f"word{i}", "start": i * 0.3, "end": i * 0.3 + 0.25} for i in range(30)]
    cues = captions.build_cues(words, max_chars=20, max_seconds=2.0)
    assert all(len(c.text) <= 20 for c in cues)
    for a, b in zip(cues, cues[1:]):
        assert a.end <= b.start + 1e-9
    srt = captions.to_srt(cues)
    assert srt.startswith("1\n00:00:00,000 --> ")


def test_ass_colour_is_bgr():
    assert captions.ass_color("#FF8A3D") == "&H003D8AFF"


@pytest.mark.parametrize("bid", config.BRAND_IDS)
def test_every_brand_caption_clears_all_916_safe_zones(bid):
    style = config.load_brand(bid).caption_style
    m = captions.safe_margins(RULES, NINE16)
    layout = captions.caption_layout(style, 1080, 1920, m)
    for p in NINE16:
        assert captions.violates_safe_zone(layout, 1080, 1920, RULES[p]["safe_zone"]) == []


def test_safe_zone_violation_detected():
    box = {"box_top": 1700, "box_bottom": 1850, "box_left": 100, "box_right": 1000}
    bad = captions.violates_safe_zone(box, 1080, 1920, RULES["tiktok"]["safe_zone"])
    assert "bottom" in bad and "right" in bad


def test_ass_file_has_brand_style():
    style = config.load_brand("sb").caption_style
    layout = captions.caption_layout(style, 1080, 1920, captions.safe_margins(RULES, NINE16))
    ass = captions.to_ass([captions.Cue(0, 1, "LEGIT {drop}")], style, 1080, 1920, layout)
    assert "PlayResY: 1920" in ass and "Style: Flow,Inter,64" in ass
    assert "{drop}" not in ass   # override braces are neutralised


# ---- post copy (Claude writes it; these checks enforce platform limits)

GOOD_IG = "New Dunk Low just dropped!\nAll sizes, COD nationwide.\nLEGIT. FRESH. YOURS.\nDM us to reserve.\n#SoleBlessing #DunkLow #SneakersPH #LegitCheck #COD"


def test_ig_five_hashtags_ok_six_fails():
    assert copyrules.check_post("instagram_reels", RULES, GOOD_IG) == []
    assert copyrules.check_post("instagram_reels", RULES, GOOD_IG + " #Extra")


def test_threads_one_tag_and_question():
    ok = "Bagong drop: Dunk Low, COD available. Anong size mo? #SneakersPH"
    assert copyrules.check_post("threads", RULES, ok) == []
    probs = copyrules.check_post("threads", RULES, "Bagong drop. #a #b")
    assert any("max 1" in p for p in probs) and any("question" in p for p in probs)
    assert copyrules.check_post("threads", RULES, "x" * 499 + "?" + " #t")  # over 500 chars


def test_youtube_title_and_tag_range():
    text = "Dunk Low unboxing.\nCOD available.\n#SoleBlessing #DunkLow"
    assert copyrules.check_post("youtube_shorts", RULES, text, title="Dunk Low drop | SoleBlessing") == []
    assert copyrules.check_post("youtube_shorts", RULES, text, title="x" * 101)
    assert copyrules.check_post("youtube_shorts", RULES, text)  # no title


def test_tiktok_needs_three_tags_and_hook_first():
    assert copyrules.check_post("tiktok", RULES, "Drop!\n#a #b")
    assert copyrules.check_post("tiktok", RULES, "#a #b #c\nDrop!")
