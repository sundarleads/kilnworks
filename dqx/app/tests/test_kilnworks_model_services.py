"""Unit tests for the Kilnworks change to GET /config/model-services (schema picker, F5)."""

from typing import Any

import pytest
from databricks.sdk.errors import PermissionDenied
from fastapi import HTTPException

from databricks_labs_dqx_app.backend.routes.v1 import config as cfg


class _Models:
    calls: list[tuple[Any, str]] = []
    answers: dict[str, Any] = {}

    def __init__(self, ws: Any) -> None:
        self._ws = ws

    def list_names(self, *, api_type: str, schema: str, include_unlabelled: bool = False) -> list[str]:
        assert include_unlabelled, "the Settings > AI list must include custom model services"
        _Models.calls.append((self._ws, schema))
        answer = _Models.answers[self._ws]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture(autouse=True)
def _fake_models(monkeypatch):
    _Models.calls = []
    monkeypatch.setattr(cfg, "ModelServices", _Models)


async def test_default_schema_is_system_ai():
    _Models.answers = {"obo": ["system.ai.gpt-oss-120b"], "sp": []}
    out = await cfg.list_model_services(sp_ws="sp", obo_ws="obo", schema=None)  # type: ignore[arg-type]
    assert out.names == ["system.ai.gpt-oss-120b"]
    assert _Models.calls == [("obo", "system.ai")]


async def test_own_schema_falls_back_to_app_identity():
    _Models.answers = {"obo": PermissionDenied("no scope"), "sp": ["kw.models.my-chat"]}
    out = await cfg.list_model_services(sp_ws="sp", obo_ws="obo", schema="kw.models")  # type: ignore[arg-type]
    assert out.names == ["kw.models.my-chat"]
    assert [c[1] for c in _Models.calls] == ["kw.models", "kw.models"]


async def test_empty_when_nothing_found():
    _Models.answers = {"obo": [], "sp": PermissionDenied("denied")}
    out = await cfg.list_model_services(sp_ws="sp", obo_ws="obo", schema="kw.models")  # type: ignore[arg-type]
    assert out.names == []


@pytest.mark.parametrize("schema", ["kw", "kw.models.extra", "kw/../x.y", "kw.mo dels", "a.b?c"])
async def test_bad_schema_rejected(schema):
    with pytest.raises(HTTPException) as e:
        await cfg.list_model_services(sp_ws="sp", obo_ws="obo", schema=schema)  # type: ignore[arg-type]
    assert e.value.status_code == 400


# Kilnworks finding, 18 Oct 2026 (workspace test 2): custom model services in ai_platform.models
# have no supported_api_types field, so Settings > AI showed an empty list.
class _ApiClient:
    def __init__(self, pages: list[dict[str, Any]]) -> None:
        self._pages = pages

    def do(self, method: str, path: str, query: dict[str, str]) -> dict[str, Any]:
        return self._pages.pop(0)


class _Ws:
    def __init__(self, pages: list[dict[str, Any]]) -> None:
        self.api_client = _ApiClient(pages)


CUSTOM_PAGE = {
    "model_services": [
        {"name": "model-services/ai_platform.models.openai_model", "securable_type": "MODEL_SERVICE"},
        {"name": "model-services/ai_platform.models.anthropic_model", "securable_type": "MODEL_SERVICE"},
        {"name": "model-services/ai_platform.models.embedder", "supported_api_types": ["mlflow/v1/embeddings"]},
        {"name": "model-services/ai_platform.models.chat", "supported_api_types": ["mlflow/v1/chat/completions"]},
    ]
}


def test_custom_model_services_without_api_types_are_listed():
    from databricks_labs_dqx_app.backend.services.model_services import CHAT_COMPLETIONS_API, ModelServices

    ws = _Ws([dict(CUSTOM_PAGE)])
    names = ModelServices(ws).list_names(  # type: ignore[arg-type]
        api_type=CHAT_COMPLETIONS_API, schema="ai_platform.models", include_unlabelled=True
    )
    assert names == [
        "ai_platform.models.anthropic_model",
        "ai_platform.models.chat",
        "ai_platform.models.openai_model",
    ]


def test_default_list_keeps_the_dqx_behaviour():
    from databricks_labs_dqx_app.backend.services.model_services import CHAT_COMPLETIONS_API, ModelServices

    ws = _Ws([dict(CUSTOM_PAGE)])
    names = ModelServices(ws).list_names(api_type=CHAT_COMPLETIONS_API, schema="ai_platform.models")  # type: ignore[arg-type]
    assert names == ["ai_platform.models.chat"]
