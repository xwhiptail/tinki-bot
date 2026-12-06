import sys
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import config
from tinki_test_support import (
    make_ctx,
)


class TestReminderHelpers:
    async def test_same_time_reminder_failure_remains_pending_and_retries(self):
        from datetime import datetime, timezone, timedelta

        due = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime('%Y-%m-%d %H:%M:%S')
        with self._connect() as conn:
            conn.executemany(
                "INSERT INTO reminders (user_id, channel_id, reminder_time, message) VALUES (?,?,?,?)",
                [('1', '10', due, 'first reminder'), ('1', '10', due, 'second reminder')],
            )
        channel = SimpleNamespace(send=AsyncMock(side_effect=[RuntimeError("delivery failed"), None, None]))
        self.cog.bot.fetch_user = AsyncMock(return_value=SimpleNamespace(mention="<@1>"))
        self.cog.bot.get_channel = MagicMock(return_value=channel)

        await self.cog.check_reminders.coro(self.cog)
        self.cog._delete_expired()
        with self._connect() as conn:
            assert conn.execute("SELECT message, sent FROM reminders").fetchall() == [('first reminder', 0)]

        await self.cog.check_reminders.coro(self.cog)
        with self._connect() as conn:
            assert conn.execute("SELECT message, sent FROM reminders").fetchall() == [('first reminder', 1)]
        assert [call.args[0] for call in channel.send.await_args_list] == [
            "<@1>, first reminder", "<@1>, second reminder", "<@1>, first reminder",
        ]

    def setup_method(self):
        import tempfile, os, sqlite3
        from cogs.reminders import Reminders
        self._tmp = tempfile.NamedTemporaryFile(suffix='.db', delete=False)
        self._tmp.close()
        self._db_path = self._tmp.name
        # Build cog, then redirect _connect to the temp DB for all subsequent calls.
        self.cog = Reminders(MagicMock())
        db_path = self._db_path
        self.cog._connect = lambda: sqlite3.connect(db_path)
        self.cog._create_table()   # re-create table in temp DB

    def teardown_method(self):
        import os
        try:
            os.unlink(self._db_path)
        except OSError:
            pass

    def _connect(self):
        import sqlite3
        return sqlite3.connect(self._db_path)

    def test_table_created_on_init(self):
        conn = self._connect()
        c = conn.cursor()
        c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='reminders'")
        assert c.fetchone() is not None
        conn.close()

    def test_delete_expired_removes_sent_past_reminders(self):
        from datetime import datetime, timezone, timedelta
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime('%Y-%m-%d %H:%M:%S')
        conn = self._connect()
        c = conn.cursor()
        c.execute(
            "INSERT INTO reminders (user_id, channel_id, reminder_time, message, sent) VALUES (?,?,?,?,1)",
            ('1', '1', past, 'old reminder')
        )
        conn.commit(); conn.close()

        self.cog._delete_expired()

        conn = self._connect()
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM reminders")
        assert c.fetchone()[0] == 0
        conn.close()

    def test_delete_expired_keeps_unsent_past_reminders(self):
        from datetime import datetime, timezone, timedelta
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime('%Y-%m-%d %H:%M:%S')
        conn = self._connect()
        c = conn.cursor()
        c.execute(
            "INSERT INTO reminders (user_id, channel_id, reminder_time, message, sent) VALUES (?,?,?,?,0)",
            ('1', '1', past, 'missed reminder')
        )
        conn.commit(); conn.close()

        self.cog._delete_expired()

        conn = self._connect()
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM reminders")
        assert c.fetchone()[0] == 1
        conn.close()

    async def test_check_reminders_continues_after_single_delivery_failure(self):
        from datetime import datetime, timezone, timedelta

        due = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime('%Y-%m-%d %H:%M:%S')
        conn = self._connect()
        c = conn.cursor()
        c.executemany(
            "INSERT INTO reminders (user_id, channel_id, reminder_time, message, sent) VALUES (?,?,?,?,0)",
            [
                ('1', '10', due, 'first reminder'),
                ('2', '10', due, 'second reminder'),
            ]
        )
        conn.commit()
        conn.close()

        self.cog.bot.fetch_user = AsyncMock(side_effect=[
            SimpleNamespace(mention="<@1>"),
            SimpleNamespace(mention="<@2>"),
        ])
        self.cog.bot.get_channel = MagicMock(return_value=None)
        channel = MagicMock()
        channel.name = config.CHANNEL_REMINDERS
        channel.send = AsyncMock(side_effect=[RuntimeError("boom"), None])
        self.cog.bot.get_all_channels = MagicMock(return_value=[channel])

        await self.cog.check_reminders.coro(self.cog)

        conn = self._connect()
        c = conn.cursor()
        c.execute("SELECT user_id, sent FROM reminders ORDER BY reminder_id")
        rows = c.fetchall()
        conn.close()

        assert rows == [('1', 0), ('2', 1)]

    async def test_check_reminders_uses_cached_user_before_fetching(self):
        from datetime import datetime, timezone, timedelta

        due = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime('%Y-%m-%d %H:%M:%S')
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO reminders (user_id, channel_id, reminder_time, message, sent) VALUES (?,?,?,?,0)",
                ('42', '10', due, 'cached reminder'),
            )
            conn.commit()
        conn.close()

        self.cog.bot.get_user = MagicMock(return_value=SimpleNamespace(mention="<@42>"))
        self.cog.bot.fetch_user = AsyncMock()
        channel = SimpleNamespace(send=AsyncMock())
        self.cog.bot.get_channel = MagicMock(return_value=channel)

        await self.cog.check_reminders.coro(self.cog)

        self.cog.bot.get_user.assert_called_once_with(42)
        self.cog.bot.fetch_user.assert_not_awaited()
        channel.send.assert_awaited_once_with("<@42>, cached reminder")


