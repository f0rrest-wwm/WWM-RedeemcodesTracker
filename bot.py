import discord
from discord.ext import commands, tasks
from discord import app_commands
from discord.app_commands import checks
import sqlite3
from dotenv import load_dotenv
import os
from datetime import datetime
import asyncio
import re
import httpx

load_dotenv()
TOKEN = os.getenv("TOKEN")

conn = sqlite3.connect("tracker.db")
cursor = conn.cursor()
cursor.execute("CREATE TABLE IF NOT EXISTS codes(code TEXT PRIMARY KEY, added_by TEXT, added_at TEXT)")
cursor.execute("CREATE TABLE IF NOT EXISTS redeemed(code TEXT, user_id TEXT, username TEXT, redeemed_at TEXT, UNIQUE(code, user_id))")
cursor.execute("CREATE TABLE IF NOT EXISTS guild_settings(guild_id TEXT PRIMARY KEY, channel_id TEXT)")
conn.commit()

intents = discord.Intents.default()
bot = commands.Bot(command_prefix="!", intents=intents)


class CodeView(discord.ui.View):
    def __init__(self, code: str):
        super().__init__(timeout=None)
        self.code = code

        redeem_btn = discord.ui.Button(
            label="Redeem",
            style=discord.ButtonStyle.green,
            custom_id=f"redeem:{code}"
        )
        status_btn = discord.ui.Button(
            label="Status",
            style=discord.ButtonStyle.blurple,
            custom_id=f"status:{code}"
        )

        redeem_btn.callback = self.redeem_callback
        status_btn.callback = self.status_callback

        self.add_item(redeem_btn)
        self.add_item(status_btn)

    async def redeem_callback(self, interaction: discord.Interaction):
        try:
            cursor.execute(
                "INSERT INTO redeemed VALUES(?,?,?,?)",
                (self.code, str(interaction.user.id), interaction.user.name, datetime.now().isoformat())
            )
            conn.commit()
            await interaction.response.send_message(f"✅ You redeemed `{self.code}`", ephemeral=True)
        except sqlite3.IntegrityError:
            await interaction.response.send_message("⚠️ You already redeemed this code.", ephemeral=True)

    async def status_callback(self, interaction: discord.Interaction):
        cursor.execute("SELECT username FROM redeemed WHERE code=?", (self.code,))
        users = [r[0] for r in cursor.fetchall()]
        txt = "Nobody redeemed this yet." if not users else "\n".join(users)
        await interaction.response.send_message(f"**{self.code}**\n```\n{txt}\n```", ephemeral=True)


class SetupView(discord.ui.View):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text], placeholder="Select code channel")
    async def pick(self, interaction: discord.Interaction, select: discord.ui.Select):
        ch = select.values[0]
        cursor.execute("INSERT OR REPLACE INTO guild_settings VALUES(?,?)", (str(interaction.guild.id), str(ch.id)))
        conn.commit()
        await interaction.response.edit_message(
            content=f"✅ **Setup Complete!**\n\nRedeem codes will now be posted in {ch.mention}.\n\nYou can now use **/addcode**.",
            view=None
        )


def get_channel(guild):
    cursor.execute("SELECT channel_id FROM guild_settings WHERE guild_id=?", (str(guild.id),))
    r = cursor.fetchone()
    return guild.get_channel(int(r[0])) if r else None


# ====================== SCRAPER ======================

async def scrape_codes():
    """Scrape only Active codes from codes.yar.gg"""
    codes = set()
    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            }
            response = await client.get("https://codes.yar.gg/", headers=headers)
            text = response.text.upper()

            # Try to catch codes near dates (Active section)
            matches = re.findall(r'([A-Z0-9]{8,12}).{0,50}?(?:8/\d{2}|7/\d{2}|6/\d{2})', text)

            for code in matches:
                if any(c.isdigit() for c in code) and any(c.isalpha() for c in code):
                    codes.add(code)

            # Fallback cleaner filter
            found = re.findall(r'\b[A-Z0-9]{9,12}\b', text)
            for code in found:
                if any(c.isdigit() for c in code) and any(c.isalpha() for c in code):
                    if not any(bad in code for bad in ["CODE", "ACTIVE", "UNUSED", "EXPIRED", "STATUS"]):
                        codes.add(code)

            print(f"[Scraper] Found {len(codes)} active codes")

    except Exception as e:
        print(f"[Scraper Error] {e}")

    return list(codes)


async def post_new_codes(new_codes: list[str]):
    if not new_codes:
        return

    for guild in bot.guilds:
        channel = get_channel(guild)
        if not channel:
            continue

        for code in new_codes:
            try:
                await channel.send(
                    f"## ✅ New Redeem Code\n`{code}`",
                    view=CodeView(code)
                )
                await asyncio.sleep(1.3)
            except Exception as e:
                print(f"Failed to post in {guild.name}: {e}")


@tasks.loop(minutes=45)
async def auto_scrape_task():
    print("[Auto Scraper] Checking for new codes...")
    scraped = await scrape_codes()
    
    new_codes = []
    for code in scraped:
        cursor.execute("SELECT code FROM codes WHERE code=?", (code,))
        if cursor.fetchone() is None:
            cursor.execute(
                "INSERT INTO codes VALUES (?, ?, ?)",
                (code, "AutoScraper", datetime.now().isoformat())
            )
            new_codes.append(code)
    
    conn.commit()

    if new_codes:
        print(f"[Auto Scraper] Found {len(new_codes)} new codes → {new_codes}")
        await post_new_codes(new_codes)
    else:
        print("[Auto Scraper] No new codes found.")


