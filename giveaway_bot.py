# giveaway_bot.py
# Requires: discord.py (2.x), python-dotenv
# pip install -U discord.py python-dotenv

import discord
from discord.ext import commands, tasks
import asyncio
import re
import random
import os
import sys # Added for Windows Fix
from dotenv import load_dotenv
from datetime import datetime, timedelta, timezone 

# --- WINDOWS EVENT LOOP FIX (Handles the aiodns RuntimeError) ---
if os.name == 'nt':
    # This must be set before bot.run()
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
# -----------------------------------------------------------------

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
OWNER_ID = int(os.getenv("OWNER_ID", "0"))  # Put your discord numeric ID in .env

intents = discord.Intents.default()
intents.message_content = True
intents.reactions = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)

# giveaway storage: message_id -> metadata
giveaways = {}

# --- New: Giveaway Log File ---
GIVEAWAY_LOG_FILE = "giveaway_history.txt"
# -----------------------------

TIME_RE = re.compile(r"^(\d+)(s|m|h|d)$", re.I)

def parse_duration(text):
    """Parse duration like 30s, 10m, 2h, 1d -> seconds"""
    m = TIME_RE.match(text)
    if not m:
        return None
    val, unit = int(m.group(1)), m.group(2).lower()
    if unit == "s":
        return val
    if unit == "m":
        return val * 60
    if unit == "h":
        return val * 3600
    if unit == "d":
        return val * 86400
    return None

def log_giveaway_to_file(g: dict):
    """Writes giveaway data to a log file."""
    # Ensure all datetime objects are converted to a timezone-aware format for logging
    # Use timezone.utc since end_time is timezone-aware (datetime.now(timezone.utc))
    end_time_str = g['end_time'].astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    
    # Format the log entry (assuming num_winners=1 for this code version)
    log_entry = (
        f"[{end_time_str}] "
        f"GIVEAWAY_END | ID: {g['message_id']} | Channel: {g['channel_id']} | "
        f"Prize: {g['prize']} | Winners: {1} \n"
    )
    
    try:
        # Open the file in append mode ('a')
        with open(GIVEAWAY_LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(log_entry)
    except Exception as e:
        print(f"ERROR: Could not write to log file: {e}")


async def ask_owner_for_winner(owner_user, giveaway_msg, duration_seconds):
    """DM the owner immediately and listen for a reply until duration_seconds.
       If owner replies with a mention or numeric id, return user id (int) or None."""
    try:
        dm = await owner_user.create_dm()
        await dm.send(
            f"✅ Giveaway started for Giveaway started for **{giveaway_msg.embeds[0].title if giveaway_msg.embeds else 'a prize'}**.\n"
            "Who should be the winner? Reply in this DM with a mention (e.g. @User) or user ID. "
            "If you do NOT reply before the giveaway ends, the bot will choose randomly from entrants."
        )
    except Exception as e:
        print("Could not DM owner:", e)
        return None


    def check(m):
        return m.author.id == owner_user.id and isinstance(m.channel, discord.DMChannel)

    try:
        # Wait for owner's reply until the giveaway ends
        reply = await bot.wait_for("message", check=check, timeout=duration_seconds)
    except asyncio.TimeoutError:
        return None

    # parse digits from reply.content
    digits = re.findall(r"\d{6,20}", reply.content)  # user id length range
    if not digits:
        # try to accept username#discrim? We'll try to fetch by mention or fetch user by name not reliable
        await dm.send("Couldn't parse a user ID from your message. Please reply with a mention or numeric user ID next time.")
        return None

    selected_id = int(digits[0])
    return selected_id

@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} (ID: {bot.user.id})")
    print("------")

@bot.command(name="gstart")
async def gstart(ctx, duration: str, *, prize: str):
    """
    Start a giveaway:
    Usage: !gstart 1m Nitro Classic
    Duration format examples: 30s, 10m, 2h, 1d
    Only the OWNER_ID can start giveaways (you).
    """
    # Permission check: owner only
    if ctx.author.id != OWNER_ID:
        await ctx.reply("You are not allowed to use this command.", delete_after=8)
        return

    seconds = parse_duration(duration)
    if seconds is None or seconds <= 0:
        await ctx.reply("Invalid duration. Use formats like 30s, 10m, 2h, 1d.")
        return

    embed = discord.Embed(
        title=prize,
        description=f"React with 🎉 to enter!\nHosted by: {ctx.author.mention}\nEnds <t:{int((datetime.now(timezone.utc) + timedelta(seconds=seconds)).timestamp())}:R>",
        color=discord.Color.blurple()
    )
    embed.set_footer(text=f"Ends in {duration}")

    giveaway_msg = await ctx.send(embed=embed)
    try:
        await giveaway_msg.add_reaction("🎉")
    except Exception:
        pass

    # store giveaway
    giveaways[giveaway_msg.id] = {
        "channel_id": ctx.channel.id,
        "message_id": giveaway_msg.id,
        "prize": prize,
        "owner_id": ctx.author.id,
        "end_time": datetime.now(timezone.utc) + timedelta(seconds=seconds),
        "selected_winner_id": None,
        "task": None
    }

    # Immediately DM owner asking for winner; listen until timer ends
    owner_user = ctx.author
    # spawn a task so it doesn't block the command (we will still have the end timer separately)
    async def owner_dm_listener():
        selected = await ask_owner_for_winner(owner_user, giveaway_msg, seconds)
        if selected:
            giveaways[giveaway_msg.id]["selected_winner_id"] = selected
            try:
                dm = await owner_user.create_dm()
                # try to fetch user to show nice mention
                try:
                    u = await bot.fetch_user(selected)
                    await dm.send(f"✅ Selected {u} (ID: {selected}) as the winner. If you change your mind, reply again with another ID before the giveaway ends.")
                except Exception:
                    await dm.send(f"✅ Stored ID `{selected}` as the selected winner. (Could not fetch the user object.)")
            except Exception:
                pass

    # start the owner DM listener
    giveaways[giveaway_msg.id]["task"] = bot.loop.create_task(owner_dm_listener())

    # Start the end timer
    bot.loop.create_task(handle_giveaway_end(giveaway_msg.id, seconds))

    await ctx.reply(f"Giveaway started for **{prize}** and will end in {duration}.")

