from utils.games.memeapi import escape, image_url, matching


def test_escape_follows_memegen_rules():
    assert escape("hello world") == "hello_world"
    assert escape("snake_case-ok?") == "snake__case--ok~q"
    assert escape('50% of "us" / 2 #1 & <3') == "50~p_of_''us''_~s_2_~h1_~a_~l3"
    assert escape("  ") == "_"
    assert escape("café") == "caf%C3%A9"


def test_text_splits_into_the_templates_lines():
    assert image_url("drake", "top | bottom", 2) == "https://api.memegen.link/images/drake/top/bottom.png"
    assert image_url("drake", "only top", 2) == "https://api.memegen.link/images/drake/only_top.png"
    assert image_url("one", "a|b|c", 2).endswith("/a/b%7Cc.png")  # the rest stays on the last line


def test_matching_searches_id_name_and_keywords():
    templates = [{"id": "drake", "name": "Drakeposting", "lines": 2, "keywords": ["Hotline Bling"]},
                 {"id": "ds", "name": "Daily Struggle", "lines": 3, "keywords": []}]
    assert [t["id"] for t in matching(templates, "hotline")] == ["drake"]
    assert [t["id"] for t in matching(templates, "STRUG")] == ["ds"]
    assert len(matching(templates, "")) == 2