@auto_scrape_task.before_loop
async def before_scrape():
    await bot.wait_until_ready()


# ====================== EVENTS & COMMANDS ======================

@bot.event
async def on_ready():
    print(f"Logged in as {bot.user}")

    try:
        synced = await bot.tree.sync()
        print(f"Synced {len(synced)} command(s)")
    except Exception as e:
        print(f"Failed to sync commands: {e}")

    if not auto_scrape_task.is_running():
        auto_scrape_task.start()
        print("Auto scraper started")


@bot.tree.command(description="Add one or more codes manually")
@checks.has_permissions(manage_guild=True)
async def addcode(interaction: discord.Interaction, codes: str):
    channel = get_channel(interaction.guild)

    if channel is None:
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("⚠️ An administrator must configure the bot first.", ephemeral=True)
            return

        await interaction.response.send_message(
            "🎯 **First-time setup!**\n\nPlease choose the channel where redeem codes should be posted.",
            view=SetupView(),
            ephemeral=True
        )
        return

    added = []
    for code in [c.strip().upper() for c in codes.replace(",", "\n").split("\n") if c.strip()]:
        cursor.execute("SELECT code FROM codes WHERE code=?", (code,))
        if cursor.fetchone():
            continue

        cursor.execute(
            "INSERT INTO codes VALUES (?, ?, ?)",
            (code, interaction.user.name, datetime.now().isoformat())
        )
        conn.commit()

        await channel.send(f"## ✅ New Redeem Code\n`{code}`", view=CodeView(code))
        added.append(code)

    await interaction.response.send_message(f"✅ Added {len(added)} code(s).", ephemeral=True)


@bot.tree.command(description="Force scrape for new codes")
@checks.has_permissions(administrator=True)
async def scrapenow(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    
    scraped = await scrape_codes()
    new_codes = []

    for code in scraped:
        cursor.execute("SELECT code FROM codes WHERE code=?", (code,))
        if cursor.fetchone() is None:
            cursor.execute(
                "INSERT INTO codes VALUES (?, ?, ?)",
                (code, "ManualScrape", datetime.now().isoformat())
            )
            new_codes.append(code)

    conn.commit()

    if new_codes:
        await post_new_codes(new_codes)
        await interaction.followup.send(f"✅ Found and posted **{len(new_codes)}** new codes.", ephemeral=True)
    else:
        await interaction.followup.send("No new codes found.", ephemeral=True)


@bot.tree.command()
async def allcodes(interaction: discord.Interaction):
    cursor.execute("SELECT code FROM codes ORDER BY added_at DESC LIMIT 40")
    rows = cursor.fetchall()
    
    if not rows:
        return await interaction.response.send_message("No codes found.", ephemeral=True)

    codes_text = "\n".join(r[0] for r in rows)
    await interaction.response.send_message(
        f"**Latest codes (showing up to 40):**\n```\n{codes_text}\n```",
        ephemeral=True
    )


@bot.tree.command()
@checks.has_permissions(administrator=True)
async def deletecode(interaction: discord.Interaction, code: str):
    code = code.upper()
    cursor.execute("DELETE FROM codes WHERE code=?", (code,))
    cursor.execute("DELETE FROM redeemed WHERE code=?", (code,))
    conn.commit()
    await interaction.response.send_message(f"Deleted `{code}`", ephemeral=True)


@bot.tree.command()
@checks.has_permissions(administrator=True)
async def deleteallcodes(interaction: discord.Interaction):
    cursor.execute("DELETE FROM codes")
    cursor.execute("DELETE FROM redeemed")
    conn.commit()
    await interaction.response.send_message("All codes deleted.", ephemeral=True)


@bot.tree.command()
async def redeemstatus(interaction: discord.Interaction, code: str):
    code = code.upper()
    cursor.execute("SELECT code FROM codes WHERE code=?", (code,))
    if not cursor.fetchone():
        return await interaction.response.send_message("Code not found.", ephemeral=True)
    
    cursor.execute("SELECT username FROM redeemed WHERE code=?", (code,))
    users = [x[0] for x in cursor.fetchall()]
    await interaction.response.send_message(
        f"`{code}` has no redeemers yet." if not users else f"**{code} redeemed by:**\n```\n" + "\n".join(users) + "\n```",
        ephemeral=True
    )


@bot.tree.command()
async def mymissing(interaction: discord.Interaction):
    cursor.execute("SELECT code FROM codes")
    all_codes = {r[0] for r in cursor.fetchall()}
    cursor.execute("SELECT code FROM redeemed WHERE user_id=?", (str(interaction.user.id),))
    redeemed = {r[0] for r in cursor.fetchall()}
    missing = sorted(all_codes - redeemed)
    
    if not missing:
        await interaction.response.send_message("🎉 You redeemed everything!", ephemeral=True)
    else:
        # Limit output to avoid 2000 character limit
        display = missing[:40]
        text = "\n".join(display)
        extra = f"\n...and {len(missing) - 40} more" if len(missing) > 40 else ""
        await interaction.response.send_message(
            f"**Missing codes:**\n```\n{text}{extra}\n```",
            ephemeral=True
        )


bot.run(TOKEN)
