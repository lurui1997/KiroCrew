"""A store-art prewarm batch outlives the listing that started it, and its window
survives a restart.

A clone on a remote forge can take ten seconds, so a batch that had to finish while
the listing waited warmed only a handful of rows per fresh index fetch and the rest
of a long index showed no art for hours. The listing now waits
``_PREWARM_LISTING_WAIT`` and returns; the batch keeps its ``_PREWARM_CONCURRENCY``
workers until ``_PREWARM_BATCH_BUDGET``, starts no stale row once the listing is
gone, and is stopped by the next batch of the same registry. The window position is
also kept on disk, so the first batch after a restart goes on where the last one
stopped.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import pytest
from registry_store_art_prewarm_helpers import (
    SIBLING,
    _await_barrier,
    _entry,
    _pin_registry,
    _settled,
)

from kiro_crew.apps import registry as reg_mod
from kiro_crew.apps.registry import _TRUST_OWNER, _prewarm_owner_tier_store_assets

#: How long a test lets the prewarm call take before it calls the call stuck. Far
#: above the short listing waits below, far below the barrier ceiling.
_RETURN_WITHIN = 10.0


def _rows(count: int) -> list[dict[str, Any]]:
    return [
        _entry(name=f"app-{i}", gitUrl=f"{SIBLING[:-4]}-{i}.git", repo=f"{SIBLING[:-4]}-{i}.git")
        for i in range(count)
    ]


async def _returns(aw: Any, what: str) -> Any:
    try:
        return await asyncio.wait_for(aw, timeout=_RETURN_WITHIN)
    except asyncio.TimeoutError:
        pytest.fail(f"{what} did not return within {_RETURN_WITHIN:.0f}s")


async def _background_done(what: str) -> None:
    tasks = list(reg_mod._PREWARM_BACKGROUND.values())
    if tasks:
        await _settled(asyncio.gather(*tasks, return_exceptions=True), what)


class _Forge:
    """A fake fetch that records rows, tracks clones in flight, and can hold rows."""

    def __init__(self, monkeypatch, held: set[str] = frozenset()) -> None:
        self.started: list[str] = []
        self.landed: list[str] = []
        self.cancelled: list[str] = []
        self.in_flight = 0
        self.peak = 0
        self.held = set(held)
        self.release = asyncio.Event()
        self.moved = asyncio.Event()
        monkeypatch.setattr(reg_mod, "_fetch_owner_tier_store_assets", self._fetch)

    async def started_count(self, count: int, what: str) -> None:
        while len(self.started) < count:
            self.moved.clear()
            await _await_barrier(self.moved, what, lambda: f"started {self.started}")

    async def _fetch(self, entry: dict[str, Any], registry_name: str) -> bool:
        name = entry["name"]
        self.started.append(name)
        self.moved.set()
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        try:
            if name in self.held:
                await self.release.wait()
            else:
                await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            self.cancelled.append(name)
            raise
        finally:
            self.in_flight -= 1
        self.landed.append(name)
        return True


@pytest.fixture
def owner_registry(monkeypatch):
    reg = _pin_registry(monkeypatch, _TRUST_OWNER)
    monkeypatch.setattr(reg_mod, "_PREWARM_LISTING_WAIT", 0.2, raising=False)
    monkeypatch.setattr(reg_mod, "_PREWARM_BATCH_BUDGET", 3600.0)
    return reg


class TestTheBatchOutlivesTheListing:
    @pytest.mark.asyncio
    async def test_rows_behind_a_slow_clone_still_land_after_the_listing_returns(
        self, monkeypatch, owner_registry
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 2)
        forge = _Forge(monkeypatch, held={"app-0"})
        rows = _rows(6)

        await _returns(
            _prewarm_owner_tier_store_assets(owner_registry, rows), "the listing's prewarm"
        )

        assert "app-0" not in forge.landed, "the listing returned while app-0 still cloned"
        assert forge.cancelled == [], "the listing's wait cancels no clone"
        forge.release.set()
        await _background_done("the background batch")
        assert sorted(forge.landed) == [r["name"] for r in rows]
        assert forge.peak <= 2, "the batch never runs more clones than its width"
        assert reg_mod._read_prewarm_budget_mark(rows[0]) is None

    @pytest.mark.asyncio
    async def test_the_batch_budget_still_stops_the_background_batch_and_marks_the_row(
        self, monkeypatch, owner_registry
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_LISTING_WAIT", 0.1, raising=False)
        monkeypatch.setattr(reg_mod, "_PREWARM_BATCH_BUDGET", 0.4)
        forge = _Forge(monkeypatch, held={"app-0"})
        rows = _rows(1)

        assert (
            await _returns(_prewarm_owner_tier_store_assets(owner_registry, rows), "prewarm") == 0
        )
        assert forge.cancelled == []
        await _background_done("the background batch reaching its budget")

        assert forge.cancelled == ["app-0"]
        assert reg_mod._read_prewarm_budget_mark(rows[0]) is not None
        assert reg_mod._PREWARM_BACKGROUND == {}

    @pytest.mark.asyncio
    async def test_no_stale_row_is_started_once_the_listing_is_gone(
        self, monkeypatch, owner_registry
    ):
        """An explicit refresh ages every manifest, so every row with art reads as
        stale; past the listing's wait those rows wait for the next batch instead of
        re-cloning the whole index in the background."""
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 1)
        rows = _rows(3)
        stale = {"app-1", "app-2"}
        monkeypatch.setattr(reg_mod, "_stale_row_art_present", lambda e: e["name"] in stale)
        forge = _Forge(monkeypatch, held={"app-0"})

        await _returns(_prewarm_owner_tier_store_assets(owner_registry, rows), "prewarm")
        forge.release.set()
        await _background_done("the background batch")

        assert forge.started == ["app-0"]

    @pytest.mark.asyncio
    async def test_stale_rows_run_while_the_listing_waits_negative_control(
        self, monkeypatch, owner_registry
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 1)
        monkeypatch.setattr(reg_mod, "_PREWARM_LISTING_WAIT", 3600.0, raising=False)
        rows = _rows(3)
        monkeypatch.setattr(reg_mod, "_stale_row_art_present", lambda e: e["name"] != "app-0")
        forge = _Forge(monkeypatch)

        assert (
            await _returns(_prewarm_owner_tier_store_assets(owner_registry, rows), "prewarm") == 3
        )
        assert forge.started == ["app-0", "app-1", "app-2"]


class TestOneBatchPerRegistry:
    @pytest.mark.asyncio
    async def test_the_next_batch_stops_the_background_one_without_marking_it(
        self, monkeypatch, owner_registry
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 2)
        forge = _Forge(monkeypatch, held={"app-0", "app-1"})
        rows = _rows(2)

        await _returns(_prewarm_owner_tier_store_assets(owner_registry, rows), "batch 1")
        (first,) = reg_mod._PREWARM_BACKGROUND.values()

        forge.held.clear()
        assert (
            await _returns(_prewarm_owner_tier_store_assets(owner_registry, rows), "batch 2") == 2
        )
        await _settled(asyncio.gather(first, return_exceptions=True), "the stopped batch")

        assert first.cancelled()
        assert sorted(forge.cancelled) == ["app-0", "app-1"]
        assert forge.peak <= 2, "the two batches never clone side by side"
        assert all(reg_mod._read_prewarm_budget_mark(row) is None for row in rows)

    @pytest.mark.asyncio
    async def test_a_batch_started_while_another_listing_waits_stops_it(
        self, monkeypatch, owner_registry
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 2)
        monkeypatch.setattr(reg_mod, "_PREWARM_LISTING_WAIT", 3600.0, raising=False)
        forge = _Forge(monkeypatch, held={"app-0", "app-1"})
        rows = _rows(2)

        first = asyncio.ensure_future(_prewarm_owner_tier_store_assets(owner_registry, rows))
        await forge.started_count(2, "the first batch's clones")
        second = asyncio.ensure_future(_prewarm_owner_tier_store_assets(owner_registry, rows))
        assert await _returns(first, "the first listing, its batch stopped") == 0
        await forge.started_count(4, "the second batch's clones")
        forge.release.set()

        assert await _returns(second, "the second listing") == 2
        assert sorted(forge.cancelled) == ["app-0", "app-1"]
        assert forge.peak <= 2, "the two batches never clone side by side"

    @pytest.mark.asyncio
    async def test_a_fresh_empty_index_stops_the_background_batch(
        self, monkeypatch, owner_registry
    ):
        forge = _Forge(monkeypatch, held={"app-0"})
        await _returns(_prewarm_owner_tier_store_assets(owner_registry, _rows(1)), "batch 1")
        (first,) = reg_mod._PREWARM_BACKGROUND.values()

        assert await _prewarm_owner_tier_store_assets(owner_registry, []) == 0
        await _settled(asyncio.gather(first, return_exceptions=True), "the stopped batch")

        assert first.cancelled()
        assert forge.cancelled == ["app-0"]


class TestTheBackgroundRereadsWhatMayHaveChanged:
    @pytest.mark.asyncio
    async def test_an_installed_row_with_cached_art_is_not_started_in_the_background(
        self, monkeypatch, owner_registry, tmp_path
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 1)
        installed = tmp_path / "installed.json"
        installed.write_text("{}", encoding="utf-8")
        monkeypatch.setattr(reg_mod, "_installed_manifest_cache_path", lambda e: installed)
        monkeypatch.setattr(reg_mod, "_stale_row_art_present", lambda e: e["name"] == "app-1")
        forge = _Forge(monkeypatch, held={"app-0"})

        await _returns(_prewarm_owner_tier_store_assets(owner_registry, _rows(2)), "prewarm")
        forge.release.set()
        await _background_done("the background batch")

        assert forge.started == ["app-0"]

    @pytest.mark.asyncio
    async def test_a_row_a_sibling_claimed_meanwhile_is_not_cloned(
        self, monkeypatch, owner_registry
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 1)
        rows = _rows(2)
        claimed: list[str] = []
        monkeypatch.setattr(reg_mod, "_prewarm_foreign_claims", lambda name: (False, claimed))
        forge = _Forge(monkeypatch, held={"app-0"})

        await _returns(_prewarm_owner_tier_store_assets(owner_registry, rows), "prewarm")
        claimed.append(rows[1]["repo"])
        forge.release.set()
        await _background_done("the background batch")

        assert forge.started == ["app-0"]

    @pytest.mark.asyncio
    async def test_an_unclaimed_row_is_still_cloned_negative_control(
        self, monkeypatch, owner_registry
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 1)
        monkeypatch.setattr(reg_mod, "_prewarm_foreign_claims", lambda name: (False, []))
        forge = _Forge(monkeypatch, held={"app-0"})

        await _returns(_prewarm_owner_tier_store_assets(owner_registry, _rows(2)), "prewarm")
        forge.release.set()
        await _background_done("the background batch")

        assert forge.started == ["app-0", "app-1"]


class TestTheWindowSurvivesARestart:
    @staticmethod
    def _examined(monkeypatch) -> list[str]:
        examined: list[str] = []
        monkeypatch.setattr(reg_mod, "_read_manifest_cache", lambda entry: {"name": entry["name"]})

        def _warm(entry, manifest):
            examined.append(entry["name"])
            return True

        monkeypatch.setattr(reg_mod, "_store_assets_warm", _warm)
        return examined

    @pytest.mark.asyncio
    async def test_the_first_batch_after_a_restart_goes_on_where_the_last_stopped(
        self, monkeypatch, owner_registry
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_MAX_ROWS", 3)
        examined = self._examined(monkeypatch)
        rows = _rows(7)

        await _prewarm_owner_tier_store_assets(owner_registry, rows)
        assert examined == ["app-0", "app-1", "app-2"]
        reg_mod._PREWARM_NEXT_ROW.clear()  # a restart forgets the in-memory position

        examined.clear()
        await _prewarm_owner_tier_store_assets(owner_registry, rows)
        assert examined == ["app-3", "app-4", "app-5"]

    @pytest.mark.asyncio
    async def test_an_index_that_fits_drops_the_file(self, monkeypatch, owner_registry):
        monkeypatch.setattr(reg_mod, "_PREWARM_MAX_ROWS", 3)
        self._examined(monkeypatch)
        await _prewarm_owner_tier_store_assets(owner_registry, _rows(7))
        path = reg_mod._prewarm_cursor_path(owner_registry)
        assert path.read_text(encoding="utf-8") == "3"

        await _prewarm_owner_tier_store_assets(owner_registry, _rows(2))
        assert not path.exists()

    @pytest.mark.parametrize(
        "content", [b"abc", b"-4", b"\xff\xfe", b"9" * 64, b"\xd9\xa3"], ids=repr
    )
    def test_a_cursor_file_that_is_not_a_plain_number_reads_as_the_top(
        self, owner_registry, content
    ):
        path = reg_mod._prewarm_cursor_path(owner_registry)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        assert reg_mod._read_prewarm_cursor(owner_registry) == 0

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
    def test_a_linked_cursor_file_is_not_followed(self, owner_registry, tmp_path):
        target = tmp_path / "elsewhere"
        target.write_text("5", encoding="utf-8")
        path = reg_mod._prewarm_cursor_path(owner_registry)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.symlink_to(target)
        except OSError:
            pytest.skip("this host cannot create a symlink")
        assert reg_mod._read_prewarm_cursor(owner_registry) == 0
