import sys
import re
import time
import socket
import asyncio
import subprocess

from pathlib import Path
from datetime import datetime, timezone

import discord
from discord.ext import commands

import schedule_store as store
from session_utils import load_session


# --------------------------------------------------
# Configuration
# --------------------------------------------------

if len(sys.argv) < 2:
    print("Usage: python discordListener.py <DISCORD_BOT_TOKEN>")
    sys.exit(1)

TOKEN = sys.argv[1]

BASE_DIR = Path(__file__).resolve().parent

SNIFFER_FILE = BASE_DIR / "sniffer.py"
BROWSER_FILE = BASE_DIR / "browserRun.py"
POLL_EXE = BASE_DIR / "poll_bandits.exe"
SESSION_FILE = BASE_DIR / "session.json"

RUN_LOCK = asyncio.Lock()
scheduler_task = None

intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)

store.init_db()


# --------------------------------------------------
# Logging
# --------------------------------------------------

async def log(message):
    await asyncio.to_thread(print, message, flush=True)


# --------------------------------------------------
# Subprocess management
# --------------------------------------------------

def start_sniffer():
    return subprocess.Popen(
        [
            "mitmdump",
            "-p", "8080",
            "-s", str(SNIFFER_FILE)
        ],
        cwd=str(BASE_DIR)
    )


def start_browser(email, password):
    return subprocess.Popen(
        [
            sys.executable,
            str(BROWSER_FILE),
            email,
            password
        ],
        cwd=str(BASE_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True
    )


def stop_process(process):
    if process is None or process.poll() is not None:
        return

    try:
        process.terminate()
        process.wait(timeout=5)

    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)

    except Exception as e:
        print(f"[CLEANUP ERROR] {e}", flush=True)


async def wait_for_proxy(process, timeout=300):

    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:

        if process.poll() is not None:
            raise RuntimeError(
                f"mitmproxy exited unexpectedly "
                f"with code {process.returncode}"
            )

        try:
            with socket.create_connection(
                ("127.0.0.1", 8080),
                timeout=1
            ):
                return

        except OSError:
            await asyncio.sleep(0.5)

    raise RuntimeError(
        f"mitmproxy did not become ready within {timeout} seconds"
    )


# --------------------------------------------------
# Output formatting
# --------------------------------------------------

def clean_output(text):
    lines = []
    in_upcoming = False

    for line in text.splitlines():
        stripped = line.strip()

        if stripped.startswith("Process with ID") and "not found" in stripped:
            continue

        if stripped.startswith("### Upcoming"):
            in_upcoming = True

        if stripped.startswith("### Previous"):
            in_upcoming = False

        if in_upcoming:
            line = line.replace("Not Spawned", "")
            line = re.sub(r"\s{2,}", " ", line).rstrip()

        lines.append(line)

    cleaned = "\n".join(lines)

    cleaned = re.sub(
        r"(### Upcoming)\s*",
        r"\1\n",
        cleaned
    )

    return cleaned


def add_relative_times(text):
    updated_lines = []
    in_upcoming = False

    for line in text.splitlines():
        stripped = line.strip()

        if stripped.startswith("### Upcoming"):
            in_upcoming = True
            updated_lines.append(line)
            continue

        if stripped.startswith("### Previous"):
            in_upcoming = False
            updated_lines.append(line)
            continue

        if in_upcoming:
            match = re.search(r"<t:(\d+):F>", line)

            if match:
                ts = match.group(1)

                line = line.replace(
                    f"<t:{ts}:F>",
                    f"<t:{ts}:F> <t:{ts}:R>",
                    1
                )

        updated_lines.append(line)

    return "\n".join(updated_lines)


def split_output(output):
    if not output.strip():
        output = "(no output)"

    parts = output.rsplit("### Upcoming", 1)

    if len(parts) == 2:
        first_part = parts[0].strip()
        second_part = "### Upcoming\n" + parts[1].strip()
    else:
        first_part = output
        second_part = ""

    return first_part[:1900], second_part[:1900]


async def send_scheduled_output(notification_channel, output_channel, output):
    previous_output, upcoming_output = split_output(output)

    if previous_output:
        await notification_channel.send(previous_output)

    if upcoming_output:
        await output_channel.send(upcoming_output)


