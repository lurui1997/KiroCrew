"""The consent read samples the session each live dashboard slot actually runs."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


def _request(slot_key: str, slot=None):
    request = MagicMock()
    request.query = {"slot": slot_key}
    state = MagicMock()
    state.get_slot = MagicMock(
        side_effect=lambda key: slot if slot is not None and slot.key == key else None
    )
    request.app = {"state": state}
    return request


def _isolate_consent_read(monkeypatch, bucket: int):
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.handlers import decisions as handler
    from kiro_crew.decisions import consent

    monkeypatch.setattr(handler, "_deny_non_owner", AsyncMock(return_value=None))
    monkeypatch.setattr(consent, "load_state", lambda: {})
    monkeypatch.setattr(handler, "_seam_withdrawn", lambda: False)
    monkeypatch.setattr(handler, "_judge_withdrawn", lambda: False)
    monkeypatch.setattr(handler, "_bg_shared_backend", lambda _request: None)
    monkeypatch.setattr(handler, "_payload", lambda *_args, **_kwargs: {"configured_endpoint": ""})
    monkeypatch.setattr(handler, "_audit", AsyncMock(return_value=None))
    monkeypatch.setattr(
        KiroCrewConfig,
        "load",
        lambda: SimpleNamespace(decisions=SimpleNamespace(bucket=bucket)),
    )
    return handler.api_decisions_consent_get


class TestHandler:
    @pytest.mark.parametrize(
        ("slot_key", "linked_session_key", "bucket"),
        [
            pytest.param("chat-1", "", 42, id="plain-dashboard-slot"),
            pytest.param(
                "chat-channel",
                "slack:1785370133.085469",
                82,
                id="channel-linked-slot",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_get_samples_the_slots_effective_session_key(
        self, monkeypatch, slot_key, linked_session_key, bucket
    ):
        from kiro_crew.dashboard.chat_utils import effective_session_key
        from kiro_crew.dashboard.state import _ChatSlot
        from kiro_crew.decisions import gate

        slot = _ChatSlot(slot_key)
        slot.linked_session_key = linked_session_key
        session_key = effective_session_key(slot)
        bare_sampled = gate.in_bucket(slot_key, bucket)
        expected = gate.in_bucket(session_key, bucket)
        assert bare_sampled is not expected, "the fixture must distinguish slot and session keys"
        get_consent = _isolate_consent_read(monkeypatch, bucket)
        calls = []
        real_in_bucket = gate.in_bucket

        def record_in_bucket(key, share):
            calls.append((key, share))
            return real_in_bucket(key, share)

        monkeypatch.setattr(gate, "in_bucket", record_in_bucket)
        response = await get_consent(_request(slot_key, slot))
        assert json.loads(response.text)["session_sampled"] is expected
        assert calls == [(session_key, bucket)]

    @pytest.mark.asyncio
    async def test_get_reports_an_unknown_slot_outside_the_sample(self, monkeypatch):
        from kiro_crew.decisions import gate

        get_consent = _isolate_consent_read(monkeypatch, 100)
        in_bucket = MagicMock(return_value=True)
        monkeypatch.setattr(gate, "in_bucket", in_bucket)
        request = _request("missing")
        response = await get_consent(request)
        assert json.loads(response.text)["session_sampled"] is False
        request.app["state"].get_slot.assert_called_once_with("missing")
        in_bucket.assert_not_called()
