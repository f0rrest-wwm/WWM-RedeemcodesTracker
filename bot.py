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
    code_date TEXT
)
""")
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
            emoji="✅",
            custom_id=f"redeem:{code}"
        )
        status_btn = discord.ui.Button(
            label="Redeemed by",
            style=discord.ButtonStyle.grey,
            emoji="👥",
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

        if not users:
            description = "*No one has redeemed this code yet.*"
        else:
            description = "\n".join(f"• **{user}**" for user in users[:25])
            if len(users) > 25:
                description += f"\n\n*...and {len(users)-25} more*"

        embed = discord.Embed(
            title=f"Redeemed by — `{self.code}`",
            description=description,
            color=0x5865F2
        )
        embed.set_footer(text=f"{len(users)} total")
        await interaction.response.send_message(embed=embed, ephemeral=True)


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
        for code, date in page_codes:
            if date:
                lines.append(f"`{code}`  ·  {date}")
            else:
                lines.append(f"`{code}`")

        embed = discord.Embed(
            title="Recent Codes",
            description="\n".join(lines) if lines else "No codes on this page.",
            color=0x5865F2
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


class MissingCodesView(discord.ui.View):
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

        text = "\n".join(f"`{code}`" for code in page_codes)

        embed = discord.Embed(
            title="Missing Codes",
            description=text if text else "No codes on this page.",
            color=0xFEE75C
        )
        embed.set_footer(text=f"Page {self.current_page + 1}/{self.total_pages}  •  {len(self.codes)} remaining")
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


def get_redeem_count(code: str) -> int:
    cursor.execute("SELECT COUNT(*) FROM redeemed WHERE code=?", (code,))
    return cursor.fetchone()[0]


def create_code_embed(code: str, code_date: str = None, added_by: str = "Auto"):
    redeem_count = get_redeem_count(code)

    embed = discord.Embed(
        description=f"```\n{code}\n```",
        color=0x57F287
    )

    if code_date:
        embed.add_field(name="Date", value=f"`{code_date}`", inline=True)
    
    embed.add_field(name="Redeemed", value=f"`{redeem_count}`", inline=True)
    embed.set_footer(text=f"Added by {added_by}")
    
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
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get("https://codes.yar.gg/api/codes")
            data = response.json()

            active_codes = data.get("active", [])

            for item in active_codes:
                code = item.get("code")
                added_at = item.get("addedAt")
                if code:
                    code_date = format_date(added_at) if added_at else None
                    results.append((code.upper(), code_date, added_at))

            print(f"[Scraper] Found {len(results)} active codes from API")

    except Exception as e:
        print(f"[Scraper Error] {e}")

    return results


def sort_key(item):
    code, code_date, added_at = item
    return added_at or "9999"


async def post_new_codes(new_codes: list, added_by: str = "Auto"):
    if not new_codes:
        return

    new_codes = sorted(new_codes, key=sort_key)

    for guild in bot.guilds:
        channel = get_channel(guild)
        if not channel:
            continue

        for code, code_date, _ in new_codes:
            try:
                embed = create_code_embed(code, code_date, added_by)
                await channel.send(embed=embed, view=CodeView(code))
                await asyncio.sleep(1.4)
            except Exception as e:
                print(f"Failed to post in {guild.name}: {e}")


@tasks.loop(minutes=45)
async def auto_scrape_task():
    print("[Auto Scraper] Checking for new codes...")
    scraped = await scrape_codes()
    
    new_codes = []
    for code, code_date, added_at in scraped:
        cursor.execute("SELECT code FROM codes WHERE code=?", (code,))
        if cursor.fetchone() is None:
            cursor.execute(
                "INSERT INTO codes VALUES (?, ?, ?, ?)",
                (code, "Auto", datetime.now().isoformat(), code_date)
            )
            new_codes.append((code, code_date, added_at))
    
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
            "INSERT INTO codes VALUES (?, ?, ?, ?)",
            (code, interaction.user.name, datetime.now().isoformat(), None)
        )
        conn.commit()

        embed = create_code_embed(code, None, interaction.user.name)
        await channel.send(embed=embed, view=CodeView(code))
        added.append(code)

    await interaction.response.send_message(f"Added **{len(added)}** code(s).", ephemeral=True)


@bot.tree.command(description="Force check for new codes")
@checks.has_permissions(administrator=True)
async def scrapenow(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    
    scraped = await scrape_codes()
    new_codes = []

    for code, code_date, added_at in scraped:
        cursor.execute("SELECT code FROM codes WHERE code=?", (code,))
        if cursor.fetchone() is None:
            cursor.execute(
                "INSERT INTO codes VALUES (?, ?, ?, ?)",
                (code, "Manual", datetime.now().isoformat(), code_date)
            )
            new_codes.append((code, code_date, added_at))

    conn.commit()

    if new_codes:
        await post_new_codes(new_codes, "Manual")
        await interaction.followup.send(f"Found and posted **{len(new_codes)}** new codes.", ephemeral=True)
    else:
        await interaction.followup.send("No new codes found.", ephemeral=True)


@bot.tree.command(description="Show all codes (paginated)")
async def allcodes(interaction: discord.Interaction):
    cursor.execute("SELECT code, code_date FROM codes ORDER BY added_at DESC")
    rows = cursor.fetchall()
    
    if not rows:
        return await interaction.response.send_message("No codes found.", ephemeral=True)

    view = AllCodesView(rows, per_page=15)
    await interaction.response.send_message(embed=view.get_embed(), view=view, ephemeral=True)


@bot.tree.command(description="Codes you still need (paginated)")
async def mymissing(interaction: discord.Interaction):
    cursor.execute("SELECT code FROM codes")
    all_codes = {r[0] for r in cursor.fetchall()}
    cursor.execute("SELECT code FROM redeemed WHERE user_id=?", (str(interaction.user.id),))
    redeemed = {r[0] for r in cursor.fetchall()}
    missing = sorted(all_codes - redeemed)
    
    if not missing:
        embed = discord.Embed(
            title="All Caught Up",
            description="You have redeemed every available code.",
            color=0x57F287
        )
        return await interaction.response.send_message(embed=embed, ephemeral=True)

    view = MissingCodesView(missing, per_page=15)
    await interaction.response.send_message(embed=view.get_embed(), view=view, ephemeral=True)


@bot.tree.command(description="Your stats")
async def stats(interaction: discord.Interaction):
    cursor.execute("SELECT COUNT(*) FROM codes")
    total = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM redeemed WHERE user_id=?", (str(interaction.user.id),))
    redeemed = cursor.fetchone()[0]

    embed = discord.Embed(title="Your Stats", color=0xEB459E)
    embed.add_field(name="Total Codes", value=str(total), inline=True)
    embed.add_field(name="Redeemed", value=str(redeemed), inline=True)
    embed.add_field(name="Remaining", value=str(total - redeemed), inline=True)
    
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(description="Help")
async def help(interaction: discord.Interaction):
    embed = discord.Embed(
        title="Codes Bot",
        description="Track Where Winds Meet redeem codes.",
        color=0x5865F2
    )
    embed.add_field(
        name="Commands",
        value=(
            "`/mymissing` — Codes you still need\n"
            "`/allcodes` — All codes (paginated)\n"
            "`/stats` — Your progress\n"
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


bot.run(TOKEN)
