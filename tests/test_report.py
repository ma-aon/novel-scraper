"""doctor / list 的展示与探测辅助函数（纯函数，离线可跑）。"""
import novel_scraper as ns


def test_verified_label_renders_score_verdict_and_date():
    site = {"verified": {"at": "2027-01-01T13:00:00", "score": 100, "verdict": "pass"}}
    assert ns._verified_label(site) == "100/pass 2027-01-01"


def test_verified_label_is_dash_without_data():
    assert ns._verified_label({}) == "-"
    assert ns._verified_label({"verified": {}}) == "-"
    assert ns._verified_label({"name": "某站"}) == "-"


def test_verified_label_tolerates_missing_fields():
    assert ns._verified_label({"verified": {"score": 60}}) == "60/?"


def test_site_probe_url_prefers_site_field():
    site = {"site": "https://example.com/", "catalog": {"url": "https://other.com/x/"}}
    assert ns._site_probe_url(site) == "https://example.com/"


def test_site_probe_url_falls_back_to_catalog_url():
    site = {"catalog": {"url": "https://www.deqixss.com/books/80/"}}
    assert ns._site_probe_url(site) == "https://www.deqixss.com/"


def test_site_probe_url_falls_back_to_packs():
    site = {"packs": [{"url_template": "https://www.suduguu.com/pack?aid={id}"}]}
    assert ns._site_probe_url(site) == "https://www.suduguu.com/"


def test_site_probe_url_returns_empty_when_nothing_configured():
    assert ns._site_probe_url({}) == ""
    assert ns._site_probe_url({"catalog": {"link_re": "x"}}) == ""
