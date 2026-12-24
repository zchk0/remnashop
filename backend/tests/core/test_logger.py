import logging
from pathlib import Path

import httpx
import pytest
from loguru import logger
from pydantic import BaseModel, ValidationError
from remnapy.rapid.client import BaseController

import app.core.logger as logger_module
from app.core.config import AppConfig
from app.core.logger import InterceptHandler, redact_exception, setup_logger
from tests.fakes.log_sink import restore_stderr_sink


def test_intercept_handler_masks_bot_token_in_url() -> None:
    messages: list[str] = []
    sink_id = logger.add(messages.append, format="{message}")
    try:
        record = logging.LogRecord(
            name="httpx",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="HTTP Request: %s %s",
            args=("POST", "https://api.telegram.org/bot123456:AAH-dummy_Token/setMyCommands"),
            exc_info=None,
        )
        InterceptHandler().emit(record)
    finally:
        logger.remove(sink_id)

    assert messages == ["HTTP Request: POST https://api.telegram.org/bot<redacted>/setMyCommands\n"]


def test_intercept_handler_masks_a_payment_signature_in_url() -> None:
    messages: list[str] = []
    sink_id = logger.add(messages.append, format="{message}")
    url = "https://auth.robokassa.ru/Merchant/WebService/Service.asmx/OpStateExt"
    try:
        record = logging.LogRecord(
            name="httpx",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="HTTP Request: %s %s",
            args=("GET", f"{url}?MerchantLogin=shop&InvoiceID=7&Signature=0123abcd"),
            exc_info=None,
        )
        InterceptHandler().emit(record)
    finally:
        logger.remove(sink_id)

    assert messages == [
        f"HTTP Request: GET {url}?MerchantLogin=shop&InvoiceID=7&Signature=<redacted>\n"
    ]


class _PanelUser(BaseModel):
    username: str
    id: int


def test_a_panel_answer_the_sdk_cannot_parse_is_logged_without_its_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    messages: list[str] = []
    monkeypatch.setattr(logging.getLogger(), "handlers", [InterceptHandler()])
    sink_id = logger.add(messages.append, format="{message}")
    answer = httpx.Response(
        200,
        json={"id": "hidden-id", "vlessUuid": "hidden-key"},
        request=httpx.Request("GET", "https://panel.example.com/api/users/1"),
    )
    try:
        with pytest.raises(ValidationError):
            BaseController(httpx.AsyncClient())._handle_response(answer, _PanelUser)
    finally:
        logger.remove(sink_id)

    assert messages == [
        "Pydantic validation error\nModel: _PanelUser\n"
        "Errors: missing ('username',), int_parsing ('id',)\n"
    ]


def test_each_process_writes_its_own_log_file(
    config: AppConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(logger_module, "LOG_DIR", tmp_path)
    root_handlers = logging.getLogger().handlers[:]
    log_config = config.log.model_copy(update={"to_file": True})
    try:
        setup_logger(config.model_copy(update={"log": log_config}), "api")
        logger.info("x")
    finally:
        restore_stderr_sink()
        logging.getLogger().handlers = root_handlers

    assert [p.name for p in tmp_path.iterdir()] == ["remnashop-api.log"]


def test_a_logged_exception_does_not_carry_the_bot_token() -> None:
    messages: list[str] = []
    logger.configure(patcher=redact_exception)
    sink_id = logger.add(messages.append, format="{message}")
    try:
        try:
            raise RuntimeError(
                "400, url='https://api.telegram.org/file/bot123456:AAH-secret/x.webp'"
            )
        except RuntimeError:
            logger.exception("download failed")
    finally:
        logger.remove(sink_id)
        logger.configure(patcher=lambda _record: None)

    assert "AAH-secret" not in "".join(messages)
    assert "RuntimeError" in "".join(messages)
