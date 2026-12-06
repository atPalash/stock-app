"""Regression tests for the Discord modal execute callbacks.

Issue #42: "Subscribing to query gives error invalid input type list".

``TextModal`` hands a ``list[str]`` of gherkin queries to its execute
callback. The subscribe/unsubscribe callbacks used to forward that whole list
to redis (``hset``/``hdel``), which redis-py rejects with
``DataError: Invalid input of type: 'list'``. The same contract drift also
broke the admin debug and backtest callbacks, which expect plain strings.

The callbacks must unwrap the list before handing it over.
"""
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
os.environ.setdefault("TZ", "Asia/Kolkata")
os.environ.setdefault("CONFIG_FILE", str(REPO_ROOT / "config.yaml"))

import fakeredis

from pytick.bot.discordbot import BotConfig, DiscordBot, TextModal
from pytick.query import steps
from pytick.scheduler.event_handler import EventHandler
from pytick.utility.convo_store import ConvoStore
from pytick.utility.utility import RetVal, clean_gherkin

GHERKIN = """Feature: pytick llm
Scenario: EMA10 rate analysis
Given stocks from list TCS, INFY
When let ema10 = latest in 1 samples of day close ema 10
Then list buy = tickers with (ema10 > 0)"""


@pytest.fixture(autouse=True)
def gherkin_env(monkeypatch):
    """Make gherkin validation deterministic, independent of config load order."""
    monkeypatch.setattr(steps, "tickers", ["TCS", "INFY"])
    monkeypatch.setattr(
        steps.StepData, "indicator", ["sma", "ema", "atr", "vwap", "rvol", "rsi"])
    monkeypatch.setattr(
        steps.StepData, "interval", ["minute5", "minute15", "day"])


def make_bot(redis_client, admin_ids=None) -> DiscordBot:
    convo_store = ConvoStore(redis_client, tz="Asia/Kolkata")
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
        convo_store=convo_store,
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
        admin_ids=admin_ids or [],
        event_handler=EventHandler(),
    )
    return DiscordBot(config=bot_config)


def make_interaction(user_id: int) -> MagicMock:
    interaction = MagicMock(spec=discord.Interaction)
    interaction.user = MagicMock()
    interaction.user.id = user_id
    interaction.response.defer = AsyncMock()
    interaction.response.send_modal = AsyncMock()
    interaction.followup.send = AsyncMock()
    return interaction


def sent_contents(interaction: MagicMock) -> list[str]:
    return [call.kwargs.get("content", "") for call in
            interaction.followup.send.call_args_list]


def register_user(bot: DiscordBot, user_id: int) -> None:
    bot.convo_store.set_user(
        user_id=user_id, user_name="tester", display_name="Tester")


def submitted_modal(interaction: MagicMock) -> TextModal:
    modal = interaction.response.send_modal.call_args[0][0]
    assert isinstance(modal, TextModal)
    return modal


@pytest.mark.asyncio
async def test_query_subscribe_stores_query_as_string():
    """Subscribe must persist the gherkin string, not the list of queries."""
    redis_client = fakeredis.FakeRedis(decode_responses=True)
    bot = make_bot(redis_client)
    user_id = 4242
    register_user(bot, user_id)

    interaction = make_interaction(user_id)
    await bot.query_subscribe(
        interaction, discord.app_commands.Choice(name="5 minutes", value="5m"))

    modal = submitted_modal(interaction)
    modal.inputs[0]._value = GHERKIN

    with patch.object(bot.convo_store, "subscribe_query",
                      wraps=bot.convo_store.subscribe_query) as spy:
        await modal.on_submit(interaction)

    query = clean_gherkin(GHERKIN)
    assert spy.call_count == 1
    assert spy.call_args.kwargs["query"] == query
    assert isinstance(spy.call_args.kwargs["query"], str)

    subscriptions = bot.convo_store.get_user_subs(user_id=user_id)
    assert list(subscriptions.keys()) == [query]
    assert json.loads(subscriptions[query])["interval"] == "5m"

    contents = sent_contents(interaction)
    assert any("Subscribed" in content for content in contents)
    assert not any("Invalid input of type" in content for content in contents)


