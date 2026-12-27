"""1.19 Notion fixes: signed fingerprint, watermark only after success, skip rules, stop at the daily
cap, re-shared pages, masking."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from uuid6 import uuid7

from src.app.core.llm import notion_classification
from src.app.core.llm.service import BudgetExceededError
from src.app.core.notion import edit_gate, jobs
from src.app.core.notion.client import NotionBlock
from src.app.core.notion.simhash import compute_simhash, hamming_distance
from src.app.core.privacy.redact import Redactor


def _block(text: str, block_type: str = "paragraph", checked: bool = False) -> NotionBlock:
    raw = {"to_do": {"checked": checked}} if block_type == "to_do" else {}
    return NotionBlock("b1", block_type, text, datetime(2026, 12, 2, tzinfo=UTC), False, {}, raw)


def test_fingerprint_fits_a_signed_bigint():
    values = [compute_simhash(f"ship report {n}") for n in range(200)]
    assert all(-(2**63) <= v < 2**63 for v in values)
    assert any(v < 0 for v in values)
    assert hamming_distance(-1, 2**63 - 1) == 1


async def _run_gate(block, existing_sync, classify):
    with (
        patch.object(edit_gate, "crud_notion_block_sync") as sync,
        patch.object(edit_gate, "sync_checkbox_from_notion", new=AsyncMock()),
        patch.object(edit_gate, "_existing_links", new=AsyncMock(return_value=[])),
        patch.object(edit_gate, "_handle_fresh_classification", new=classify),
    ):
        sync.get = AsyncMock(return_value=existing_sync)
        sync.create = AsyncMock(return_value=SimpleNamespace(id=uuid7()))
        sync.update = AsyncMock()
        sync.db_delete = AsyncMock()
        try:
            await edit_gate.process_changed_block(
                AsyncMock(), AsyncMock(), uuid7(), "p", "b1", [block], "page", Redactor()
            )
        except RuntimeError:
            pass
    return sync


@pytest.mark.asyncio
async def test_failed_new_block_keeps_no_watermark():
    sync = await _run_gate(_block("call Sam"), None, AsyncMock(side_effect=RuntimeError("boom")))
    sync.db_delete.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_edit_restores_the_old_watermark():
    old = {"id": uuid7(), "last_edited_time": datetime(2026, 12, 1, tzinfo=UTC), "content_fingerprint": 0}
    sync = await _run_gate(_block("call Sam"), old, AsyncMock(side_effect=RuntimeError("boom")))
    assert sync.update.await_args.kwargs["object"] == {
        "last_edited_time": old["last_edited_time"],
        "content_fingerprint": 0,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "block", [_block("  "), _block("Plans", "heading_1"), _block("old chore", "to_do", checked=True)]
)
async def test_skipped_blocks_are_watermarked_not_classified(block):
    classify = AsyncMock()
    sync = await _run_gate(block, None, classify)
    sync.create.assert_awaited_once()
    classify.assert_not_awaited()


@pytest.mark.asyncio
async def test_daily_cap_stops_the_check():
    blocks = [_block("one"), _block("two")]
    process = AsyncMock(side_effect=BudgetExceededError("cap"))
    with (
        patch.object(jobs, "decrypt_token", lambda _: "t"),
        patch.object(jobs, "search_accessible_pages", new=AsyncMock(return_value=[{"id": "p1"}, {"id": "p2"}])),
        patch.object(jobs, "crud_notion_shared_page") as pages,
        patch.object(jobs, "sync_shared_pages", new=AsyncMock()),
        patch.object(jobs, "fetch_all_blocks_recursive", new=AsyncMock(return_value=blocks)),
        patch.object(jobs, "record_notion_page_access", new=AsyncMock()),
        patch.object(jobs, "masked_page_context", new=AsyncMock(return_value=(Redactor(), "page"))),
        patch.object(jobs, "process_changed_block", new=process),
    ):
        pages.get_multi = AsyncMock(return_value={"data": []})
        await jobs.reconcile_notion_connection(AsyncMock(), AsyncMock(), {"access_token": "x", "user_id": uuid7()})
    assert process.await_count == 1


@pytest.mark.asyncio
async def test_revoked_page_shared_again_is_unrevoked():
    with patch.object(jobs, "crud_notion_shared_page") as pages:
        pages.get = AsyncMock(return_value={"id": uuid7(), "revoked_at": datetime.now(UTC)})
        pages.create, pages.update = AsyncMock(), AsyncMock()
        await jobs.sync_shared_pages(AsyncMock(), uuid7(), {"p1"})
    pages.create.assert_not_awaited()
    assert pages.update.await_args.kwargs["object"]["revoked_at"] is None


@pytest.mark.asyncio
async def test_notion_text_is_masked_for_the_model_and_restored_after():
    sent = {}

    async def fake_model(**kwargs):
        sent["messages"] = kwargs["messages"]
        return kwargs["validate"](
            '{"outcome": "actionable", "summary": "Call <<PHONE_1>>", '
            '"items": [{"item_type": "task", "title": "Call <<PHONE_1>>", "confidence": 0.9}]}'
        )

    redactor = Redactor()
    page = redactor.redact("Ring 415-555-0134 today")
    with (
        patch.object(notion_classification.service, "llm_service", new=object()),
        patch.object(notion_classification, "run_with_validation_retry", new=fake_model),
        patch.object(notion_classification, "record_pass", new=AsyncMock()) as passed,
        patch.object(notion_classification, "record_reinsertion", new=AsyncMock()) as put_back,
    ):
        result = await notion_classification.classify_fresh_block(
            uuid7(), page, _block("Ring 415-555-0134"), [], redactor
        )
    assert "555-0134" not in " ".join(m.content for m in sent["messages"])
    assert result.items[0].title == "Call 415-555-0134"
    passed.assert_awaited_once()
    put_back.assert_awaited_once()


@pytest.mark.parametrize(
    ("text", "kept"), [("Call Bola Adeyemi about the invoice", "Call "), ("Email John Smith today", "Email ")]
)
def test_a_to_do_verb_is_not_masked_as_part_of_the_name(text, kept):
    masked = Redactor().redact(text)
    assert masked.startswith(kept + "<<PERSON_")
