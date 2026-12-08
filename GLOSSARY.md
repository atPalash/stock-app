# Query subscriptions

Users submit stock-screening queries to the bot and can subscribe to have a
query re-run automatically at a chosen interval.

## Language

**Query**:
A Gherkin Feature/Scenario/Given/When/Then stock-screening definition a user
submits to the bot, either directly or converted from natural language.
_Avoid_: code, prompt, script

**Subscription**:
A user's persisted **Query**, kept with its **Subscription interval** and most
recent results, that the bot re-runs automatically and notifies the user about
when results change.
_Avoid_: alert, watch, subs

**Subscription interval**:
How often a **Subscription** is re-run, chosen from 5m, 15m, 30m, 1h, 1d, 1wk.
_Avoid_: schedule, frequency, cron
