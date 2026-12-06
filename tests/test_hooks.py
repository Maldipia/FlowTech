from tygflow import hooks


def _t(*segs):
    out = []
    for start, text in segs:
        ws, t = [], start
        for w in text.split():
            ws.append({"start": round(t, 3), "end": round(t + 0.3, 3), "word": w})
            t += 0.35
        out.append({"start": start, "end": round(t, 3), "text": text, "words": ws})
    return {"segments": out}


KW = ["legit", "cod", "price", "pesos", "drop"]
FILL = ["um", "uh"]


def test_price_and_keywords_beat_small_talk():
    clips = [{"id": "c01", "duration": 20.0}]
    t = {"c01": _t((0.0, "hey guys welcome back to the channel"),
                   (8.0, "the price is only 4500 pesos with cod"))}
    ranked = hooks.rank(clips, t, {"c01": []}, keywords=KW, fillers=FILL)
    assert ranked[0].start == 8.0
    assert "price" in ranked[0].reasons


def test_energy_breaks_ties_without_transcript():
    clips = [{"id": "c01", "duration": 10.0}]
    energy = {"c01": [0.1] * 10 + [0.9] * 6 + [0.1] * 4}   # loud at 5..8 s
    ranked = hooks.rank(clips, {}, energy, keywords=KW, fillers=FILL)
    assert 4.0 <= ranked[0].start <= 5.5


def test_filler_start_penalised():
    s_f, _ = hooks.score_window("um legit drop", 0, keywords=KW, fillers=FILL, first_word="um",
                                sentence_start=False)
    s_c, _ = hooks.score_window("legit drop", 0, keywords=KW, fillers=FILL, first_word="legit",
                                sentence_start=False)
    assert s_c > s_f


def test_hooks_only_from_kept_footage():
    clips = [{"id": "c01", "duration": 20.0}]
    t = {"c01": _t((1.0, "the price is 4500 pesos cod"), (8.0, "the price is 4500 pesos cod legit"))}
    ranked = hooks.rank(clips, t, {}, keywords=KW, fillers=FILL, allowed={"c01": [(7.5, 20.0)]})
    assert ranked and all(h.start >= 7.5 for h in ranked)


def test_no_overlapping_candidates_and_whole_words():
    clips = [{"id": "c01", "duration": 30.0}]
    t = {"c01": _t((0.0, "legit drop legit drop legit drop legit drop legit drop legit drop"))}
    ranked = hooks.rank(clips, t, {}, keywords=KW, fillers=FILL, top=5)
    for a in ranked:
        for b in ranked:
            if a is not b:
                assert a.end <= b.start or b.end <= a.start
    words = t["c01"]["segments"][0]["words"]
    ends = {w["end"] for w in words}
    assert any(abs(ranked[0].end - (e + 0.1)) < 1e-6 for e in ends) or ranked[0].end == 30.0