class TestReminderCommands(TestReminderHelpers):
    async def test_remind_shows_usage(self):
        ctx = make_ctx()

        await self.cog.remind.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with("Please follow this format: !remindme in X seconds/minutes/hours/days.")

    async def test_remindme_without_entries_reports_none(self):
        ctx = make_ctx()
        ctx.author = SimpleNamespace(id=123, mention="<@123>")

        await self.cog.remindme.callback(self.cog, ctx, args=None)

        ctx.send.assert_awaited_once_with("<@123>, you have no reminders set.")

    async def test_remindme_lists_upcoming_and_past(self):
        from datetime import datetime, timedelta, timezone

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        upcoming = (now + timedelta(minutes=10)).strftime('%Y-%m-%d %H:%M:%S')
        past = (now - timedelta(minutes=5)).strftime('%Y-%m-%d %H:%M:%S')
        conn = self._connect()
        c = conn.cursor()
        c.executemany(
            "INSERT INTO reminders (user_id, channel_id, reminder_time, message, sent) VALUES (?,?,?,?,0)",
            [
                ('123', '1', upcoming, 'future reminder'),
                ('123', '1', past, 'past reminder'),
            ]
        )
        conn.commit()
        conn.close()

        ctx = make_ctx()
        ctx.author = SimpleNamespace(id=123, mention="<@123>")

        await self.cog.remindme.callback(self.cog, ctx, args=None)

        assert ctx.send.await_count == 2
        assert "upcoming reminders" in ctx.send.await_args_list[0].args[0]
        assert "future reminder" in ctx.send.await_args_list[0].args[0]
        assert "past reminders" in ctx.send.await_args_list[1].args[0]
        assert "past reminder" in ctx.send.await_args_list[1].args[0]

    async def test_remindme_relative_time_creates_reminder_with_reply_link(self):
        ctx = make_ctx()
        ctx.author = SimpleNamespace(id=123, mention="<@123>")
        ctx.guild = SimpleNamespace(id=555)
        ctx.channel = SimpleNamespace(id=777)
        ctx.message = SimpleNamespace(id=888, reference=SimpleNamespace(message_id=999))

        await self.cog.remindme.callback(self.cog, ctx, args="in 2 hours, 30 minutes")

        ctx.send.assert_awaited_once()
        sent = ctx.send.await_args.args[0]
        assert "reminder set for" in sent
        conn = self._connect()
        c = conn.cursor()
        c.execute("SELECT message FROM reminders WHERE user_id='123'")
        stored = c.fetchone()[0]
        conn.close()
        assert stored == "Reminder! [Link](https://discord.com/channels/555/777/999)"

    async def test_remindme_in_dm_uses_at_me_link(self):
        ctx = make_ctx()
        ctx.author = SimpleNamespace(id=123, mention="<@123>")
        ctx.guild = None
        ctx.channel = SimpleNamespace(id=777)
        ctx.message = SimpleNamespace(id=888, reference=None)

        await self.cog.remindme.callback(self.cog, ctx, args="in 5 minutes")

        ctx.send.assert_awaited_once()
        conn = self._connect()
        stored = conn.execute("SELECT message FROM reminders WHERE user_id='123'").fetchone()[0]
        conn.close()
        assert stored == "Reminder! [Link](https://discord.com/channels/@me/777/888)"

    async def test_remindme_invalid_time_unit_reports_error(self):
        ctx = make_ctx()
        ctx.author = SimpleNamespace(id=123, mention="<@123>")
        ctx.guild = SimpleNamespace(id=555)
        ctx.channel = SimpleNamespace(id=777)
        ctx.message = SimpleNamespace(id=888, reference=None)

        await self.cog.remindme.callback(self.cog, ctx, args="in 3 fortnights")

        ctx.send.assert_awaited_once()
        assert "couldn't understand time unit" in ctx.send.await_args.args[0]

    async def test_deletereminder_deletes_owned_reminder(self):
        conn = self._connect()
        c = conn.cursor()
        c.execute(
            "INSERT INTO reminders (reminder_id, user_id, channel_id, reminder_time, message, sent) VALUES (?,?,?,?,?,0)",
            (7, '123', '1', '2099-01-01 00:00:00', 'owned reminder')
        )
        conn.commit()
        conn.close()

        ctx = make_ctx()
        ctx.author = SimpleNamespace(id=123, mention="<@123>")

        await self.cog.deletereminder.callback(self.cog, ctx, 7)

        ctx.send.assert_awaited_once_with("<@123>, reminder `7` deleted!")

    async def test_deletereminder_reports_missing_reminder(self):
        ctx = make_ctx()
        ctx.author = SimpleNamespace(id=123, mention="<@123>")

        await self.cog.deletereminder.callback(self.cog, ctx, 404)

        ctx.send.assert_awaited_once_with("<@123>, no reminder found with ID `404`.")

    async def test_currenttime_returns_timestamp_string(self):
        ctx = make_ctx()

        await self.cog.currenttime.callback(self.cog, ctx)

        ctx.send.assert_awaited_once()
        assert ctx.send.await_args.args[0].count(":") == 2
