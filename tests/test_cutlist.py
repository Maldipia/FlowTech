import pytest

from tygflow import cutlist
from tygflow.cutlist import Segment


def test_merge_and_subtract():
    assert cutlist.merge([(0, 1), (0.5, 2), (3, 4)]) == [(0, 2), (3, 4)]
    assert cutlist.subtract([(0, 10)], [(2, 3), (5, 6)]) == [(0, 2), (3, 5), (6, 10)]


def test_keep_ranges_cuts_silence_with_padding():
    keeps = cutlist.keep_ranges(10.0, silences=[(3.0, 5.0)], pad=0.1, min_segment=0.5)
    assert keeps == [(0.0, 3.1), (4.9, 10.0)]


def test_leading_and_trailing_silence_fully_removed():
    import math
    keeps = cutlist.keep_ranges(10.0, silences=[(0.0, 1.0), (9.0, math.inf)], pad=0.1)
    assert keeps == [(0.9, 9.1)]


def test_fillers_and_retakes():
    t = {"segments": [
        {"start": 0.0, "end": 2.0, "text": "the price is only", "words": [
            {"start": 0.0, "end": 0.3, "word": "the"}, {"start": 0.4, "end": 0.8, "word": "price"},
            {"start": 0.9, "end": 1.1, "word": "is"}, {"start": 1.2, "end": 1.6, "word": "only"}]},
        {"start": 2.5, "end": 5.0, "text": "um the price is only 4500", "words": [
            {"start": 2.5, "end": 2.8, "word": "um"}]},
        {"start": 5.5, "end": 7.0, "text": "the price is only 4500 pesos", "words": []},
    ]}
    assert cutlist.filler_ranges(t, ["um", "uh"]) == [(2.5, 2.8)]
    # segment 1 retake of 0 is not exact ("um" first) but segment 1 vs 2 is
    rr = cutlist.retake_ranges(t)
    assert (2.5, 5.5) in rr


def _durs():
    return {"c01": 25.0, "c02": 25.0, "c03": 25.0}


@pytest.mark.parametrize("target", [15, 30, 45, 60])
def test_length_within_ten_percent_and_no_overlap(target):
    keeps = {c: [(0.0, 6.0), (7.0, 14.0), (15.0, 25.0)] for c in _durs()}
    segs, warns = cutlist.build_edit(list(_durs()), keeps, target=target, end_card=2.5,
                                     hook=("c02", 8.0, 11.0), max_segment=4.0)
    total = sum(s.length for s in segs) + 2.5
    assert abs(total - target) <= target * 0.10
    assert cutlist.check(segs, _durs()) == []
    assert segs[0].role == "hook" and segs[0].rec_in == 0.0
    assert not warns


def test_hook_footage_not_repeated_in_body():
    keeps = {c: [(0.0, 20.0)] for c in _durs()}
    segs, _ = cutlist.build_edit(list(_durs()), keeps, target=30, end_card=2.5, hook=("c01", 5.0, 8.0))
    for s in segs[1:]:
        if s.clip_id == "c01":
            assert s.src_out <= 5.0 or s.src_in >= 8.0


def test_short_footage_warns():
    keeps = {"c01": [(0.0, 5.0)]}
    segs, warns = cutlist.build_edit(["c01"], keeps, target=30, end_card=2.5)
    assert warns and "short" in warns[0]
    assert cutlist.check(segs, {"c01": 5.0}) == []


def test_max_segment_respected():
    keeps = {c: [(0.0, 20.0)] for c in _durs()}
    segs, _ = cutlist.build_edit(list(_durs()), keeps, target=30, max_segment=2.5)
    assert all(s.length <= 2.5 + 1e-6 for s in segs)


def test_check_finds_overlaps_and_gaps():
    bad = [Segment("c01", 0, 3, 0), Segment("c01", 2, 4, 3)]
    assert any("overlap" in p for p in cutlist.check(bad, {"c01": 10}))
    gap = [Segment("c01", 0, 3, 0), Segment("c01", 4, 5, 3.5)]
    assert any("gap" in p for p in cutlist.check(gap, {"c01": 10}))
    oob = [Segment("c01", 8, 12, 0)]
    assert any("bounds" in p for p in cutlist.check(oob, {"c01": 10}))
