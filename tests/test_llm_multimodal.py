"""LLM 多模态支持：token 估算、模型名截断、每日上限规整与视觉客户端的密钥隔离。"""
from __future__ import annotations

import pytest

from core.exceptions import LLMNotConfiguredError
from llm import client as llm_client


def test_estimate_text_message_tokens() -> None:
    assert llm_client._estimate_message_tokens({"role": "user", "content": "a" * 40}) == 10


def test_estimate_multimodal_message_tokens() -> None:
    message = {
        "role": "user",
        "content": [
            {"type": "text", "text": "b" * 400},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,xx", "detail": "low"}},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,yy"}},
            "ignored-non-dict",
        ],
    }
    # 文本 400//4=100，low 图 85，默认图 765；非 dict 片段忽略
    assert llm_client._estimate_message_tokens(message) == 100 + 85 + 765


def test_estimate_handles_missing_or_odd_content() -> None:
    assert llm_client._estimate_message_tokens({"role": "user"}) == 0
    assert llm_client._estimate_message_tokens({"role": "user", "content": None}) == 0


@pytest.mark.parametrize(("raw", "expected"), [(0, 0), (500000, 500000)])
def test_coerce_daily_limit_keeps_valid_values(raw, expected) -> None:
    assert llm_client._coerce_daily_limit(raw) == expected


class _FakeConfig:
    def __init__(self, plain: dict, secrets: dict) -> None:
        self.plain = plain
        self.secrets = secrets

    def get(self, key, default=None):
        return self.plain.get(key, default)

    def get_secret(self, key, default=None):
        return self.secrets.get(key, default)


def _patch_config(monkeypatch, plain: dict, secrets: dict) -> None:
    monkeypatch.setattr(llm_client, "config", _FakeConfig(plain, secrets))


def test_vision_client_reuses_main_endpoint_when_no_separate_base(monkeypatch) -> None:
    _patch_config(
        monkeypatch,
        {"llm.api_base": "https://main.example/v1", "llm.model": "main-model", "llm.vision_model": "vl-model"},
        {"llm_api_key": "sk-main-0000000000"},
    )
    client = llm_client.create_vision_llm_client(timeout=5)
    try:
        assert client.api_base == "https://main.example/v1"
        assert client.api_key == "sk-main-0000000000"
        assert client.model == "vl-model"
    finally:
        import asyncio
        asyncio.run(client.close())


def test_vision_client_falls_back_to_main_model(monkeypatch) -> None:
    _patch_config(
        monkeypatch,
        {"llm.api_base": "https://main.example/v1", "llm.model": "main-model", "llm.vision_model": "  "},
        {"llm_api_key": "sk-main-0000000000"},
    )
    client = llm_client.create_vision_llm_client(timeout=5)
    try:
        assert client.model == "main-model"
    finally:
        import asyncio
        asyncio.run(client.close())


def test_vision_client_never_sends_main_key_to_separate_base(monkeypatch) -> None:
    _patch_config(
        monkeypatch,
        {"llm.api_base": "https://main.example/v1", "llm.vision_api_base": "https://vision.example/v1"},
        {"llm_api_key": "sk-main-0000000000"},
    )
    with pytest.raises(LLMNotConfiguredError):
        llm_client.create_vision_llm_client(timeout=5)


def test_vision_client_uses_separate_key_for_separate_base(monkeypatch) -> None:
    _patch_config(
        monkeypatch,
        {"llm.api_base": "https://main.example/v1", "llm.vision_api_base": "https://vision.example/v1"},
        {"llm_api_key": "sk-main-0000000000", "llm_vision_api_key": "sk-vision-1111111"},
    )
    client = llm_client.create_vision_llm_client(timeout=5)
    try:
        assert client.api_base == "https://vision.example/v1"
        assert client.api_key == "sk-vision-1111111"
        assert "sk-main" not in client.client.headers["Authorization"]
    finally:
        import asyncio
        asyncio.run(client.close())


def test_usage_model_name_is_truncated(monkeypatch, tmp_path) -> None:
    """LLMUsage.model 列是 String(50)，超长模型名写库前截断。"""
    from core.database import DatabaseManager, LLMUsage

    manager = DatabaseManager(str(tmp_path / "usage.db"))
    monkeypatch.setattr(llm_client, "get_session", manager.get_session)
    fake = llm_client.LLMClient.__new__(llm_client.LLMClient)
    fake.model = "m" * 80
    fake.daily_tokens_used = 0
    fake.daily_token_limit = 0
    llm_client.LLMClient._record_token_usage(fake, prompt_tokens=3, completion_tokens=4, module="video_analysis")
    session = manager.get_session()
    try:
        row = session.query(LLMUsage).first()
        assert row is not None
        assert row.model == "m" * 50
        assert row.total_tokens == 7
    finally:
        session.close()