async def resolve_notification_channel(config, fallback):
    channel_id = (
        config.get("configured_channel_id")
        if config
        else None
    )

    if channel_id is None:
        return fallback

    channel = bot.get_channel(channel_id)

    if channel is None:
        channel = await bot.fetch_channel(channel_id)

    return channel


# --------------------------------------------------
# Shared browser login and polling process
# --------------------------------------------------

async def execute_bandit(
    region,
    email,
    password,
    destination
):

    sniffer_proc = None
    browser_proc = None

    try:
        # Send initial progress message directly to destination.
        await log("[DISCORD] Sending initial login message")

        await destination.send(
            "```Logging in with browser and getting auth token...```"
        )

        await log("[DISCORD] Initial login message sent")

        # Remove stale session
        SESSION_FILE.unlink(missing_ok=True)

        # Start mitmproxy
        await log("[SNIFFER] Starting mitmproxy")

        sniffer_proc = start_sniffer()

        # Wait for actual proxy readiness
        await wait_for_proxy(sniffer_proc)

        # Start browser login
        await log("[BROWSER] Starting browser login")

        browser_proc = start_browser(email, password)

        try:
            stdout, stderr = await asyncio.wait_for(
                asyncio.to_thread(browser_proc.communicate),
                timeout=360
            )

        except asyncio.TimeoutError:
            raise RuntimeError(
                "Browser login timed out after 360 seconds"
            )

        if browser_proc.returncode != 0:
            raise RuntimeError(
                f"Browser process exited with code "
                f"{browser_proc.returncode}"
            )

        # Wait for session file
        for _ in range(30):
            if SESSION_FILE.exists():
                break

            await asyncio.sleep(1)

        else:
            raise RuntimeError("session.json not found")

        # Load session
        session = load_session(str(SESSION_FILE))

        auth_token = session.get("auth_token")
        client_version = session.get("client_version")

        if not auth_token or not client_version:
            raise RuntimeError("Invalid session data")

        # Send second progress message directly to destination.
        await destination.send(
            "```Running special exe with the info provided and found...```"
        )

        # Run polling executable
        await log("[POLL] Starting poll_bandits.exe")

        result = await asyncio.to_thread(
            subprocess.run,
            [
                str(POLL_EXE),
                region,
                auth_token,
                client_version
            ],
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            timeout=120
        )

        await log(
            f"[POLL] Finished with exit code {result.returncode}"
        )

        output = (
            (result.stdout or "")
            + (result.stderr or "")
        )

        output = clean_output(output)
        output = add_relative_times(output)

        if not output.strip():
            output = "(no output)"

        return output

    finally:
        await asyncio.to_thread(stop_process, browser_proc)
        await asyncio.to_thread(stop_process, sniffer_proc)


# --------------------------------------------------
# Manual command
# --------------------------------------------------

@bot.command()
async def bandit(ctx, region, email, password, *, channel_name=None):

    try:
        config = store.get_status()
        notification_channel = await resolve_notification_channel(
            config,
            ctx
        )
        output_channel = (
            resolve_output_channel(ctx.guild, channel_name)
            if channel_name
            else ctx
        )

    except Exception as e:
        await ctx.send(
            f"```ERROR:\n{str(e)[:1800]}```"
        )
        return

    if RUN_LOCK.locked():
        await notification_channel.send(
            "Another bandit run is in progress. Waiting..."
        )

    async with RUN_LOCK:

        try:
            output = await execute_bandit(
                region,
                email,
                password,
                destination=notification_channel
            )

            await send_scheduled_output(
                notification_channel,
                output_channel,
                output
            )

        except Exception as e:
            await notification_channel.send(
                f"```ERROR:\n{str(e)[:1800]}```"
            )


# --------------------------------------------------
# Schedule configuration modal
# --------------------------------------------------

def resolve_output_channel(guild, value):
    if guild is None:
        raise ValueError("Output channels require a server")

    text = value.strip()

    mention_match = re.fullmatch(r"<#(\d+)>", text)
    if mention_match:
        channel_id = int(mention_match.group(1))
        channel = guild.get_channel(channel_id)
        if isinstance(channel, discord.TextChannel):
            return channel
        raise ValueError("That channel mention is not a text channel")

    if text.isdigit():
        channel = guild.get_channel(int(text))
        if isinstance(channel, discord.TextChannel):
            return channel
        raise ValueError("That channel ID is not a text channel")

    name = text[1:].strip() if text.startswith("#") else text
    name = name.casefold()

    if not name:
        raise ValueError("Channel name cannot be empty")

    matches = [
        channel for channel in guild.text_channels
        if channel.name.casefold() == name
    ]

    if not matches:
        raise ValueError(f"Channel '{text}' was not found in this server")

    if len(matches) > 1:
        raise ValueError(f"Channel name '{text}' is ambiguous")

    return matches[0]


