from mixtape.config import load_config

YAML = "playlists:\n  - {slug: mixes, name: Mixes, channels: [C1]}\nweb: {port: 9000}\n"


def test_config_from_env_yaml_and_platform_vars(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cfg = load_config(env={"MIXTAPE_CONFIG_YAML": YAML, "PORT": "1234", "RAILWAY_PUBLIC_DOMAIN": "x.up.railway.app",
                           "SLACK_BOT_TOKEN": "xoxb-1"})
    assert cfg.playlists[0].channels == ["C1"]
    assert cfg.web.port == 1234
    assert cfg.web.base_url == "https://x.up.railway.app"
    assert cfg.slack.bot_token == "xoxb-1"


def test_mixtape_vars_win_over_platform_vars(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cfg = load_config(env={"MIXTAPE_PORT": "8080", "PORT": "1234", "MIXTAPE_BASE_URL": "https://mixes.example",
                           "RAILWAY_PUBLIC_DOMAIN": "x.up.railway.app"})
    assert cfg.web.port == 8080 and cfg.web.base_url == "https://mixes.example"


def test_no_config_runs_on_defaults(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert load_config(env={}).playlists == []


def test_example_config_loads_with_full_description(tmp_path, monkeypatch):
    from pathlib import Path

    example = Path(__file__).parent.parent / "config.example.yaml"
    cfg = load_config(example, env={})
    assert cfg.playlists[0].description.endswith("#mixes")
