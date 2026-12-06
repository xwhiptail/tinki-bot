import asyncio
import json
import logging
from pathlib import Path
import matplotlib.dates as mdates
from matplotlib.figure import Figure
import numpy as np
import seaborn as sns
import discord
from datetime import datetime, timezone
from discord.ext import commands
from scipy.stats import linregress

from config import BASE_DIR, SCORES_FILE, DATA_DIR, SCORE_PATTERN, USER_CATE_ID, user_matches
from utils.atomic_json import write_json_atomic

BOWLING_SCORE_EMOJI = "\U0001f3b3"
BOWLING_UNDO_EMOJI = "\u274c"
BOWLING_UNDO_CONFIRM_EMOJI = "\u21a9\ufe0f"
LEGACY_SCORES_FILES = (
    BASE_DIR / "scores.json",
    BASE_DIR.parent / "scores.json",
)


# Rendering runs in a worker thread (asyncio.to_thread), so it uses Figure
# objects rather than pyplot's shared global state.
def render_scores_graph(scores, path):
    dates = [s[1] for s in scores]
    vals = [s[0] for s in scores]
    fig = Figure()
    ax = fig.subplots()
    ax.scatter(dates, vals, color='blue', label='Scores')
    if len(scores) >= 2:
        x = np.array([d.timestamp() for d in dates])
        y = np.array(vals)
        if np.ptp(x) > 0:
            slope, intercept, r_value, *_ = linregress(x, y)
            ax.plot(dates, intercept + slope * x, color='red', label=f'Trendline (R={r_value:.2f})')
    ax.set_title("Jun's Bowling Scores Over Time")
    ax.set_xlabel('Date (MM-DD-YY)')
    ax.set_ylabel('Score')
    ax.legend()
    fig.tight_layout()
    ax.xaxis.set_major_formatter(mdates.DateFormatter('%m-%d-%Y'))
    ax.xaxis.set_major_locator(mdates.MonthLocator())
    fig.autofmt_xdate()
    fig.savefig(path)


def render_distribution_graph(vals, path):
    fig = Figure(figsize=(10, 6))
    ax = fig.subplots()
    sns.histplot(vals, bins=30, kde=True, color='blue', ax=ax)
    ax.set_title("Distribution of Jun's Bowling Scores")
    ax.set_xlabel('Score')
    ax.set_ylabel('Frequency')
    fig.tight_layout()
    fig.savefig(path)


