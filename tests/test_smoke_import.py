from __future__ import annotations

import sys

import pytest

import market_data_engine
from market_data_engine.cli import main


def test_package_imports() -> None:
    assert market_data_engine.__name__ == "market_data_engine"
    assert market_data_engine.__version__


def test_cli_help_exits_zero(capsys, monkeypatch) -> None:
    monkeypatch.setattr(sys, "argv", ["market-data-engine", "--help"])

    with pytest.raises(SystemExit) as excinfo:
        main()

    assert excinfo.value.code == 0
    assert "market-data-engine" in capsys.readouterr().out
