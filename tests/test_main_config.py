"""Watchlist loading and the T / drawdown overlap rule."""

import textwrap

import pytest

from src.main import ScanConfig, drawdown_levels_for, load_watchlist


def _write(tmp_path, body: str):
    path = tmp_path / "watchlist.yaml"
    path.write_text(textwrap.dedent(body), encoding="utf-8")
    return path


def test_swing_t_config_is_read_from_the_watchlist(tmp_path):
    path = _write(
        tmp_path,
        """
        touch_pct: 0.5
        swing_t:
          enabled: true
          buy_drawdown_pct: 5.0
          sell_bounce_pct: 5.0
          rearm_pct: 4.0
          max_adds: 4
        stocks:
          - code: "600036"
            name: "招商银行"
            market: cn
            swing_t: true
        """,
    )

    config, stocks = load_watchlist(path)

    assert config.swing_t.enabled is True
    assert config.swing_t.buy_drawdown_pct == 5.0
    assert config.swing_t.sell_bounce_pct == 5.0
    assert stocks[0]["swing_t"] is True


def test_swing_t_is_off_unless_explicitly_enabled(tmp_path):
    """The backtest rejected swing-T, so a stale per-symbol flag must not revive it."""
    path = _write(
        tmp_path,
        """
        touch_pct: 0.5
        swing_t:
          buy_drawdown_pct: 5.0
        stocks:
          - code: "600036"
            name: "招商银行"
            market: cn
            swing_t: true
        """,
    )

    config, _ = load_watchlist(path)

    assert config.swing_t.enabled is False


def test_swing_t_defaults_apply_when_the_block_is_absent(tmp_path):
    path = _write(
        tmp_path,
        """
        touch_pct: 0.5
        stocks:
          - code: "600036"
            name: "招商银行"
            market: cn
        """,
    )

    config, _ = load_watchlist(path)

    assert config.swing_t.enabled is False
    assert config.swing_t.buy_drawdown_pct == 5.0


def test_empty_watchlist_is_rejected(tmp_path):
    path = _write(tmp_path, "touch_pct: 0.5\nstocks: []\n")

    with pytest.raises(ValueError):
        load_watchlist(path)


def _config(levels: tuple[float, ...], *, t_enabled: bool = True) -> ScanConfig:
    from src.t_signals import TConfig

    return ScanConfig(
        touch_pct=0.5,
        drawdown_levels=levels,
        drawdown_markets=("cn", "us"),
        drawdown_reset_pct=3.0,
        recent_pullback=True,
        recent_pullback_percentile=10.0,
        recent_pullback_cooldown_days=7,
        swing_t=TConfig(enabled=t_enabled),
    )


def test_t_symbols_skip_bands_the_dip_alert_already_covers():
    config = _config((5, 10, 15, 20, 30))

    assert drawdown_levels_for({"swing_t": True}, config) == (10, 15, 20, 30)


def test_non_t_symbols_keep_every_band():
    config = _config((5, 10, 15, 20, 30))

    assert drawdown_levels_for({}, config) == (5, 10, 15, 20, 30)


def test_disabling_swing_t_restores_the_shallow_band():
    """With T off nothing else reports the -5% band, so it must come back."""
    config = _config((5, 10, 15, 20, 30), t_enabled=False)

    assert drawdown_levels_for({"swing_t": True}, config) == (5, 10, 15, 20, 30)


@pytest.mark.parametrize("args", [["--report", "monthly"], ["--report", "weekly"], ["--fx-quota"]])
def test_retired_commands_cannot_send_or_start_scan(monkeypatch, args):
    import src.main as main
    monkeypatch.setattr("sys.argv", ["monitor", *args])
    monkeypatch.setattr(main, "send_alert", lambda **kw: pytest.fail("unexpected send"))
    monkeypatch.setattr(main, "run_ma_scan", lambda *a, **kw: pytest.fail("unexpected scan"))
    with pytest.raises(SystemExit) as exc:
        main.main()
    assert exc.value.code == 2