class Bowling(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.scores = []
        self._load()

    def _load(self):
        data_path = Path(SCORES_FILE)
        source_path = self._find_scores_file(data_path)
        if source_path is None:
            self.scores = []
            return

        with source_path.open('r', encoding='utf-8') as f:
            data = json.load(f)

        self.scores = [
            (int(score), datetime.fromisoformat(ts)) for score, ts in data
        ]

        if source_path != data_path:
            self._save()

    def _find_scores_file(self, data_path: Path):
        if data_path.exists():
            return data_path

        for legacy_path in LEGACY_SCORES_FILES:
            if Path(legacy_path).exists():
                logging.info("Loading bowling scores from legacy path %s", legacy_path)
                return Path(legacy_path)

        return None

    def _save(self):
        Path(SCORES_FILE).parent.mkdir(parents=True, exist_ok=True)
        for i, (score, ts) in enumerate(self.scores):
            if ts.tzinfo is None or ts.tzinfo.utcoffset(ts) is None:
                self.scores[i] = (score, ts.replace(tzinfo=timezone.utc))
        unique = list({(s, t.isoformat()): (s, t) for s, t in self.scores}.values())
        unique.sort(key=lambda x: x[1])
        write_json_atomic(SCORES_FILE, [(s, t.isoformat()) for s, t in unique])

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.bot:
            return
        if not user_matches(message.author, USER_CATE_ID, '_cate') or not SCORE_PATTERN.match(message.content):
            return
        score_value = int(message.content)
        score_timestamp = message.created_at
        entry = (score_value, score_timestamp)
        if entry not in self.scores:
            self.scores.append(entry)
            self._save()
            avg = sum(s[0] for s in self.scores) / len(self.scores)
            if score_value > avg:
                confirm_msg = await message.channel.send(
                    f"Score of {score_value} on {score_timestamp.strftime('%Y-%m-%d %H:%M:%S')}UTC "
                    f"recorded for Jun! Great job, that's above your average of {avg:.2f}!",
                    silent=True,
                )
            else:
                confirm_msg = await message.channel.send(
                    f"Score of {score_value} on {score_timestamp.strftime('%Y-%m-%d %H:%M:%S')}UTC "
                    f"recorded for Jun. Your average is {avg:.2f}.",
                    silent=True,
                )
            await message.add_reaction("🎳")
            await confirm_msg.add_reaction("❌")
            asyncio.create_task(
                self._undo_window(confirm_msg, entry)
            )

    async def _undo_window(self, confirm_msg, entry):
        """Wait 30 s for _cate to react ❌ and undo the score if she does."""
        def check(reaction, user):
            return (
                str(reaction.emoji) == '❌'
                and reaction.message.id == confirm_msg.id
                and user_matches(user, USER_CATE_ID, '_cate')
                and not user.bot
            )

        try:
            await self.bot.wait_for('reaction_add', timeout=30.0, check=check)
            # _cate reacted — remove the entry and confirm
            if entry in self.scores:
                self.scores.remove(entry)
                self._save()
            await confirm_msg.edit(content=f"~~{confirm_msg.content}~~ Score undone. ↩️")
            try:
                await confirm_msg.clear_reactions()
            except (discord.Forbidden, discord.HTTPException):
                pass
        except Exception as exc:
            # Timeout is the normal path; anything else (e.g. a failed save) gets logged.
            if not isinstance(exc, asyncio.TimeoutError):
                logging.exception("Bowling undo window failed")
            try:
                await confirm_msg.remove_reaction('❌', confirm_msg.guild.me)
            except (discord.Forbidden, discord.HTTPException, AttributeError):
                pass

    @commands.command(name='pb')
    async def personal_best(self, ctx):
        if not self.scores:
            await ctx.send("No scores found for Jun.")
            return
        await ctx.send(f"Jun's personal best score is: {max(s[0] for s in self.scores)}")

    @commands.command(name='avg')
    async def average_score(self, ctx):
        if not self.scores:
            await ctx.send("No scores found for Jun.")
            return
        avg = sum(s[0] for s in self.scores) / len(self.scores)
        await ctx.send(f"Jun's average score is: {avg:.2f}")

    @commands.command(name='median')
    async def median_score(self, ctx):
        if not self.scores:
            await ctx.send("No scores found for Jun.")
            return
        vals = sorted(s[0] for s in self.scores)
        n = len(vals)
        median = (vals[n // 2 - 1] + vals[n // 2]) / 2 if n % 2 == 0 else vals[n // 2]
        await ctx.send(f"Jun's median score is: {median:.2f}")

    @commands.command(name='all')
    async def all_scores(self, ctx):
        try:
            if not self.scores:
                await ctx.send("No scores found for Jun.")
                return
            seen = set()
            unique = []
            for score, ts in self.scores:
                if ts not in seen:
                    unique.append((score, ts))
                    seen.add(ts)
            response = "Jun's scores:\n"
            for score, ts in sorted(unique, key=lambda x: x[1]):
                line = f"Score: {score} on {ts.strftime('%Y-%m-%d %H:%M:%S')}\n"
                if len(response) + len(line) > 2000:
                    await ctx.send(response)
                    response = "Jun's scores (contd.):\n"
                response += line
            await ctx.send(response)
            logging.info("Processed !all command successfully.")
        except Exception as e:
            logging.error(f"Error in !all command: {e}")
            await ctx.send("An error occurred while processing the command.")

    @commands.command(name='delete')
    async def delete_score(self, ctx, *, timestamp_str):
        try:
            target = datetime.strptime(timestamp_str, '%Y-%m-%d %H:%M:%S')
            matches = [
                (s, t) for s, t in self.scores
                if t.date() == target.date()
                and t.hour == target.hour
                and t.minute == target.minute
            ]
            if not matches:
                await ctx.send("Score with the given timestamp not found.")
            elif len(matches) == 1:
                self.scores.remove(matches[0])
                self._save()
                await ctx.send(f"Score from {matches[0][1].strftime('%Y-%m-%d %H:%M:%S')} deleted.")
            else:
                lines = "\n".join(f"{i+1}. Score: {s} on {t.strftime('%Y-%m-%d %H:%M:%S')}" for i, (s, t) in enumerate(matches))
                await ctx.send(f"Multiple scores found:\n{lines}")
        except ValueError:
            await ctx.send("Invalid timestamp format. Use %Y-%m-%d %H:%M:%S.")

    @commands.command(name='add')
    async def add_score(self, ctx, score: int, *, timestamp_str: str):
        try:
            ts = datetime.strptime(timestamp_str, '%Y-%m-%d %H:%M:%S')
            self.scores.append((score, ts))
            self._save()
            await ctx.send(f"Added score {score} on {ts.strftime('%Y-%m-%d %H:%M:%S')}.")
        except ValueError:
            await ctx.send("Invalid timestamp format. Please use %Y-%m-%d %H:%M:%S.")

    @commands.command(name='bowlinggraph')
    async def graph_scores(self, ctx):
        if not self.scores:
            await ctx.send("No scores found for Jun.")
            return
        try:
            path = str(DATA_DIR / "scores_graph.png")
            await asyncio.to_thread(render_scores_graph, list(self.scores), path)
            await ctx.send(file=discord.File(path))
        except Exception as e:
            await ctx.send(f"Error generating graph: {e}")

    @commands.command(name='bowlingdistgraph')
    async def distribution_graph(self, ctx):
        if not self.scores:
            await ctx.send("No scores found for Jun.")
            return
        try:
            path = str(DATA_DIR / "distribution_graph.png")
            await asyncio.to_thread(render_distribution_graph, [s[0] for s in self.scores], path)
            await ctx.send(file=discord.File(path))
        except Exception as e:
            await ctx.send(f"Error generating graph: {e}")


async def setup(bot):
    await bot.add_cog(Bowling(bot))
