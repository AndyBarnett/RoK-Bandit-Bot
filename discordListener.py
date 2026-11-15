
import sys
import os
import re
import time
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
        print(f"[CLEANUP] {e}")


# --------------------------------------------------
# Existing output formatting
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

    first_part = first_part[:1900]
    second_part = second_part[:1900]

    return [
        part for part in (first_part, second_part)
        if part
    ]


async def send_output(destination, output):
    for part in split_output(output):
        await destination.send(part)


# --------------------------------------------------
# Shared browser login and polling process
# --------------------------------------------------

async def execute_bandit(region, email, password, progress_callback=None):
    sniffer_proc = None
    browser_proc = None

    try:
        # Remove stale session
        SESSION_FILE.unlink(missing_ok=True)

        # Start traffic interception
        sniffer_proc = start_sniffer()

        # Give mitmproxy time to initialise
        await asyncio.sleep(1)

        # Start browser login
        browser_proc = start_browser(email, password)

        try:
            stdout, stderr = await asyncio.wait_for(
                asyncio.to_thread(browser_proc.communicate),
                timeout=360
            )
        except asyncio.TimeoutError:
            raise RuntimeError("Browser login timed out after 360 seconds")

        print("[BROWSER] STDOUT:")
        print(stdout)

        print("[BROWSER] STDERR:")
        print(stderr)

        # Wait for session file
        for _ in range(30):
            if SESSION_FILE.exists():
                break

            await asyncio.sleep(1)
        else:
            raise RuntimeError("session.json not found")

        session = load_session(str(SESSION_FILE))

        auth_token = session.get("auth_token")
        client_version = session.get("client_version")

        if not auth_token or not client_version:
            raise RuntimeError("Invalid session data")

        print(
            f"[SESSION] "
            f"auth_token_found={bool(auth_token)} "
            f"client_version={client_version}"
        )

        if progress_callback:
            await progress_callback(
                "```Running special exe with the info provided and found...```"
            )

        # Run the existing polling executable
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

        output = (result.stdout or "") + (result.stderr or "")

        output = clean_output(output)
        output = add_relative_times(output)

        return output

    finally:
        stop_process(browser_proc)
        stop_process(sniffer_proc)


# --------------------------------------------------
# Manual command
# --------------------------------------------------

@bot.command()
async def bandit(ctx, region, email, password):

    print(
        f"[COMMAND] "
        f"guild={ctx.guild.name if ctx.guild else 'DM'} "
        f"user={ctx.author} "
        f"region={region} "
        f"email={email}"
    )

    if RUN_LOCK.locked():
        await ctx.send("Another bandit run is in progress. Waiting...")

    async with RUN_LOCK:
        try:
            await ctx.send(
                "```Logging in with browser and getting auth token...```"
            )

            output = await execute_bandit(
                region,
                email,
                password,
                progress_callback=ctx.send
            )

            await send_output(ctx, output)

        except Exception as e:
            print(f"[MANUAL RUN ERROR] {repr(e)}")
            await ctx.send(
                f"```ERROR:\n{str(e)[:1800]}```"
            )


# --------------------------------------------------
# Schedule configuration modal
# --------------------------------------------------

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

        self.add_item(self.region)
        self.add_item(self.email)
        self.add_item(self.password)
        self.add_item(self.interval)

    async def on_submit(self, interaction):

        try:
            region = self.region.value.strip()
            email = self.email.value.strip()
            password = self.password.value

            if not region or not email or not password:
                raise ValueError("All fields are required")

            interval_seconds = store.parse_interval(
                self.interval.value
            )

            store.replace_config(
                region=region,
                email=email,
                password=password,
                channel_id=interaction.channel_id,
                interval_seconds=interval_seconds
            )

            next_run = time.time() + interval_seconds

            next_run_text = discord.utils.format_dt(
                datetime.fromtimestamp(next_run, timezone.utc),
                style="F"
            )

            await interaction.response.send_message(
                f"**Schedule saved successfully.**\n"
                f"Region: `{region}`\n"
                f"Interval: `{store.format_interval(interval_seconds)}`\n"
                f"Destination: <#{interaction.channel_id}>\n"
                f"First run: {next_run_text}\n"
                f"Status: Enabled",
                ephemeral=True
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
        await interaction.response.send_modal(ScheduleModal())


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
        datetime.fromtimestamp(timestamp, timezone.utc),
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
        f"Destination: <#{config['channel_id']}>\n"
        f"Next run: {format_timestamp(config['next_run_at'])}\n"
    )

    if config["last_run_at"]:
        message += (
            f"Last run: {format_timestamp(config['last_run_at'])}\n"
            f"Last result: `{config['last_status'] or 'Unknown'}`\n"
        )

    if config["last_error"]:
        message += f"Last error: `{config['last_error'][:500]}`"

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

    await ctx.send("Schedule disabled. Manual `!bandit` runs remain available.")


# --------------------------------------------------
# Background scheduler
# --------------------------------------------------

async def scheduled_run():

    async with RUN_LOCK:

        # Reload configuration after acquiring the lock.
        # It may have changed while waiting for another run.

        status = store.get_status()

        if not status:
            return

        if not status["enabled"]:
            return

        if not status["next_run_at"]:
            return

        if time.time() < status["next_run_at"]:
            return

        channel = None

        try:
            channel = bot.get_channel(status["channel_id"])

            if channel is None:
                channel = await bot.fetch_channel(status["channel_id"])

            config = store.get_config()

            print(
                f"[SCHEDULE] Starting scheduled run "
                f"region={config['region']} "
                f"interval={config['interval_seconds']}"
            )

            output = await execute_bandit(
                config["region"],
                config["email"],
                config["password"]
            )

            await send_output(channel, output)

            store.record_run("success")

            print("[SCHEDULE] Run completed successfully")

        except Exception as e:

            print(f"[SCHEDULE ERROR] {repr(e)}")

            store.record_run("failed", repr(e))

            if channel:
                try:
                    await channel.send(
                        f"```SCHEDULED RUN FAILED:\n{str(e)[:1800]}```"
                    )
                except Exception as send_error:
                    print(
                        f"[SCHEDULE] Could not send failure message: "
                        f"{repr(send_error)}"
                    )


async def scheduler_loop():

    await bot.wait_until_ready()

    print("[SCHEDULER] Background scheduler started")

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
            print(f"[SCHEDULER ERROR] {repr(e)}")

        await asyncio.sleep(5)


# --------------------------------------------------
# Bot startup
# --------------------------------------------------

@bot.event
async def on_ready():

    global scheduler_task

    print(f"Logged in as {bot.user}")

    if scheduler_task is None or scheduler_task.done():
        scheduler_task = asyncio.create_task(scheduler_loop())


bot.run(TOKEN)