@pytest.mark.asyncio
async def test_query_unsubscribe_removes_subscription():
    """Unsubscribe must delete the gherkin string, not the list of queries."""
    redis_client = fakeredis.FakeRedis(decode_responses=True)
    bot = make_bot(redis_client)
    user_id = 4343
    register_user(bot, user_id)

    query = clean_gherkin(GHERKIN)
    bot.convo_store.subscribe_query(
        user_id=user_id, query=query, data={"interval": "5m", "results": []})
    assert bot.convo_store.get_user_subs(user_id=user_id) != {}

    interaction = make_interaction(user_id)
    await bot.query_unsubscribe(interaction)

    modal = submitted_modal(interaction)
    modal.inputs[0]._value = GHERKIN

    with patch.object(bot.convo_store, "unsubscribe_query",
                      wraps=bot.convo_store.unsubscribe_query) as spy:
        await modal.on_submit(interaction)

    assert spy.call_count == 1
    assert spy.call_args.kwargs["query"] == query
    assert isinstance(spy.call_args.kwargs["query"], str)

    assert bot.convo_store.get_user_subs(user_id=user_id) == {}

    contents = sent_contents(interaction)
    assert any("Un-subscribed" in content for content in contents)
    assert not any("Invalid input of type" in content for content in contents)


@pytest.mark.asyncio
async def test_admin_debug_passes_raw_command_text():
    """Debug modal must forward the raw command string, not the query list."""
    redis_client = fakeredis.FakeRedis(decode_responses=True)
    user_id = 4444
    bot = make_bot(redis_client, admin_ids=[user_id])
    register_user(bot, user_id)

    interaction = make_interaction(user_id)
    await bot.admin_debug(interaction)

    modal = submitted_modal(interaction)
    command = "--command health"
    modal.inputs[0]._value = command

    with patch.object(bot, "_DiscordBot__do_debug",
                      new=AsyncMock(return_value=RetVal(status=True, message="ok"))) as spy:
        await modal.on_submit(interaction)

    assert spy.call_count == 1
    assert spy.call_args.kwargs["message"] == command
    assert isinstance(spy.call_args.kwargs["message"], str)


@pytest.mark.asyncio
async def test_query_bt_passes_message_string_and_query_list():
    """Backtest modal must forward a string message and the list of queries."""
    redis_client = fakeredis.FakeRedis(decode_responses=True)
    bot = make_bot(redis_client)
    user_id = 4545
    register_user(bot, user_id)

    interaction = make_interaction(user_id)
    await bot.query_bt(interaction, window=10, stop_loss_percent=1.0,
                       number_of_queries=1)

    modal = submitted_modal(interaction)
    modal.inputs[0]._value = GHERKIN

    with patch.object(bot, "_DiscordBot__do_backtest",
                      new=AsyncMock(return_value=RetVal(status=True, message=""))) as spy:
        await modal.on_submit(interaction)

    assert spy.call_count == 1
    message = spy.call_args.kwargs["message"]
    queries = spy.call_args.kwargs["queries"]
    assert isinstance(message, str)
    assert message == clean_gherkin(GHERKIN)
    assert queries == [clean_gherkin(GHERKIN)]


def test_convo_store_accepts_plain_string_query():
    """Subscription storage keeps its string contract for direct callers."""
    redis_client = fakeredis.FakeRedis(decode_responses=True)
    convo_store = ConvoStore(redis_client, tz="Asia/Kolkata")

    convo_store.subscribe_query(
        user_id=7, query="Feature: x", data={"interval": "5m", "results": []})
    assert list(convo_store.get_user_subs(user_id=7).keys()) == ["Feature: x"]
    assert convo_store.unsubscribe_query(user_id=7, query="Feature: x") is True
    assert convo_store.get_user_subs(user_id=7) == {}
