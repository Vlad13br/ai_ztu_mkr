from budget_bot.config import Settings


def test_settings_parse_env(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123:abc")
    monkeypatch.setenv("ALLOWED_USER_IDS", "[111, 222]")
    monkeypatch.setenv("FERNET_KEY", "key")
    s = Settings(_env_file=None)
    assert s.allowed_user_ids == [111, 222]
    assert s.database_url == "sqlite+aiosqlite:///budget.db"
    assert s.timezone == "Europe/Kyiv"
    assert s.history_months == 6
    assert s.public_base_url == ""


def test_openai_keys_list(monkeypatch):
    from budget_bot.config import Settings
    monkeypatch.setenv("BOT_TOKEN", "x")
    monkeypatch.setenv("FERNET_KEY", "y")
    monkeypatch.setenv("OPENAI_API_KEYS", '["k1","k2"]')
    s = Settings(_env_file=None)
    assert s.openai_api_keys == ["k1", "k2"] and s.openai_model == "gpt-5.6-luna"
