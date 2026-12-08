"""Regression tests for the modal submit -> execute callback seam (issue #42).

``TextModal`` hands its execute callback a ``list[str]`` of cleaned queries,
because one modal can collect several queries (backtest). Single-query
callbacks (subscribe, unsubscribe, admin debug) need the one query string;
the backtest callback keeps the list and derives a string message from it.
Forwarding the whole list to redis raises
``DataError: Invalid input of type: 'list'`` on subscribe/unsubscribe.

These tests drive the real ``TextModal.on_submit`` into the real DiscordBot
callbacks with fakeredis backing ``ConvoStore``: no live Discord, redis, or
LLM. Assertions observe stored subscriptions and messages sent to the user;
only the backtest/debug execution itself (an external boundary) is stubbed,
to observe the string/list contract it receives.
"""
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
os.environ.setdefault("TZ", "Asia/Kolkata")
os.environ.setdefault("CONFIG_FILE", str(REPO_ROOT / "config.yaml"))

import fakeredis  # noqa: E402

from pytick.bot.discordbot import BotConfig, DiscordBot, TextModal  # noqa: E402
from pytick.query import steps  # noqa: E402
from pytick.utility.convo_store import ConvoStore  # noqa: E402
from pytick.utility.utility import RetVal  # noqa: E402

# Already in cleaned form: clean_gherkin() is the identity on these literals.
GHERKIN = """Feature: pytick llm
Scenario: EMA10 rate analysis
Given stocks from list TCS, INFY
When let ema10 = latest in 1 samples of day close ema 10
Then list buy = tickers with (ema10 > 0)"""

OTHER_GHERKIN = """Feature: pytick llm
Scenario: SMA20 rate analysis
Given stocks from list TCS
When let sma20 = latest in 1 samples of day close sma 20
Then list buy = tickers with (sma20 > 0)"""


@pytest.fixture(autouse=True)
def deterministic_gherkin_validation(monkeypatch):
    """Pin validator vocabularies so parse results do not depend on config
    files loaded at import time."""
    monkeypatch.setattr(steps, "tickers", ["TCS", "INFY"])
    monkeypatch.setattr(
        steps.StepData, "indicator",
        ["sma", "ema", "atr", "vwap", "rvol", "rsi"])
    monkeypatch.setattr(
        steps.StepData, "interval",
        ["minute5", "minute15", "minute30", "hour", "day", "week", "month"])


def make_bot(redis_client, admin_ids=()) -> DiscordBot:
    bot_config = BotConfig(
        token="fake-token",
        command_prefix="/",
        query_handler=MagicMock(),
        notification_handler=MagicMock(),
        llm_convert_msg="",
        tz="Asia/Kolkata",
        schedules={},
        zerodha_df=pd.DataFrame(),
        trading_view_url="",
        google_finance_url="",
        zerodha_url="",
        link_type="zerodha",
        backtest_iterations=1,
        convo_store=ConvoStore(redis_client, tz="Asia/Kolkata"),
        convo_ttl_seconds=900,
        modal_timeout=60,
        llm_timeout=30,
        guild_id=0,
        ollama_model="gemma3",
        openai_model="gpt-5.4",
        llm_prompt="",
        retry_prompt="",
        joining_prompt="",
        disclaimer="",
        admin_ids=list(admin_ids),
        event_handler=MagicMock(),
    )
    return DiscordBot(config=bot_config)


def make_interaction(user_id: int) -> MagicMock:
    interaction = MagicMock(spec=discord.Interaction)
    interaction.user.id = user_id
    interaction.response.defer = AsyncMock()
    interaction.response.send_modal = AsyncMock()
    interaction.followup.send = AsyncMock()
    return interaction


def register_user(bot: DiscordBot, user_id: int) -> None:
    bot.convo_store.set_user(
        user_id=user_id, user_name="tester", display_name="Tester")


def modal_from(interaction: MagicMock) -> TextModal:
    modal = interaction.response.send_modal.call_args[0][0]
    assert isinstance(modal, TextModal)
    return modal


async def submit(modal: TextModal, interaction: MagicMock, *values: str) -> None:
    assert len(modal.inputs) == len(values)
    for field, value in zip(modal.inputs, values):
        field._value = value
    await modal.on_submit(interaction)


