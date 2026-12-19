# -*- coding: utf8 -*-
import asyncio
import importlib
import logging
import sys
import traceback
import json
import os
import time
from datetime import datetime

from dotenv import load_dotenv

import discord
from discord.ext.commands import Bot
from openai import AsyncOpenAI

# check Python version
if sys.version_info < (3, 11):
    raise RuntimeError("Invalid version number, please use at least Python 3.11.")

# check to make sure this submodule is initialized
try:
    from cogs.utils.BotUtils import bot_utils as utils
    from cogs.utils.BotUtils.bot_control import BotControl
except ImportError as exc:
    ERRMSG = ("The BotUtils submodule is not initialized.\n"
              "Please run 'git submodule update --init --recursive' to initialize it.")
    exc.add_note(ERRMSG)
    raise
from cogs.utils import helper_functions as hf
from cogs.database import create_database_tables
from cogs.utils.traceback_store import TracebackStore

logger = logging.getLogger(__name__)

JSON_STATE = ('db', 'stats', 'message_queue')
INITIAL_EXTENSIONS = (
    'main', 'owner', 'admin', 'channel_mods', 'general', 'logger',
    'math', 'questions', 'stats', 'submod', 'events', 'interactions',
    'clubs', 'jpserv', 'message', 'user_interactions', 'dictionary',
    'damer', 'heartbeat', 'dropdown', 'image_spam', 'cnserver',
    'english_dictionary', 'quotes', 'ai', 'web_admin',
)


def _clear_web_admin_package():
    # discord.py only clears cogs.web_admin and its children during a reload.
    removed = {
        name: sys.modules.pop(name)
        for name in tuple(sys.modules)
        if name == 'web_admin' or name.startswith('web_admin.')
    }
    importlib.invalidate_caches()
    return removed


# noinspection lines to fix pycharm error saying Intents doesn't have members and Intents is read-only
intents = discord.Intents.default()
# noinspection PyUnresolvedReferences,PyDunderSlots
intents.members = True
# noinspection PyUnresolvedReferences,PyDunderSlots
intents.message_content = True
dir_path = os.path.dirname(os.path.realpath(__file__))

try:
    with open(f"{dir_path}/.env", 'r', encoding='utf-8') as f:
        pass
except FileNotFoundError:
    txt = """BOT_TOKEN=\nTRACEBACK_LOGGING_CHANNEL=\nBOT_TEST_CHANNEL=\nOWNER_ID=\nGCSE_API="""
    with open(f'{dir_path}/.env', 'w', encoding='utf-8') as f:
        f.write(txt)
    print("I've created a .env file for you, go in there and put your bot token in the file, as well as a "
          "spot to put a channel ID for a channel for logging tracebacks.\n"
          "There is also a spot for your GCSE api key if you have one, \n"
          "but if you don't you can leave that blank.")
    exit()

# Credentials
load_dotenv(f'{dir_path}/.env')

if not os.getenv("BOT_TOKEN"):
    raise discord.LoginFailure(
        "You need to add your bot token to the .env file in your bot folder.")
if not os.getenv("TRACEBACK_LOGGING_CHANNEL") or not os.getenv("BOT_TEST_CHANNEL"):
    raise discord.LoginFailure("Add the IDs for a logging channel and a tracebacks channel into the .env file "
                               "in your bot folder.")

# Change these two values to channel IDs in your testing server if you are forking the bot
TRACEBACK_LOGGING_CHANNEL = int(os.getenv("TRACEBACK_LOGGING_CHANNEL", "0"))
BOT_TEST_CHANNEL = int(os.getenv("BOT_TEST_CHANNEL", "0"))

t_start = datetime.now()

max_messages = 10000