class ScheduleModal(discord.ui.Modal):

    def __init__(self):
        super().__init__(
            title="Configure Bandit Schedule",
            timeout=300
        )

        self.region = discord.ui.TextInput(
            label="Region",
            placeholder="e.g. am2",
            max_length=30,
            required=True
        )

        self.email = discord.ui.TextInput(
            label="Email",
            placeholder="Game account email",
            max_length=254,
            required=True
        )

        self.password = discord.ui.TextInput(
            label="Password",
            placeholder="Game account password",
            max_length=200,
            required=True
        )

        self.interval = discord.ui.TextInput(
            label="Interval",
            placeholder="e.g. 30m, 6h or 1d",
            max_length=10,
            required=True
        )

        self.channel = discord.ui.TextInput(
            label="Output Channel",
            placeholder="Channel name, ID, or mention",
            max_length=100,
            required=True
        )

        self.add_item(self.region)
        self.add_item(self.email)
        self.add_item(self.password)
        self.add_item(self.interval)
        self.add_item(self.channel)

    async def on_submit(self, interaction):

        try:
            region = self.region.value.strip()
            email = self.email.value.strip()
            password = self.password.value
            channel_value = self.channel.value.strip()

            if not region or not email or not password:
                raise ValueError("All fields are required")

            # Resolve output channel
            guild = interaction.guild

            channel = resolve_output_channel(guild, channel_value)

            interval_seconds = store.parse_interval(
                self.interval.value
            )

            store.replace_config(
                region=region,
                email=email,
                password=password,
                channel_id=channel.id,
                configured_channel_id=interaction.channel_id,
                interval_seconds=interval_seconds
            )

            next_run = time.time() + interval_seconds

            next_run_text = discord.utils.format_dt(
                datetime.fromtimestamp(
                    next_run,
                    timezone.utc
                ),
                style="F"
            )

            await interaction.response.send_message(
                f"**Schedule saved successfully.**\n"
                f"Region: `{region}`\n"
                f"Interval: `{store.format_interval(interval_seconds)}`\n"
                f"Destination: <#{channel.id}>\n"
                f"First run: {next_run_text}\n"
                f"Status: Enabled",
                ephemeral=True
            )

            await log(
                f"[SCHEDULE] Configuration replaced "
                f"created_in_channel={interaction.channel_id} "
                f"output_channel={channel.id} "
                f"region={region} interval={interval_seconds}"
            )

        except Exception as e:
            await interaction.response.send_message(
                f"Could not save schedule:\n`{str(e)[:1000]}`",
                ephemeral=True
            )


class ScheduleSetupView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=300)

    @discord.ui.button(
        label="Configure schedule",
        style=discord.ButtonStyle.primary
    )
    async def configure(self, interaction, button):
        await interaction.response.send_modal(
            ScheduleModal()
        )


# --------------------------------------------------
# Schedule commands
# --------------------------------------------------

@bot.group(name="schedule", invoke_without_command=True)
async def schedule(ctx):

    await ctx.send(
        "**Bandit schedule configuration**\n"
        "Press the button below to configure or replace "
        "the global schedule.",
        view=ScheduleSetupView()
    )


def format_timestamp(timestamp):

    if not timestamp:
        return "Not scheduled"

    return discord.utils.format_dt(
        datetime.fromtimestamp(
            timestamp,
            timezone.utc
        ),
        style="F"
    )


@schedule.command(name="status")
async def schedule_status(ctx):

    config = store.get_status()

    if config is None:
        await ctx.send("No schedule has been configured.")
        return

    enabled = bool(config["enabled"])

    status_text = "Enabled" if enabled else "Disabled"

    message = (
        f"**Bandit Schedule Status**\n"
        f"Status: **{status_text}**\n"
        f"Region: `{config['region']}`\n"
        f"Email: `{config['email']}`\n"
        f"Interval: `{store.format_interval(config['interval_seconds'])}`\n"
        f"Configured in: <#{config.get('configured_channel_id') or config['channel_id']}>\n"
        f"Destination: <#{config['channel_id']}>\n"
        f"Next run: {format_timestamp(config['next_run_at'])}\n"
    )

    if config["last_run_at"]:
        message += (
            f"Last run: {format_timestamp(config['last_run_at'])}\n"
            f"Last result: `{config['last_status'] or 'Unknown'}`\n"
        )

    if config["last_error"]:
        message += (
            f"Last error: `{config['last_error'][:500]}`"
        )

    await ctx.send(message)