def sent_contents(interaction: MagicMock) -> list[str]:
    return [call.kwargs.get("content", "")
            for call in interaction.followup.send.call_args_list]


@pytest.fixture()
def bot_and_user():
    user_id = 4242
    bot = make_bot(fakeredis.FakeRedis(decode_responses=True))
    register_user(bot, user_id)
    return bot, user_id


@pytest.mark.asyncio
async def test_subscribing_stores_the_query_string_with_its_interval(bot_and_user):
    bot, user_id = bot_and_user
    interaction = make_interaction(user_id)

    await bot.query_subscribe(
        interaction, discord.app_commands.Choice(name="5 minutes", value="5m"))
    await submit(modal_from(interaction), interaction, GHERKIN)

    subscriptions = bot.convo_store.get_user_subs(user_id=user_id)
    assert list(subscriptions.keys()) == [GHERKIN]
    assert json.loads(subscriptions[GHERKIN]) == {
        "interval": "5m", "results": []}

    contents = sent_contents(interaction)
    assert any("Subscribed" in content for content in contents)
    assert not any("Invalid input of type" in content for content in contents)


@pytest.mark.asyncio
async def test_unsubscribing_with_exact_query_removes_the_subscription(bot_and_user):
    bot, user_id = bot_and_user
    bot.convo_store.subscribe_query(
        user_id=user_id, query=GHERKIN,
        data={"interval": "5m", "results": []})

    interaction = make_interaction(user_id)
    await bot.query_unsubscribe(interaction)
    await submit(modal_from(interaction), interaction, GHERKIN)

    assert bot.convo_store.get_user_subs(user_id=user_id) == {}
    contents = sent_contents(interaction)
    assert any("Un-subscribed" in content for content in contents)
    assert not any("Invalid input of type" in content for content in contents)


@pytest.mark.asyncio
async def test_unsubscribing_with_different_query_keeps_the_subscription(bot_and_user):
    bot, user_id = bot_and_user
    bot.convo_store.subscribe_query(
        user_id=user_id, query=GHERKIN,
        data={"interval": "5m", "results": []})

    interaction = make_interaction(user_id)
    await bot.query_unsubscribe(interaction)
    await submit(modal_from(interaction), interaction, OTHER_GHERKIN)

    assert list(bot.convo_store.get_user_subs(user_id=user_id).keys()) == [GHERKIN]
    contents = sent_contents(interaction)
    assert any("Failed unsubscribe" in content for content in contents)
    assert not any("Invalid input of type" in content for content in contents)


@pytest.mark.asyncio
async def test_backtest_receives_string_message_and_full_query_list(
        bot_and_user, monkeypatch):
    bot, user_id = bot_and_user
    do_backtest = AsyncMock(return_value=RetVal(status=True, message=""))
    monkeypatch.setattr(bot, "_DiscordBot__do_backtest", do_backtest)

    interaction = make_interaction(user_id)
    await bot.query_bt(
        interaction, window=10, stop_loss_percent=1.0, number_of_queries=2)
    await submit(modal_from(interaction), interaction, GHERKIN, OTHER_GHERKIN)

    assert do_backtest.call_count == 1
    message = do_backtest.call_args.kwargs["message"]
    queries = do_backtest.call_args.kwargs["queries"]
    assert isinstance(message, str)
    assert GHERKIN in message
    assert OTHER_GHERKIN in message
    assert queries == [GHERKIN, OTHER_GHERKIN]


@pytest.mark.asyncio
async def test_admin_debug_receives_the_raw_command_text(monkeypatch):
    user_id = 4444
    bot = make_bot(fakeredis.FakeRedis(decode_responses=True),
                   admin_ids=[user_id])
    register_user(bot, user_id)
    do_debug = AsyncMock(return_value=RetVal(status=True, message="ok"))
    monkeypatch.setattr(bot, "_DiscordBot__do_debug", do_debug)

    interaction = make_interaction(user_id)
    await bot.admin_debug(interaction)
    await submit(modal_from(interaction), interaction, "--command health")

    assert do_debug.call_count == 1
    message = do_debug.call_args.kwargs["message"]
    assert isinstance(message, str)
    assert message == "--command health"
