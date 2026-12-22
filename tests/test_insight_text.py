"""Written insights: plain-language changes, good/bad colour marks, and the accuracy check on Claude's figures."""
from app import llm
from app.analytics.common import (change_words, chart_caption, in_every, polarity_of, pts_words, strip_marks, times_words,
                                  tone)


def test_changes_are_plain_words_coloured_by_business_meaning():
    assert change_words(0.123) == "{{good:up 12.3%}}"
    assert change_words(-0.04) == "{{bad:down 4.0%}}"
    # a cost or discount rising is bad news, falling is good news
    assert change_words(0.05, polarity=-1) == "{{bad:up 5.0%}}"
    assert change_words(-0.05, polarity=-1) == "{{good:down 5.0%}}"
    assert change_words(0.0) == "unchanged"
    assert pts_words(0.006, polarity=-1) == "{{bad:up 0.6 percentage points}}"
    assert polarity_of("discount") == -1 and polarity_of("Sales") == 1
    assert tone("42%", "neutral") == "**42%**"
    assert strip_marks("Sales {{good:up 12.3%}} to **690.2K**") == "Sales up 12.3% to 690.2K"


def test_everyday_wording_for_shares_and_big_changes():
    assert in_every(0.42) == "about 2 in every 5"
    assert in_every(0.33) == "about 1 in every 3"
    assert in_every(0.97) == "almost all of it"
    assert times_words(1.24) == " (about 2.2 times)"
    assert times_words(-0.6) == " (less than half)"
    assert times_words(0.2) == ""


def test_every_chart_gets_a_caption_from_its_own_numbers():
    line = {"type": "line", "labels": ["Jan", "Feb", "Mar"], "series": [{"name": "Sales", "data": [100.0, 180.0, 150.0]}]}
    cap = chart_caption(line)
    assert "from 100 in Jan to **150** in Mar" in cap and "{{good:up 50.0%}}" in cap and "peak was 180 in Feb" in cap
    assert "{{bad:up 50.0%}}" in chart_caption(line, polarity=-1)
    bar = {"type": "bar", "labels": ["West", "East", "South"], "series": [{"name": "Sales", "data": [50.0, 30.0, 20.0]}]}
    cap = chart_caption(bar)
    assert cap.startswith("**West** is highest at **50**") and "50% of the 3 shown" in cap and "2.5 times" in cap


def _facts():
    return {"headline": "Sales is 690.2K for Nov 2025, up 40.7% (+199.7K) on Oct 2025, which was 490.6K.",
            "table": {"columns": ["region", "sales"], "rows": [["West", 86512.3], ["East", 55700.0]]}}


def test_claude_figures_must_come_from_the_data():
    data = {"summary": "Sales {{good:rose 40.7%}} to **690.2K** in Nov 2025.",
            "insights": [
                {"title": "West drove the increase", "detail": "West added {{good:+86.5K}} of the {{good:+199.7K}} rise.",
                 "value": "86.5K", "sentiment": "good"},
                {"title": "Margins improved", "detail": "Margin rose to {{good:23.4%}} from 19.1%.", "value": "23.4%",
                 "sentiment": "good"}],          # invented: no margin in the facts
            "recommendations": ["Shift budget to Online, which grew 61%"],   # invented figure
            "risks": ["Watch the top 3 regions"], "next_questions": []}
    out = llm.check_insight(data, _facts(), "How did sales do?", fallback_headline="engine headline")
    assert out["summary"].startswith("Sales {{good:rose 40.7%}}")
    assert [p["title"] for p in out["insights"]] == ["West drove the increase"]
    assert out["recommendations"] == [] and out["risks"] == ["Watch the top 3 regions"]
    assert out["checked"]["removed"] == 2


def test_claude_headline_with_a_wrong_number_falls_back_to_the_engine():
    data = {"summary": "Sales rose 52% to 712K.", "insights": [], "recommendations": [], "risks": [], "next_questions": []}
    out = llm.check_insight(data, _facts(), fallback_headline="Sales is **690.2K** for Nov 2025.")
    assert out["summary"] == "Sales is **690.2K** for Nov 2025." and out["checked"]["removed"] == 1


def test_facts_sent_to_claude_are_plain_and_say_which_way_is_good():
    res = {"headline": "Avg discount {{bad:up 0.6 percentage points}}", "higher_is_better": False,
           "charts": [{"caption": "Discount {{bad:rose 0.6 percentage points}}"}]}
    f = llm.answer_facts(res)
    assert f["headline"] == "Avg discount up 0.6 percentage points"
    assert f["higher_is_better"] is False and f["chart_readings"] == ["Discount rose 0.6 percentage points"]
