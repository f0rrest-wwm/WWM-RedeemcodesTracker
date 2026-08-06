import discord
from discord.ext import commands, tasks
from discord import app_commands
from discord.app_commands import checks
import sqlite3
from dotenv import load_dotenv
import os
from datetime import datetime
from playwright.async_api import async_playwright
import asyncio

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
    def __init__(self, code):
        super().__init__(timeout=None)
        self.code = code

    @discord.ui.button(label="Redeem", style=discord.ButtonStyle.green)
    async def redeem(self, i: discord.Interaction, b: discord.ui.Button):
        try:
            cursor.execute(
                "INSERT INTO redeemed VALUES(?,?,?,?)",
                (self.code, str(i.user.id), i.user.name, datetime.now().isoformat())
            )
            conn.commit()
            await i.response.send_message(f"✅ You redeemed `{self.code}`", ephemeral=True)
        except sqlite3.IntegrityError:
            await i.response.send_message("⚠️ You already redeemed this code.", ephemeral=True)

    @discord.ui.button(label="Status", style=discord.ButtonStyle.blurple)
    async def status(self, i: discord.Interaction, b: discord.ui.Button):
        cursor.execute("SELECT username FROM redeemed WHERE code=?", (self.code,))
        users = [r[0] for r in cursor.fetchall()]
        txt = "Nobody redeemed this yet." if not users else "\n".join(users)
        await i.response.send_message(f"**{self.code}**\n```\n{txt}\n```", ephemeral=True)


class SetupView(discord.ui.View):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text], placeholder="Select code channel")
    async def pick(self, i: discord.Interaction, s: discord.ui.Select):
        ch = s.values[0]
        cursor.execute("INSERT OR REPLACE INTO guild_settings VALUES(?,?)", (str(i.guild.id), str(ch.id)))
        conn.commit()
        await i.response.edit_message(
            content=(
                f"✅ **Setup Complete!**\n\n"
                f"Redeem codes will now be posted in {ch.mention}.\n\n"
                f"You can now use **/addcode**."
            ),
            view=None
        )


def get_channel(guild):
    cursor.execute("SELECT channel_id FROM guild_settings WHERE guild_id=?", (str(guild.id),))
    r = cursor.fetchone()
    return guild.get_channel(int(r[0])) if r else None


# ====================== SCRAPER ======================

async def scrape_codes():
    """Scrape active codes from codes.yar.gg"""
    codes = set()
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.goto("https://codes.yar.gg/", wait_until="networkidle", timeout=60000)

            # Wait a bit for dynamic content
            await asyncio.sleep(3)

            # Try multiple possible selectors (the site is dynamic)
            elements = await page.query_selector_all("code, .code, [data-code], button, .copy-btn, pre, span")
            for el in elements:
                text = (await el.inner_text()).strip().upper()
                # Basic filter for code-looking strings
                if 6 <= len(text) <= 20 and text.replace("-", "").isalnum():
                    codes.add(text)

            # Also try to get text content more aggressively
            content = await page.content()
            import re
            found = re.findall(r'\b[A-Z0-9]{6,20}\b', content.upper())
            for c in found:
                if c not in ["WHERE", "WINDS", "MEET", "CODES", "ACTIVE", "UNUSED"]:
                    codes.add(c)

            await browser.close()
    except Exception as e:
        print(f"[Scraper Error] {e}")
    
    return list(codes)


async def post_new_codes(new_codes: list[str]):
    """Post new codes to all configured guilds"""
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
                await asyncio.sleep(1.2)  # avoid rate limits
            except Exception as e:
                print(f"Failed to post in {guild.name}: {e}")


@tasks.loop(minutes=45)  # check every 45 minutes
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
        print(f"[Auto Scraper] Found {len(new_codes)} new codes: {new_codes}")
        await post_new_codes(new_codes)
    else:
        print("[Auto Scraper] No new codes found.")


@auto_scrape_task.before_loop
async def before_scrape():
    await bot.wait_until_ready()


# ====================== COMMANDS ======================

@bot.event
async def on_ready():
    bot.add_view(CodeView("persistent"))  # for persistence (optional improvement possible)
    await bot.tree.sync()
    if not auto_scrape_task.is_running():
        auto_scrape_task.start()
    print(f"Logged in as {bot.user}")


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


@bot.tree.command()
async def allcodes(interaction: discord.Interaction):
    cursor.execute("SELECT code FROM codes ORDER BY added_at DESC")
    rows = cursor.fetchall()
    if not rows:
        return await interaction.response.send_message("No codes found.", ephemeral=True)
    await interaction.response.send_message("```\n" + "\n".join(r[0] for r in rows) + "\n```", ephemeral=True)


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
    u = [x[0] for x in cursor.fetchall()]
    await interaction.response.send_message(
        f"{code} has no redeemers yet." if not u else f"**{code} redeemed by:**\n```\n" + "\n".join(u) + "\n```",
        ephemeral=True
    )


@bot.tree.command()
async def mymissing(interaction: discord.Interaction):
    cursor.execute("SELECT code FROM codes")
    allc = {r[0] for r in cursor.fetchall()}
    cursor.execute("SELECT code FROM redeemed WHERE user_id=?", (str(interaction.user.id),))
    red = {r[0] for r in cursor.fetchall()}
    miss = sorted(allc - red)
    await interaction.response.send_message(
        "🎉 You redeemed everything!" if not miss else "Missing codes:\n```\n" + "\n".join(miss) + "\n```",
        ephemeral=True
    )


# Optional: force scrape command
@bot.tree.command(description="Force scrape for new codes (Admin only)")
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


bot.run(TOKEN)