def prefix(bot: "Rai", msg: discord.Message) -> str:
    if not bot.user:
        raise Exception("Something is weird...")
    if bot.user.name == "Rai":
        default = ';'
    else:
        default = 'r;'
    if msg.guild:
        if 'prefix' not in bot.db:  # pyright: ignore[reportAttributeAccessIssue]
            bot.db['prefix'] = {}  # pyright: ignore[reportAttributeAccessIssue]
        return bot.db['prefix'].get(str(msg.guild.id), default)  # pyright: ignore[reportAttributeAccessIssue]
    else:
        return default


class Rai(Bot):
    openai: AsyncOpenAI
    message_queue: "hf.MessageQueue"
    db: dict
    stats: dict
    language_detection: bool
    
    def __init__(self):
        super().__init__(description="Bot by Ryry013#9234", command_prefix=prefix,
                         help_command=None, intents=intents, max_messages=max_messages)
        self.max_messages: int = max_messages
        self.db: dict = {}
        self.stats: dict = {}
        self.language_detection: bool = False
        self.database_tables_ready = False
        self.control = None
        self._json_state_loaded = False
        self._shutdown_task = None
        self.t_start = t_start
        self.t_start_monotonic = time.monotonic()
        print('starting loading of jsons')
        # Create JSON files if they don't exist
        if not os.path.exists(f"{dir_path}/db.json"):
            db = open(f"{dir_path}/db.json", 'w', encoding='utf-8')
            new_db = {'ultraHardcore': {}, 'hardcore': {}, 'welcome_message': {}, 'roles': {}, 'ID': {},
                      'mod_channel': {}, 'mod_role': {}, 'deletes': {}, 'nicknames': {}, 'edits': {},
                      'leaves': {}, 'reactions': {}, 'captcha': {}, 'bans': {}, 'kicks': {}, 'welcomes': {},
                      'auto_bans': {}, 'global_blacklist': {}, 'super_voicewatch': {}, 'report': {},
                      'super_watch': {}, 'prefix': {}, 'questions': {}, 'mutes': {}, 'submod_role': {},
                      'colors': {}, 'submod_channel': {}, 'SAR': {}, 'channel_mod': {}, 'channel_mods': {},
                      'modlog': {}, 'dbtest': {}, 'modsonly': {}, 'voice_mutes': {},
                      'selfmute': {}, 'voicemod': {}, 'staff_ping': {}, 'voice': {}, 'new_user_watch': {},
                      'reactionroles': {}, 'pmbot': {}, 'joins': {}, 'timed_voice_role': {}, 'banlog': {},
                      'bansub': {}, 'forcehardcore': [], 'wordfilter': {}, 'ignored_servers': [], 'antispam': {},
                      'risk': {}, 'guildstats': {}, 'bannedservers': [], 'persistent_embeds': {},
                      'spvoice': [], 'spam_links': [], 'voice_lock': {}, "helper_role": {}, "helper_channel": {},
                      'channels': {}, 'joindates': {}, 'quotes': {}}
            # A lot of these are unnecessary now but I'll fix that later when I make a new database
            print("Creating default values for database.")
            json.dump(new_db, db)
            db.close()
        if not os.path.exists(f"{dir_path}/stats.json"):
            db = open(f"{dir_path}/stats.json", 'w', encoding='utf-8')
            print("Creating new stats database.")
            json.dump({}, db)
            db.close()
        if not os.path.exists(f"{dir_path}/message_queue.json"):
            db = open(f"{dir_path}/message_queue.json", 'w', encoding='utf-8')
            print("Creating new message_queue database.")
            json.dump({}, db)
            db.close()

    async def load_extension(self, name, *, package=None):
        # Startup takes one baseline for all initial extensions. discord.py also
        # routes reload_extension through this method when it loads the new cog.
        if self.database_tables_ready:
            async with self.traceback_store.revisions.loading():
                return await super().load_extension(name, package=package)
        return await super().load_extension(name, package=package)

    async def reload_extension(self, name, *, package=None):
        full_name = importlib.util.resolve_name(name, package) if package else name
        previous_web_admin = None
        if full_name == 'cogs.web_admin' and full_name in self.extensions:
            previous_web_admin = _clear_web_admin_package()
        try:
            await super().reload_extension(name, package=package)
        except Exception:
            if previous_web_admin is not None:
                _clear_web_admin_package()
                sys.modules.update(previous_web_admin)
            raise
        if full_name == 'cogs.interactions' and self.is_ready():
            await self.get_cog('Interactions').sync_main()

    async def record_traceback(self, error, ctx_or_event, sample):
        origin = ctx_or_event if isinstance(ctx_or_event, str) else getattr(
            getattr(ctx_or_event, "command", None), "qualified_name", type(ctx_or_event).__name__
        )
        return await self.traceback_store.record_exception(error, origin, sample)

    async def _reload_helper_functions(self):
        owner = self.get_cog('Owner')
        if owner is None:
            raise RuntimeError('Load the owner cog before reloading helper_functions')
        failures = []
        for cog, error in await owner.reload_helper_functions():
            if error is not None:
                error.add_note(f'Decorator follow-up failed for {cog}')
                failures.append(error)
        if failures:
            raise ExceptionGroup('helper_functions decorator reload failed', failures)

    async def setup_hook(self):
        self.traceback_store = TracebackStore(os.path.join(dir_path, "tracebacks.db"))
        await asyncio.to_thread(self.traceback_store.initialize)
        loaded = [utils.load_db(self, name) for name in JSON_STATE]
        self._json_state_loaded = all(loaded)

        # this is to define here.bot in the hf file
        hf.setup(bot=self, loop=asyncio.get_event_loop())
        utils.setup(bot=self, loop=asyncio.get_event_loop())

        # cogs.background is loaded in main.py
        for name in INITIAL_EXTENSIONS:
            extension = f'cogs.{name}'
            print(f"Loading extension {extension}... ", end="")
            try:
                await self.load_extension(extension)
                print(f"loaded!")
            except Exception:
                print(f'Failed to load {extension}', file=sys.stderr)
                traceback.print_exc()
                raise
        
        await create_database_tables()
        self.database_tables_ready = True

        if socket_path := os.getenv('RAI_CONTROL_SOCKET'):
            control = BotControl(self, socket_path, extensions={
                name: f'cogs.{name}' for name in (*INITIAL_EXTENSIONS, 'background', 'modview')
            }, reload_helpers={'hf': self._reload_helper_functions})
            try:
                await control.start()
            except (OSError, ValueError, NotImplementedError):
                logger.exception('Could not start the local bot control socket')
            else:
                self.control = control

    async def __aexit__(self, exc_type, exc_value, traceback):
        # discord.py can finish closing its connection before Rai's final save.
        await self.close()

    async def close(self):
        if self._shutdown_task is None:
            self._shutdown_task = asyncio.create_task(self._close_and_save())
        await asyncio.shield(self._shutdown_task)

    async def _close_and_save(self):
        try:
            try:
                if self.control is not None:
                    await self.control.close()
            finally:
                await super().close()
        finally:
            if self._json_state_loaded:
                for name in JSON_STATE:
                    try:
                        await utils.dump_json(name, bot=self)
                    except Exception:
                        logger.exception('Could not save %s.json during shutdown', name)


def run_bot():
    bot = Rai()

    key = os.getenv("BOT_TOKEN")

    if len(key) == 58:
        # A little bit of a deterrent from my token instantly being used if the .env file gets leaked somehow
        if "Rai Test" in os.path.basename(dir_path) and os.getenv("OWNER_ID") == "202995638860906496":
            bot.run(key + 'M')  # Rai Test
        elif "Rai" == os.path.basename(dir_path) and os.getenv("OWNER_ID") == "202995638860906496":
            try:
                bot.run(key + 'k')  # Rai
            except discord.LoginFailure:
                bot = Rai()
                bot.run(key + 'M')  # Rai test anyway
        else:
            bot.run(key)

    else:
        # For forked copies of Rai by other people, just run the bot normally:
        bot.run(key)  # For other people forking Rai bot


def main():
    run_bot()


if __name__ == '__main__':
    main()
