"""Home's model card against a real Culler and a real (loopback) download: Get the model, then
Remove it (docs/CONTRIBUTING.md: no network without consent; nothing leaves this machine)."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from playwright.sync_api import Browser, expect

from culler.ai import models
from tests.browser.conftest import new_tab
from tests.browser.helpers import card_titled, texts_of
from tests.browser.inproc import serve_in_process
from tests.browser.test_copies_screen_real import POST
from tests.browser.test_model_card import NOT_RUN_YET, OFF, TITLE
from tests.fixtures import assert_in_temp
from tests.model_server import serve_bytes
from tests.test_safety_holding import FakeTrash

pytestmark = pytest.mark.browser

PAYLOAD = np.random.default_rng(11).bytes(2 * 1024 * 1024)


def test_get_and_remove_the_model_for_real(
    tmp_path: Path, chromium: Browser, problems: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path.resolve() / "in process"
    home = root / "home ö"
    assert_in_temp(root)
    (root / "Photos").mkdir(parents=True)
    models_dir = home / "models"
    sha = hashlib.sha256(PAYLOAD).hexdigest()
    with serve_bytes(PAYLOAD) as origin:
        spec = replace(models.DEFAULT, url=origin.url, size=len(PAYLOAD), sha256=sha)
        monkeypatch.setattr(models, "DEFAULT", spec)
        with (
            serve_in_process(root, FakeTrash(root / "bin"), home=home) as server,
            new_tab(chromium, server.address, problems) as page,
        ):
            page.goto("/")
            page.evaluate(POST, ["/api/libraries", {"path": str(root / "Photos")}])
            page.goto("/#/home")
            page.reload()
            card = card_titled(page, TITLE)
            expect(card.get_by_text(OFF)).to_be_visible()
            assert origin.requests == []  # nothing goes out before the user says yes
            card.locator("#model-get").click()
            dialog = page.get_by_role("dialog")
            expect(dialog).to_be_visible()
            assert origin.requests == []
            dialog.get_by_role("button", name="Download", exact=False).click()
            expect(card.get_by_text(NOT_RUN_YET)).to_be_visible(timeout=10_000)
            assert texts_of(card) == [TITLE, NOT_RUN_YET, "Remove the model"]

            files = [f for f in models_dir.iterdir() if f.name != ".lock"]  # the lock stays
            assert [f.suffix for f in files] == [".onnx"]
            for f in files:
                assert_in_temp(f)
                assert f.resolve().is_relative_to(root)
            assert hashlib.sha256(files[0].read_bytes()).hexdigest() == sha
            assert len(origin.requests) == 1

            card.locator("#model-remove").click()
            page.get_by_role("dialog").get_by_role("button", name="Remove the model").click()
            expect(card.get_by_text(OFF)).to_be_visible(timeout=10_000)
            left = [f.name for f in models_dir.iterdir()] if models_dir.exists() else []
            assert not [n for n in left if n.endswith((".onnx", ".part"))]
    assert problems == []
