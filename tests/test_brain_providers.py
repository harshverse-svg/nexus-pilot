"""ULTRON_PROVIDER sends the voice brain straight to a provider instead of OmniRoute."""

from ultron.server import ultron_brain as b


def test_default_is_omniroute(monkeypatch):
    monkeypatch.delenv("ULTRON_PROVIDER", raising=False)
    url, headers, model = b._endpoint(b.CLOUD_MODEL)
    assert url == f"{b.OMNIROUTE}/v1/chat/completions"
    assert headers == {} and model == b.CLOUD_MODEL


def test_each_provider_gets_its_url_key_and_model(monkeypatch):
    for name, (base, key_name, default) in b.PROVIDERS.items():
        if name == "custom":
            continue
        monkeypatch.setenv("ULTRON_PROVIDER", name.upper())
        monkeypatch.setenv(key_name, "test-key")
        url, headers, model = b._endpoint(b.CLOUD_MODEL)
        assert url == f"{base}/chat/completions"
        assert headers == {"Authorization": "Bearer test-key"}
        assert model == default
        assert b._endpoint("my-model")[2] == "my-model"  # ULTRON_BRAIN_MODEL wins


def test_custom_provider_uses_its_base(monkeypatch):
    monkeypatch.setenv("ULTRON_PROVIDER", "custom")
    monkeypatch.setenv("ULTRON_API_BASE", "https://llm.example/v1/")
    monkeypatch.setenv("ULTRON_API_KEY", "k")
    assert b._endpoint("m")[0] == "https://llm.example/v1/chat/completions"
