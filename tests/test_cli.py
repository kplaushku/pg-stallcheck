import pytest

from pg_stallcheck import cli


def test_version_is_the_packaged_one(capsys, monkeypatch):
    monkeypatch.setattr("sys.argv", ["pg-stallcheck", "--version"])
    with pytest.raises(SystemExit) as exit_:
        cli.main()
    assert exit_.value.code == 0
    assert capsys.readouterr().out == "0.1.0\n"
