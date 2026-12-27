import discord
from discord.ext import commands, tasks
from discord import app_commands
from discord.app_commands import checks
import sqlite3
from dotenv import load_dotenv
import os
from datetime import datetime
import asyncio
import httpx

load_dotenv()
TOKEN = os.getenv("TOKEN")

conn = sqlite3.connect("tracker.db")
cursor = conn.cursor()

cursor.execute("""
CREATE TABLE IF NOT EXISTS codes (
    code TEXT PRIMARY KEY,
    added_by TEXT,
    added_at TEXT,
    code_date TEXT,
    expires_at TEXT
)
""")

# Add expires_at column if it doesn't exist (for existing databases)
try:
    cursor.execute("ALTER TABLE codes ADD COLUMN expires_at TEXT")
except sqlite3.OperationalError:
    pass  # column already exists

cursor.execute("CREATE TABLE IF NOT EXISTS guild_settings(guild_id TEXT PRIMARY KEY, channel_id TEXT)")
conn.commit()

intents = discord.Intents.default()
bot = commands.Bot(command_prefix="!", intents=intents)


class SetupView(discord.ui.View):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text], placeholder="Select codes channel...")
    async def pick(self, interaction: discord.Interaction, select: discord.ui.Select):
        ch = select.values[0]
        cursor.execute("INSERT OR REPLACE INTO guild_settings VALUES(?,?)", (str(interaction.guild.id), str(ch.id)))
        conn.commit()
        await interaction.response.edit_message(
            content=f"✅ Setup complete. Codes will be posted in {ch.mention}.",
            view=None
        )


class AllCodesView(discord.ui.View):
    def __init__(self, codes: list, per_page: int = 15):
        super().__init__(timeout=120)
        self.codes = codes
        self.per_page = per_page
        self.current_page = 0
        self.total_pages = max(1, (len(codes) + per_page - 1) // per_page)
        self.update_buttons()

    def update_buttons(self):
        self.previous_button.disabled = self.current_page == 0
        self.next_button.disabled = self.current_page >= self.total_pages - 1

    def get_embed(self):
        start = self.current_page * self.per_page
        end = start + self.per_page
        page_codes = self.codes[start:end]

        lines = []
        for row in page_codes:
            code = row[0]
            date = row[1] if len(row) > 1 else None
            expires = row[2] if len(row) > 2 else None
            line = f"`{code}`"
            if date:
                line += f"  ·  {date}"
            if expires:
                line += f"  ·  Exp: {expires}"
            lines.append(line)

        embed = discord.Embed(
            title="Recent Codes",
            description="\n".join(lines) if lines else "No codes on this page.",
            color=0x27AE60
        )
        embed.set_footer(text=f"Page {self.current_page + 1}/{self.total_pages}  •  {len(self.codes)} total codes")
        return embed

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.grey, emoji="⬅️")
    async def previous_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.current_page -= 1
        self.update_buttons()
        await interaction.response.edit_message(embed=self.get_embed(), view=self)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.grey, emoji="➡️")
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.current_page += 1
        self.update_buttons()
        await interaction.response.edit_message(embed=self.get_embed(), view=self)


def get_channel(guild):
    cursor.execute("SELECT channel_id FROM guild_settings WHERE guild_id=?", (str(guild.id),))
    r = cursor.fetchone()
    return guild.get_channel(int(r[0])) if r else None


def create_code_embed(code: str, code_date: str = None, expires_at: str = None, added_by: str = "Auto"):
    description = (
        "**New Redeem Code:**\n"
        f"```\n{code}\n```"
    )

    embed = discord.Embed(
        title="Where Codes Meet",
        description=description,
        color=0x27AE60
    )

    if code_date:
        embed.add_field(
            name="📅 Date",
            value=f"`{code_date}`",
            inline=True
        )

    if expires_at:
        embed.add_field(
            name="⏳ Expires",
            value=f"`{expires_at}`",
            inline=True
        )

    embed.set_footer(text="How to redeem: Go to Game Settings → Other → Exchange Code → Paste the code")
    
    return embed


def format_date(iso_date: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_date.replace("Z", "+00:00"))
        return f"{dt.month}/{dt.day:02d}"
    except:
        return None


# ====================== SCRAPER ======================

async def scrape_codes():
    results = []
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; WWM-CodesBot/1.0; +https://github.com/f0rrest-wwm/WWM-RedeemcodesTracker)",
        "Accept": "application/json",
    }

    for attempt in range(3):
        try:
            async with httpx.AsyncClient(timeout=30.0, headers=headers, follow_redirects=True) as client:
                response = await client.get("https://codes.yar.gg/api/codes")

                if response.status_code != 200:
                    print(f"[Scraper Error] HTTP {response.status_code} (attempt {attempt + 1}/3) — body: {response.text[:300]!r}")
                    if attempt < 2:
                        await asyncio.sleep(5)
                        continue
                    return results

                data = response.json()

                active_codes = data.get("active", [])

                for item in active_codes:
                    code = item.get("code")
                    added_at = item.get("addedAt")
                    expires_at_raw = item.get("expiresAt")
                    if code:
                        code_date = format_date(added_at) if added_at else None
                        expires_at = format_date(expires_at_raw) if expires_at_raw else None
                        results.append((code.upper(), code_date, expires_at, added_at))

                print(f"[Scraper] Found {len(results)} active codes from API")
                return results

        except Exception as e:
            print(f"[Scraper Error] Attempt {attempt + 1}/3: {e}")
            if attempt < 2:
                await asyncio.sleep(5)
            else:
                print("[Scraper] All retries failed")

    return results


