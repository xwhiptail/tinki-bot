import asyncio
import logging
import sys
import traceback
import discord
from discord.ext import commands
from utils.runtime_bootstrap import prepare_fuzzywuzzy_runtime

prepare_fuzzywuzzy_runtime()
from fuzzywuzzy import process

import config

logging.basicConfig(level=logging.INFO)

COGS = [
    'cogs.self_heal',
    'cogs.bowling',
    'cogs.uma',
    'cogs.personas',
    'cogs.reminders',
    'cogs.emotes',
    'cogs.tracking',
    'cogs.ai',
    'cogs.historian',
    'cogs.utility',
    'cogs.admin',
    'cogs.url_filter',
    'cogs.muse',
    'cogs.studio_watch',
    'cogs.upload_reviews',
]


class TinkiBot(commands.Bot):
    async def setup_hook(self):
        for cog in COGS:
            await self.load_extension(cog)
        logging.info("setup_hook: loaded cogs = %s", list(self.cogs.keys()))

    async def on_error(self, event_method, *args, **kwargs):
        exc_type, exc, _ = sys.exc_info()
        tb_text = traceback.format_exc()
        logging.exception("Ignoring exception in %s", event_method)
        self_heal = self.cogs.get('SelfHeal')
        if self_heal is not None and exc is not None:
            self_heal.handle_exception(event_method, exc, tb_text)

def build_bot_intents():
    intents = discord.Intents.none()
    intents.guilds = True
    intents.members = True
    intents.messages = True
    intents.reactions = True
    intents.message_content = True
    intents.emojis_and_stickers = True
    return intents


intents = build_bot_intents()
bot = TinkiBot(command_prefix='!', intents=intents)


@bot.event
async def on_ready():
    logging.info("on_ready: cogs loaded = %s", list(bot.cogs.keys()))
    await bot.change_presence(activity=discord.Game(name="!commands"))
    admin_cog = bot.cogs.get('Admin')
    logging.info("on_ready: admin_cog = %s", admin_cog)
    if admin_cog and not getattr(bot, "_startup_tests_scheduled", False):
        bot._startup_tests_scheduled = True
        asyncio.create_task(admin_cog.run_startup_tests())


@bot.event
async def on_message(message):
    if message.author == bot.user:
        return
    if message.content.startswith('$'):
        return
    await bot.process_commands(message)


@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.CommandNotFound):
        attempted = ctx.invoked_with
        names = [cmd.name for cmd in bot.commands]
        extracted = process.extractOne(attempted, names) if names else None
        if extracted:
            match, score = extracted
            if score >= 60:
                await ctx.send(f"`!{attempted}` doesn't exist, genius. Did you mean `!{match}`?")
        return
    if isinstance(error, (commands.UserInputError, commands.CheckFailure, commands.CommandOnCooldown, commands.DisabledCommand)):
        return
    self_heal = bot.cogs.get('SelfHeal')
    if self_heal is not None:
        original = getattr(error, 'original', error)
        tb_text = ''.join(traceback.format_exception(type(original), original, original.__traceback__))
        source = f"!{ctx.command.qualified_name}" if getattr(ctx, "command", None) else "command"
        self_heal.handle_exception(source, original, tb_text)
    raise error


bot.run(config.TOKEN)