@schedule.command(name="enable")
async def schedule_enable(ctx):

    if not store.enable_schedule():
        await ctx.send("No schedule has been configured.")
        return

    config = store.get_status()

    await ctx.send(
        f"Schedule enabled.\n"
        f"Next run: {format_timestamp(config['next_run_at'])}"
    )


@schedule.command(name="disable")
async def schedule_disable(ctx):

    if not store.disable_schedule():
        await ctx.send("No schedule has been configured.")
        return

    await ctx.send(
        "Schedule disabled. Manual `!bandit` runs remain available."
    )


# --------------------------------------------------
# Background scheduler
# --------------------------------------------------

async def scheduled_run():

    async with RUN_LOCK:

        status = store.get_status()

        if not status:
            return

        if not status["enabled"]:
            return

        if not status["next_run_at"]:
            return

        if time.time() < status["next_run_at"]:
            return

        output_channel = None
        notification_channel = None
        config = None

        try:
            config = store.get_config()

            if not config:
                raise RuntimeError(
                    "Schedule configuration disappeared"
                )

            notification_channel_id = (
                config.get("configured_channel_id")
                or status.get("configured_channel_id")
                or status["channel_id"]
            )
            notification_channel = bot.get_channel(
                notification_channel_id
            )

            if notification_channel is None:
                notification_channel = await bot.fetch_channel(
                    notification_channel_id
                )

            output_channel = bot.get_channel(
                status["channel_id"]
            )

            if output_channel is None:
                output_channel = await bot.fetch_channel(
                    status["channel_id"]
                )

            await log(
                f"[SCHEDULE] Starting scheduled run "
                f"output_channel={status['channel_id']} "
                f"configured_channel={notification_channel_id} "
                f"region={config['region']} "
                f"interval={config['interval_seconds']}"
            )

            output = await execute_bandit(
                config["region"],
                config["email"],
                config["password"],
                destination=notification_channel
            )

            await send_scheduled_output(
                notification_channel,
                output_channel,
                output
            )

            store.record_run("success")

            await log(
                f"[SCHEDULE] Run completed successfully "
                f"output_channel={status['channel_id']}"
            )

        except Exception as e:
            store.record_run("failed", repr(e))

            await log(
                f"[SCHEDULE ERROR] output_channel="
                f"{status.get('channel_id') if status else 'unknown'} "
                f"error={repr(e)}"
            )

            try:
                if notification_channel is None:
                    notification_channel_id = (
                        (config or {}).get("configured_channel_id")
                        or status.get("configured_channel_id")
                        or status["channel_id"]
                    )
                    notification_channel = bot.get_channel(
                        notification_channel_id
                    )

                    if notification_channel is None:
                        notification_channel = await bot.fetch_channel(
                            notification_channel_id
                        )

                await notification_channel.send(
                    f"Scheduled bandit run failed:\n"
                    f"```\n{repr(e)}\n```"
                )

            except Exception as send_error:
                await log(
                    f"[SCHEDULE] Could not send error message to "
                    f"configured_channel={notification_channel_id} "
                    f"error={repr(send_error)}"
                )


async def scheduler_loop():

    await bot.wait_until_ready()

    await log("[SCHEDULER] Background scheduler started")

    while not bot.is_closed():

        try:
            status = store.get_status()

            if (
                status
                and status["enabled"]
                and status["next_run_at"]
                and time.time() >= status["next_run_at"]
            ):
                await scheduled_run()

        except Exception as e:
            await log(f"[SCHEDULER ERROR] {repr(e)}")

        await asyncio.sleep(5)


# --------------------------------------------------
# Bot startup
# --------------------------------------------------

@bot.event
async def on_ready():

    global scheduler_task

    if scheduler_task is None or scheduler_task.done():
        scheduler_task = asyncio.create_task(
            scheduler_loop()
        )

    await log(f"Logged in as {bot.user}")


# --------------------------------------------------
# Run bot
# --------------------------------------------------

bot.run(TOKEN)