def sort_key(item):
    code, code_date, expires_at, added_at = item
    return added_at or "9999"


async def post_new_codes(new_codes: list, added_by: str = "Auto"):
    if not new_codes:
        return

    new_codes = sorted(new_codes, key=sort_key)

    for guild in bot.guilds:
        channel = get_channel(guild)
        if not channel:
            continue

        for code, code_date, expires_at, _ in new_codes:
            try:
                embed = create_code_embed(code, code_date, expires_at, added_by)
                await channel.send(embed=embed)
                await asyncio.sleep(1.4)
            except Exception as e:
                print(f"Failed to post in {guild.name}: {e}")


@tasks.loop(minutes=45)
async def auto_scrape_task():
    print("[Auto Scraper] Checking for new codes...")
    scraped = await scrape_codes()
    
    new_codes = []
    for code, code_date, expires_at, added_at in scraped:
        cursor.execute("SELECT code FROM codes WHERE code=?", (code,))
        if cursor.fetchone() is None:
            cursor.execute(
                "INSERT INTO codes (code, added_by, added_at, code_date, expires_at) VALUES (?, ?, ?, ?, ?)",
                (code, "Auto", datetime.now().isoformat(), code_date, expires_at)
            )
            new_codes.append((code, code_date, expires_at, added_at))
    
    conn.commit()

    if new_codes:
        print(f"[Auto Scraper] Found {len(new_codes)} new codes")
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
        print(f"Failed to sync: {e}")

    if not auto_scrape_task.is_running():
        auto_scrape_task.start()
        print("Auto scraper started")


@bot.tree.command(description="Add codes manually")
@checks.has_permissions(manage_guild=True)
async def addcode(interaction: discord.Interaction, codes: str):
    channel = get_channel(interaction.guild)

    if channel is None:
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("⚠️ An admin must setup the bot first.", ephemeral=True)
            return

        await interaction.response.send_message(
            "Select the channel where codes should be posted:",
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
            "INSERT INTO codes (code, added_by, added_at, code_date, expires_at) VALUES (?, ?, ?, ?, ?)",
            (code, interaction.user.name, datetime.now().isoformat(), None, None)
        )
        conn.commit()

        embed = create_code_embed(code, None, None, interaction.user.name)
        await channel.send(embed=embed)
        added.append(code)

    await interaction.response.send_message(f"Added **{len(added)}** code(s).", ephemeral=True)


@bot.tree.command(description="Force check for new codes")
@checks.has_permissions(administrator=True)
async def scrapenow(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    
    scraped = await scrape_codes()
    new_codes = []

    for code, code_date, expires_at, added_at in scraped:
        cursor.execute("SELECT code FROM codes WHERE code=?", (code,))
        if cursor.fetchone() is None:
            cursor.execute(
                "INSERT INTO codes (code, added_by, added_at, code_date, expires_at) VALUES (?, ?, ?, ?, ?)",
                (code, "Manual", datetime.now().isoformat(), code_date, expires_at)
            )
            new_codes.append((code, code_date, expires_at, added_at))

    conn.commit()

    if new_codes:
        await post_new_codes(new_codes, "Manual")
        await interaction.followup.send(f"Found and posted **{len(new_codes)}** new codes.", ephemeral=True)
    else:
        await interaction.followup.send("No new codes found.", ephemeral=True)


@bot.tree.command(description="Show all codes (paginated)")
async def allcodes(interaction: discord.Interaction):
    cursor.execute("SELECT code, code_date, expires_at FROM codes ORDER BY added_at DESC")
    rows = cursor.fetchall()
    
    if not rows:
        return await interaction.response.send_message("No codes found.", ephemeral=True)

    view = AllCodesView(rows, per_page=15)
    await interaction.response.send_message(embed=view.get_embed(), view=view, ephemeral=True)


@bot.tree.command(description="Help")
async def help(interaction: discord.Interaction):
    embed = discord.Embed(
        title="Where Codes Meet",
        description="Automatically tracks and posts new Where Winds Meet redeem codes.",
        color=0x27AE60
    )
    embed.add_field(
        name="Commands",
        value=(
            "`/allcodes` — Show all codes (paginated)\n"
            "`/addcode` — Manually add codes (Mods)\n"
            "`/scrapenow` — Force check for new codes (Admin)\n"
            "`/help` — This message"
        ),
        inline=False
    )
    embed.set_footer(text="Codes update automatically every 45 minutes")
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command()
@checks.has_permissions(administrator=True)
async def deletecode(interaction: discord.Interaction, code: str):
    code = code.upper()
    cursor.execute("DELETE FROM codes WHERE code=?", (code,))
    conn.commit()
    await interaction.response.send_message(f"Deleted `{code}`", ephemeral=True)


@bot.tree.command()
@checks.has_permissions(administrator=True)
async def deleteallcodes(interaction: discord.Interaction):
    cursor.execute("DELETE FROM codes")
    conn.commit()
    await interaction.response.send_message("All codes deleted.", ephemeral=True)


bot.run(TOKEN)
