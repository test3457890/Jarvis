"""Tests for keyless web search fallback, Scrooge paper-trading simulator, and offline thumbnail generator."""
import io
import pytest

from jarvis import config, images, net, online, scrooge, secure, skills


def test_keyless_duckduckgo_web_search_when_no_brave_key(isolated_app, monkeypatch):
    cfg, db, _, _ = isolated_app
    cfg.update(allow_internet_tools=True, allow_web_search=True)
    monkeypatch.setattr(secure, "has_secret", lambda name: False)

    assert "https://html.duckduckgo.com/html/?q=test" and net.check_url("https://html.duckduckgo.com/html/?q=test", cfg)
    ctx = skills.Context(cfg, db)
    assert online._search_ready(cfg) is True

    sample_html = (
        '<a class="result__a" href="https://example.org/guide">Offline AI Guide</a>'
        '<a class="result__snippet">Run local models privately on your PC.</a>'
    ).encode("utf-8")

    def fake_urlopen(req, settings, timeout=20, purpose="", allow_redirects=False):
        assert purpose == "duckduckgo_search" and allow_redirects is False
        return io.BytesIO(sample_html)

    monkeypatch.setattr(net, "urlopen", fake_urlopen)
    out = online.web_search(ctx, "offline ai guide")
    assert "Offline AI Guide" in out
    assert "https://example.org/guide" in out


def test_scrooge_paper_trading_and_margin_calculator(isolated_app):
    cfg, db, _, _ = isolated_app
    # Blocked by default until finance domain is explicitly enabled
    with pytest.raises(PermissionError, match="disabled by default"):
        scrooge.create_portfolio(db, cfg, "Paper 1")

    cfg["domain_permissions"] = {"finance": True}
    p = scrooge.create_portfolio(db, cfg, "Paper 1", starting_cash=1000.0)
    assert p["cash"] == 1000.0

    p = scrooge.simulate_trade(db, cfg, p["id"], "NVDA", "BUY", 2, 120.0)
    assert p["cash"] == 760.0
    assert p["positions"][0]["qty"] == 2.0

    marked = scrooge.portfolio_summary(db, cfg, p["id"], market_prices={"NVDA": 135.0})
    assert marked["total_equity"] == 1030.0
    assert marked["total_pnl"] == 30.0

    p = scrooge.simulate_trade(db, cfg, p["id"], "NVDA", "SELL", 1, 135.0)
    assert p["cash"] == 895.0

    # Lockdown blocks Scrooge immediately
    cfg["lockdown"] = True
    with pytest.raises(PermissionError, match="Lockdown"):
        scrooge.portfolio_summary(db, cfg, p["id"])

    margin = scrooge.estimate_product_margin(4.50, 24.99, platform_fee_pct=15.0, shipping_cost=3.50)
    assert margin["profitable"] is True
    assert margin["net_profit"] > 10.0


def test_offline_pillow_thumbnail_generator(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_DIR", tmp_path)
    monkeypatch.setattr(images.config, "APP_DIR", tmp_path)
    out = images.generate_thumbnail("Jarvis 2.0", "Offline Local AI", filename="thumb_test.png")
    assert out.is_file()
    assert out.parent == tmp_path / "generated"
    assert out.stat().st_size > 1000


def test_scrooge_and_thumbnail_skills_registered(isolated_app):
    cfg, db, _, _ = isolated_app
    ctx = skills.Context(cfg, db)
    assert "scrooge_margin" in skills.SKILLS
    assert "create_thumbnail" in skills.SKILLS
    cfg["domain_permissions"]={"finance":True}
    margin_out = skills.run(ctx, "scrooge_margin", {"unit_cost": 5.0, "sale_price": 25.0})
    assert "Net Profit" in margin_out
    thumb_out = skills.run(ctx, "create_thumbnail", {"title": "Skill Thumb", "filename": "skill_thumb.png"})
    assert "Saved offline thumbnail" in thumb_out