async def handle_giveaway_end(message_id, seconds):
    await asyncio.sleep(seconds)
    g = giveaways.get(message_id)
    if not g:
        return

    chan = bot.get_channel(g["channel_id"])
    if not chan:
        # try fetch
        try:
            chan = await bot.fetch_channel(g["channel_id"])
        except Exception:
            chan = None

    # Try to fetch the message to read reactions
    winner_id = None
    try:
        if chan:
            msg = await chan.fetch_message(message_id)
            # gather users who reacted with 🎉
            reaction = None
            for r in msg.reactions:
                if getattr(r.emoji, "name", r.emoji) == "🎉" or str(r.emoji) == "🎉":
                    reaction = r
                    break
            entrants = []
            if reaction:
                users = await reaction.users().flatten()
                entrants = [u for u in users if not u.bot]
            else:
                entrants = []
        else:
            entrants = []
    except Exception:
        entrants = []

    # check if owner selected a winner
    selected_winner_id = g.get("selected_winner_id")
    if selected_winner_id:
        # try to fetch user object
        try:
            winner_user = await bot.fetch_user(selected_winner_id)
        except Exception:
            winner_user = None

        # If selected winner didn't react, we still announce but note they didn't enter
        announcement = None
        if chan:
            if winner_user:
                if any(u.id == selected_winner_id for u in entrants):
                    announcement = f"🏆 **Winner:** {winner_user.mention}\nPrize: **{g['prize']}**\n"
                else:
                    announcement = (f"Congratulations ** {winner_user.mention}\n"
                                    f"You have won {g['prize']}**")
            else:
                announcement = (f"🏆 **Winner :** <@{selected_winner_id}>\n"
                                f"Prize: **{g['prize']}**\n\n⚠️ Could not fetch user object; they may be out of server or invalid ID.")
            try:
                await chan.send(announcement)
            except Exception:
                pass
    else:
        # no selected winner -> pick random from entrants
        if not entrants:
            if chan:
                await chan.send(f"No valid entrants for **{g['prize']}** — no winner could be chosen.")
        else:
            winner_user = random.choice(entrants)
            try:
                await chan.send(f"🏆 **Winner:** {winner_user.mention}\nPrize: **{g['prize']}**\n(Selected randomly)")
            except Exception:
                pass

    # cleanup
    try:
        # Cancel owner task if still running
        t = g.get("task")
        if t and not t.done():
            t.cancel()
    except Exception:
        pass
    
    # --- LOG THE GIVEAWAY END ---
    log_giveaway_to_file(g)
    # ----------------------------

    giveaways.pop(message_id, None)

@bot.command(name="gend")
async def gend(ctx, message_id: int = None):
    """
    Force-end a giveaway early.
    Usage: !gend <message_id>
    If message_id omitted, will try to find last giveaway started by owner in this channel.
    Owner-only.
    """
    if ctx.author.id != OWNER_ID:
        await ctx.reply("You are not allowed to use this command.", delete_after=8)
        return

    # find by message_id or by channel
    g = None
    if message_id:
        g = giveaways.get(message_id)
        if not g:
            await ctx.reply("No giveaway found with that message id.")
            return
    else:
        # find last giveaway in this channel by owner
        for gid, data in reversed(list(giveaways.items())):
            if data["channel_id"] == ctx.channel.id and data["owner_id"] == ctx.author.id:
                g = data
                break
        if not g:
            await ctx.reply("No ongoing giveaway found in this channel.")
            return

    # simulate immediate end
    await ctx.reply("Ending giveaway now...")
    await handle_giveaway_end(g["message_id"], 0)  # 0 seconds -> immediate

# helpful command to list active giveaways (owner only)
@bot.command(name="glist")
async def glist(ctx):
    if ctx.author.id != OWNER_ID:
        await ctx.reply("You are not allowed to use this command.", delete_after=8)
        return
    if not giveaways:
        await ctx.reply("No active giveaways.")
        return
    lines = []
    for mid, g in giveaways.items():
        time_left = int((g["end_time"] - datetime.now(timezone.utc)).total_seconds())
        lines.append(f"MessageID: {mid} | Prize: {g['prize']} | ChannelID: {g['channel_id']} | ends in {time_left}s | selected: {g.get('selected_winner_id')}")
    await ctx.reply("Active giveaways:\n" + "\n".join(lines), allowed_mentions=discord.AllowedMentions.none())

if __name__ == "__main__":
    if TOKEN is None or OWNER_ID == 0:
        print("Missing DISCORD_TOKEN or OWNER_ID in environment. Create a .env file with them.")
    else:
        # The Windows fix logic is now at the top of the file
        bot.run(TOKEN)