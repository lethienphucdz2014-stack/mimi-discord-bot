from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import urlparse

from aiohttp import web
import discord
import httpx
from discord import app_commands
from discord.ext import commands

from ai_client import AIClient, AIClientError
from config import Settings, load_settings
from memory import MemoryStore
from persona import MOOD_STYLES, build_system_prompt

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("waguri-bot")

SAKURA_PINK = 0xFF8FAB


def strip_bot_mention(text: str, bot_id: int) -> str:
    """Remove direct @mention tags targeting this bot from user text."""
    pattern = rf"<@!?{bot_id}>"
    return re.sub(pattern, "", text).strip()


def split_discord_message(text: str, limit: int = 1950) -> list[str]:
    """Split text into chunks safely below Discord's 2000-character message limit."""
    cleaned = text.strip()
    if not cleaned:
        return []
    if len(cleaned) <= limit:
        return [cleaned]

    chunks: list[str] = []
    remaining = cleaned
    while len(remaining) > limit:
        cut = remaining.rfind("\n\n", 0, limit)
        if cut < limit // 3:
            cut = remaining.rfind("\n", 0, limit)
        if cut < limit // 3:
            cut = remaining.rfind(" ", 0, limit)
        if cut <= 0:
            cut = limit
        chunks.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    if remaining:
        chunks.append(remaining)
    return chunks


def should_respond(
    is_dm: bool,
    is_mentioned: bool,
    is_reply_to_bot: bool,
    is_auto_channel: bool,
) -> bool:
    """Determine whether the bot should reply to an incoming message."""
    return is_dm or is_mentioned or is_reply_to_bot or is_auto_channel


def _find_ollama_executable() -> str | None:
    found = shutil.which("ollama")
    if found:
        return found
    local_app = os.getenv("LOCALAPPDATA", "")
    if local_app:
        candidate = Path(local_app) / "Programs" / "Ollama" / "ollama.exe"
        if candidate.exists():
            return str(candidate)
    return None


async def ensure_ollama_running(settings: Settings) -> None:
    """Auto-start local Ollama server when Ollama is enabled or configured as fallback."""
    if settings.ai_provider not in {"ollama", "auto"}:
        return

    parsed = urlparse(settings.ollama_base_url)
    if parsed.hostname not in {"localhost", "127.0.0.1"}:
        return

    tags_url = f"{settings.ollama_base_url}/api/tags"
    async with httpx.AsyncClient(timeout=2.0) as client:
        try:
            resp = await client.get(tags_url)
            if resp.status_code == 200:
                return
        except httpx.HTTPError:
            pass

    exe = _find_ollama_executable()
    if not exe:
        if settings.ai_provider == "ollama":
            logger.warning("Không tìm thấy file cài đặt Ollama để tự khởi động.")
        return

    logger.info("Đang tự khởi động Ollama server ở chế độ nền...")
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
        subprocess, "DETACHED_PROCESS", 0
    )
    subprocess.Popen(
        [exe, "serve"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation_flags,
    )

    async with httpx.AsyncClient(timeout=2.0) as client:
        for _ in range(30):
            await asyncio.sleep(0.5)
            try:
                resp = await client.get(tags_url)
                if resp.status_code == 200:
                    logger.info("Ollama server đã sẵn sàng!")
                    return
            except httpx.HTTPError:
                continue
    logger.warning("Đã bật Ollama nhưng chưa thấy phản hồi sau 15 giây.")


async def warmup_ollama_model(settings: Settings) -> None:
    """Preload the fast Ollama model into memory in the background for snappy replies."""
    if settings.ai_provider not in {"ollama", "auto"}:
        return
    fast_model = settings.ollama_fast_model or settings.ollama_model
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            await client.post(
                f"{settings.ollama_base_url}/api/chat",
                json={
                    "model": fast_model,
                    "messages": [],
                    "keep_alive": "15m",
                },
            )
            logger.info("Đã nạp sẵn model nhanh %s vào RAM!", fast_model)
    except httpx.HTTPError as exc:
        logger.debug("Bỏ qua pre-warm Ollama: %s", exc)


def format_uptime(seconds: float) -> str:
    total = int(max(0, seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    days, hours = divmod(hours, 24)
    if days > 0:
        return f"{days}d {hours}h {minutes}m"
    if hours > 0:
        return f"{hours}h {minutes}m {secs}s"
    return f"{minutes}m {secs}s"


class WaguriBot(commands.Bot):
    """Romantic AI Discord bot with persistent per-user conversation memory."""

    def __init__(self, settings: Settings) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(command_prefix="!", intents=intents, help_command=None)
        self.settings = settings
        self.memory = MemoryStore(settings.db_path)
        self.ai_client = AIClient(settings)
        self.started_at = time.monotonic()
        self._synced_guilds: set[int] = set()
        self._health_runner: web.AppRunner | None = None
        self.chat_paused: bool = False

    async def setup_hook(self) -> None:
        await ensure_ollama_running(self.settings)
        if self.settings.ai_provider in {"ollama", "auto"}:
            asyncio.create_task(warmup_ollama_model(self.settings))
        if self.settings.health_port > 0 and self._health_runner is None:
            await self._start_health_server(self.settings.health_port)
        self._register_commands()

    async def start_health_server_if_needed(self) -> None:
        """Start the HTTP health server once if HEALTH_PORT/PORT is configured."""
        if self.settings.health_port > 0 and self._health_runner is None:
            await self._start_health_server(self.settings.health_port)

    async def _start_health_server(self, port: int) -> None:
        app = web.Application()

        async def health(_: web.Request) -> web.Response:
            return web.Response(text=f"{self.settings.bot_name} is online 🌸")

        app.router.add_get("/", health)
        app.router.add_get("/health", health)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, host="0.0.0.0", port=port)
        await site.start()
        self._health_runner = runner
        logger.info("Health server đang lắng nghe tại port %d (phục vụ chạy 24/7).", port)

    async def close(self) -> None:
        if self._health_runner is not None:
            await self._health_runner.cleanup()
        await self.ai_client.close()
        await super().close()

    def _scope_key(self, channel_id: int, user_id: int) -> str:
        return f"{channel_id}:{user_id}"

    def _is_auto_channel(self, channel_id: int) -> bool:
        return (
            channel_id in self.settings.allowed_channel_ids
            or self.memory.is_channel_auto_reply(channel_id)
        )

    async def _sync_guild_commands(self, guild: discord.Guild) -> None:
        if guild.id in self._synced_guilds:
            return
        self.tree.copy_global_to(guild=guild)
        synced = await self.tree.sync(guild=guild)
        self._synced_guilds.add(guild.id)
        logger.info("Đã đồng bộ tức thì %d lệnh vào server '%s'.", len(synced), guild.name)

    def _build_help_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title=f"🌸 Bảng lệnh của {self.settings.bot_name}",
            description=(
                f"Cậu có thể nhắn trực tiếp qua **DM**, **@{self.settings.bot_name}**, "
                "**Reply** tin nhắn của mình, hoặc bật `/kenhchat` để trò chuyện tự nhiên không giới hạn nhé~"
            ),
            color=SAKURA_PINK,
        )
        embed.add_field(
            name="💬 Trò chuyện & Kênh",
            value=(
                "`/kenhchat` — Bật/tắt tự trả lời mọi tin nhắn trong kênh\n"
                "`/reset` — Quên cuộc trò chuyện hiện tại để bắt đầu lại\n"
                "`/thathinh` — Nhận ngay một câu thả thính ngọt ngào"
            ),
            inline=False,
        )
        embed.add_field(
            name="🎀 Cá nhân hóa",
            value=(
                "`/xungho` — Chọn cách xưng hô (`cậu - mình`, `anh - em`...)\n"
                "`/tamtrang` — Đổi tâm trạng của bot (ngọt ngào, nũng nịu, thơ mộng...)"
            ),
            inline=False,
        )
        embed.add_field(
            name="✨ Thông tin & Trạng thái",
            value=(
                "`/status` — Kiểm tra bot & AI đang Online hay Offline\n"
                "`/tamnghi` — Cho Mimi tạm nghỉ (tắt chat nhưng `/status` vẫn rep)\n"
                "`/trangthai` — Xem cấu hình AI, ký ức & thời gian hoạt động\n"
                "`/help` — Hiện lại bảng lệnh này"
            ),
            inline=False,
        )
        embed.set_footer(text="Hỗ trợ cả lệnh gõ '/' và '!' (vd: /help hoặc !help)")
        return embed

    def _register_commands(self) -> None:
        @self.hybrid_command(
            name="help",
            description="Xem danh sách tất cả các lệnh và cách trò chuyện với bot",
        )
        async def help_cmd(ctx: commands.Context) -> None:
            await ctx.reply(embed=self._build_help_embed(), mention_author=False)

        @self.hybrid_command(
            name="reset",
            description="Quên cuộc trò chuyện hiện tại để bắt đầu lại từ đầu",
        )
        async def reset_cmd(ctx: commands.Context) -> None:
            scope = self._scope_key(ctx.channel.id, ctx.author.id)
            deleted = self.memory.clear_history(scope)
            await ctx.reply(
                f"Ừm... mình đã cất gọn {deleted} tin nhắn cũ vào ngăn kéo kỷ niệm rồi nhé! "
                "Chúng mình bắt đầu lại câu chuyện mới nào~ 🌸",
                ephemeral=True,
                mention_author=False,
            )

        @self.hybrid_command(
            name="xungho",
            description="Đổi cách xưng hô với bạn (vd: cậu - mình, anh - em)",
        )
        @app_commands.describe(kieu="Chọn hoặc tự nhập cặp xưng hô bạn muốn")
        @app_commands.choices(
            kieu=[
                app_commands.Choice(name="Cậu - Mình (mặc định)", value="cậu - mình"),
                app_commands.Choice(name="Anh - Em (ngọt ngào)", value="anh - em"),
                app_commands.Choice(name="Tớ - Cậu (thân thiết)", value="tớ - cậu"),
                app_commands.Choice(name="Em - Anh (chiều chuộng)", value="em - anh"),
            ]
        )
        async def xungho_cmd(ctx: commands.Context, kieu: str) -> None:
            cleaned = kieu.strip()
            if not cleaned or len(cleaned) > 40:
                await ctx.reply(
                    "Kiểu xưng hô hơi lạ quá~ Hãy nhập ngắn gọn như `cậu - mình` hoặc `anh - em` nhé!",
                    ephemeral=True,
                    mention_author=False,
                )
                return
            self.memory.set_user_pronouns(ctx.author.id, cleaned)
            await ctx.reply(
                f"Đã nhớ rồi nha~ Từ giờ mình sẽ xưng hô kiểu **{cleaned}** với bạn đó! ✨🍰",
                ephemeral=True,
                mention_author=False,
            )

        @self.hybrid_command(
            name="tamtrang",
            description="Đổi tâm trạng và phong cách trả lời của bot",
        )
        @app_commands.describe(kieu="Chọn sắc thái cảm xúc bạn thích")
        @app_commands.choices(
            kieu=[
                app_commands.Choice(name="🌸 Ngọt ngào & tinh tế", value="ngot_ngao"),
                app_commands.Choice(name="🙈 Hơi dỗi đáng yêu", value="nung_niu"),
                app_commands.Choice(name="✨ Nhẹ nhàng & sâu lắng", value="tho_mong"),
                app_commands.Choice(name="🍰 Ân cần & quan tâm", value="am_ap"),
            ]
        )
        async def tamtrang_cmd(ctx: commands.Context, kieu: str) -> None:
            if kieu not in MOOD_STYLES:
                await ctx.reply(
                    "Hãy chọn một tâm trạng hợp lệ: `ngot_ngao`, `nung_niu`, `tho_mong`, `am_ap`.",
                    ephemeral=True,
                    mention_author=False,
                )
                return
            self.memory.set_user_mood(ctx.author.id, kieu)
            label, _ = MOOD_STYLES[kieu]
            await ctx.reply(
                f"Mình vừa đổi sang tâm trạng **{label}** rồi nha~ Hãy nói chuyện với mình đi! 💕",
                ephemeral=True,
                mention_author=False,
            )

        @self.hybrid_command(
            name="kenhchat",
            description="Bật/tắt chế độ tự động trả lời mọi tin nhắn trong kênh này",
        )
        async def kenhchat_cmd(ctx: commands.Context) -> None:
            if ctx.guild is None:
                await ctx.reply(
                    "Trong tin nhắn riêng (DM) thì lúc nào mình cũng tự trả lời bạn rồi mà~ 🌸",
                    ephemeral=True,
                    mention_author=False,
                )
                return
            current = self.memory.is_channel_auto_reply(ctx.channel.id)
            new_state = not current
            self.memory.set_channel_auto_reply(ctx.channel.id, new_state)
            if new_state:
                msg = (
                    "Đã bật chế độ trò chuyện tự động trong kênh này! "
                    "Từ giờ bạn cứ nhắn bình thường, không cần @tag mình đâu nha~ 💕"
                )
            else:
                msg = (
                    "Đã tắt chế độ tự động ở kênh này. "
                    "Khi nào muốn nói chuyện thì cứ @tag hoặc reply tin nhắn của mình nhé! 🌸"
                )
            await ctx.reply(msg, mention_author=False)

        @self.hybrid_command(
            name="thathinh",
            description="Nhờ bot gửi một câu thả thính ngọt ngào bất ngờ cho bạn",
        )
        async def thathinh_cmd(ctx: commands.Context) -> None:
            await ctx.defer()
            pronouns = (
                self.memory.get_user_pronouns(ctx.author.id)
                or self.settings.default_pronouns
            )
            mood = self.memory.get_user_mood(ctx.author.id) or self.settings.default_mood
            system_prompt = build_system_prompt(
                bot_name=self.settings.bot_name,
                user_name=ctx.author.display_name,
                pronouns=pronouns,
                mood=mood,
                extra_persona=self.settings.extra_persona,
            )
            try:
                reply = await self.ai_client.generate_reply(
                    system_prompt,
                    [
                        {
                            "role": "user",
                            "content": "Hãy gửi cho mình một câu thả thính hoặc lời nhắn thật ngọt ngào, bất ngờ và hơi ngượng ngùng đáng yêu nhé!",
                        }
                    ],
                )
            except AIClientError as exc:
                await ctx.reply(f"Ưm... có chút trục trặc nhỏ rồi: {exc}", mention_author=False)
                return
            await ctx.reply(reply, mention_author=False)

        @self.hybrid_command(
            name="status",
            description="Kiểm tra nhanh bot & bộ não AI đang Online hay Offline",
        )
        async def status_cmd(ctx: commands.Context) -> None:
            ollama_ok, loaded_models = await self.ai_client.check_ollama_online()
            has_cloud = self.settings.gemini_api_key.startswith("AIza") or bool(
                self.settings.openai_api_key
            )
            ai_ready = ollama_ok or has_cloud

            if self.chat_paused:
                state_text = "🟡 Đang tạm nghỉ (bấm `/tamnghi` để đánh thức)"
                color = 0xFFD166
            elif ai_ready:
                state_text = "🟢 Online — Sẵn sàng trò chuyện"
                color = 0x57F287
            else:
                state_text = "🔴 AI Offline (Discord bot vẫn đang chạy và nhận lệnh)"
                color = 0xED4245

            ping_ms = round(self.latency * 1000)
            embed = discord.Embed(
                title=f"📡 Trạng thái {self.settings.bot_name}",
                description=f"**Trạng thái chung:** {state_text}",
                color=color,
            )
            embed.add_field(
                name="Discord Bot",
                value=f"🟢 Online ({ping_ms}ms)",
                inline=True,
            )
            embed.add_field(
                name="Ollama Local",
                value=(
                    f"🟢 Online ({len(loaded_models)} model)"
                    if ollama_ok
                    else "🔴 Đang tắt"
                ),
                inline=True,
            )
            embed.add_field(
                name="Online liên tục",
                value=format_uptime(time.monotonic() - self.started_at),
                inline=True,
            )
            if self.ai_client.last_model_used:
                embed.add_field(
                    name="Model trả lời gần nhất",
                    value=f"`{self.ai_client.last_model_used}`",
                    inline=False,
                )
            await ctx.reply(embed=embed, mention_author=False)

        @self.hybrid_command(
            name="tamnghi",
            description="Bật/tắt chế độ tạm nghỉ (tắt chat AI nhưng /status vẫn trả lời)",
        )
        async def tamnghi_cmd(ctx: commands.Context) -> None:
            self.chat_paused = not self.chat_paused
            if self.chat_paused:
                await self.change_presence(
                    status=discord.Status.idle,
                    activity=discord.Activity(
                        type=discord.ActivityType.watching,
                        name="đang nghỉ ngơi 🌙 | /status",
                    ),
                )
                await ctx.reply(
                    "Mình đi nghỉ một lát nha~ Khi nào cần gọi lại thì gõ `/tamnghi` hoặc kiểm tra bằng `/status` nhé! 🌙",
                    mention_author=False,
                )
            else:
                await self.change_presence(
                    status=discord.Status.online,
                    activity=discord.Activity(
                        type=discord.ActivityType.listening,
                        name="cậu tâm sự 🌸 | /help",
                    ),
                )
                await ctx.reply(
                    "Mình dậy rồi đây! Tiếp tục nói chuyện với cậu nhé~ 🌸",
                    mention_author=False,
                )

        @self.hybrid_command(
            name="trangthai",
            description="Xem thông tin AI, ký ức và thời gian hoạt động của bot",
        )
        async def trangthai_cmd(ctx: commands.Context) -> None:
            scope = self._scope_key(ctx.channel.id, ctx.author.id)
            saved_count = self.memory.count_history(scope)
            pronouns = (
                self.memory.get_user_pronouns(ctx.author.id)
                or self.settings.default_pronouns
            )
            mood = self.memory.get_user_mood(ctx.author.id) or self.settings.default_mood
            mood_label, _ = MOOD_STYLES.get(mood, MOOD_STYLES["ngot_ngao"])
            embed = discord.Embed(
                title=f"🌸 Trạng thái của {self.settings.bot_name}",
                color=SAKURA_PINK,
            )
            embed.add_field(name="Bộ não AI", value=self.ai_client.active_model_label(), inline=False)
            embed.add_field(name="Lượt chat", value="Không giới hạn ∞", inline=True)
            embed.add_field(name="Online", value=format_uptime(time.monotonic() - self.started_at), inline=True)
            embed.add_field(
                name="Ký ức kênh này",
                value=f"{saved_count}/{self.settings.max_history_messages} tin nhắn",
                inline=True,
            )
            embed.add_field(name="Xưng hô", value=f"`{pronouns}`", inline=True)
            embed.add_field(name="Tâm trạng", value=mood_label, inline=True)
            if self.ai_client.last_provider_used:
                embed.add_field(
                    name="Phản hồi gần nhất qua",
                    value=self.ai_client.last_provider_used,
                    inline=True,
                )
            await ctx.reply(embed=embed, ephemeral=True, mention_author=False)

    async def on_ready(self) -> None:
        activity = discord.Activity(
            type=discord.ActivityType.listening,
            name="cậu tâm sự 🌸 | /help",
        )
        await self.change_presence(status=discord.Status.online, activity=activity)
        for guild in self.guilds:
            try:
                await self._sync_guild_commands(guild)
            except discord.HTTPException as exc:
                logger.warning("Không thể sync lệnh cho server '%s': %s", guild.name, exc)
        logger.info(
            "Bot %s (%s) đã online trên %d server! AI: %s",
            self.user,
            self.settings.bot_name,
            len(self.guilds),
            self.ai_client.active_model_label(),
        )

    async def on_guild_join(self, guild: discord.Guild) -> None:
        try:
            await self._sync_guild_commands(guild)
        except discord.HTTPException as exc:
            logger.warning("Không thể sync lệnh khi vào server '%s': %s", guild.name, exc)

    async def _is_reply_to_bot(self, message: discord.Message) -> bool:
        if not message.reference or not self.user:
            return False
        resolved = message.reference.resolved
        if isinstance(resolved, discord.Message):
            return resolved.author.id == self.user.id
        if message.reference.message_id:
            try:
                referenced = await message.channel.fetch_message(message.reference.message_id)
                return referenced.author.id == self.user.id
            except discord.HTTPException:
                return False
        return False

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or self.user is None:
            return

        # Allow prefix commands like !help, !status, !reset, !xungho, !kenhchat to run first
        ctx = await self.get_context(message)
        if ctx.valid:
            await self.process_commands(message)
            return

        if self.chat_paused:
            return

        is_dm = message.guild is None
        is_mentioned = self.user in message.mentions
        is_reply_to_bot = await self._is_reply_to_bot(message)
        is_auto_channel = self._is_auto_channel(message.channel.id)

        if not should_respond(is_dm, is_mentioned, is_reply_to_bot, is_auto_channel):
            return

        user_text = strip_bot_mention(message.content, self.user.id)
        if not user_text:
            if message.attachments:
                user_text = "(Gửi một hình ảnh hoặc tệp đính kèm)"
            else:
                return

        scope_key = self._scope_key(message.channel.id, message.author.id)
        pronouns = (
            self.memory.get_user_pronouns(message.author.id)
            or self.settings.default_pronouns
        )
        mood = self.memory.get_user_mood(message.author.id) or self.settings.default_mood
        system_prompt = build_system_prompt(
            bot_name=self.settings.bot_name,
            user_name=message.author.display_name,
            pronouns=pronouns,
            mood=mood,
            extra_persona=self.settings.extra_persona,
        )

        history = self.memory.get_history(
            scope_key, limit=max(0, self.settings.max_history_messages - 2)
        )
        prompt_messages = [*history, {"role": "user", "content": user_text}]

        try:
            async with message.channel.typing():
                reply = await self.ai_client.generate_reply(system_prompt, prompt_messages)
        except AIClientError as exc:
            logger.warning("AIClientError: %s", exc)
            await message.reply(f"Ưm... có chút trục trặc nhỏ rồi: {exc}", mention_author=False)
            return
        except Exception as exc:
            logger.exception("Lỗi không mong đợi khi xử lý tin nhắn: %s", exc)
            await message.reply(
                "Hic, đầu óc mình tự nhiên hơi quay cuồng xíu... bạn nhắn lại thử nhé~ 🌸",
                mention_author=False,
            )
            return

        self.memory.add_exchange(
            scope_key=scope_key,
            user_text=user_text,
            assistant_text=reply,
            max_history=self.settings.max_history_messages,
        )

        chunks = split_discord_message(reply)
        for index, chunk in enumerate(chunks):
            if index == 0 and not is_dm:
                await message.reply(chunk, mention_author=False)
            else:
                await message.channel.send(chunk)


async def start_standalone_health_server(settings: Settings) -> web.AppRunner | None:
    """Start HTTP health server before Discord login so cloud hosts keep the container alive."""
    if settings.health_port <= 0:
        return None
    app = web.Application()

    async def health(_: web.Request) -> web.Response:
        return web.Response(text=f"{settings.bot_name} is online 🌸")

    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=settings.health_port)
    await site.start()
    logger.info("Health server đang lắng nghe tại port %d (phục vụ chạy 24/7).", settings.health_port)
    return runner


async def run_bot_with_backoff(settings: Settings) -> None:
    """Run Discord bot with smart backoff when shared cloud IPs hit Discord 429 rate limits."""
    health_runner = await start_standalone_health_server(settings)
    delay = 60
    try:
        while True:
            bot = WaguriBot(settings)
            bot._health_runner = health_runner
            try:
                async with bot:
                    await bot.start(settings.discord_token)
                break
            except discord.LoginFailure:
                raise
            except discord.HTTPException as exc:
                if exc.status == 429:
                    logger.warning(
                        "IP của server Cloud đang bị Discord giới hạn tạm thời (429). "
                        "Đợi %d giây rồi tự kết nối lại (không spam restart)...",
                        delay,
                    )
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 300)
                    continue
                raise
            finally:
                # Keep standalone health_runner alive across retries
                bot._health_runner = None
    finally:
        if health_runner is not None:
            await health_runner.cleanup()


def main() -> None:
    settings = load_settings()
    if not settings.discord_token or settings.discord_token == "your_discord_bot_token_here":
        raise SystemExit(
            "Bạn chưa điền DISCORD_TOKEN vào file .env! "
            "Hãy mở file .env rồi dán token bot Discord vào nhé."
        )
    asyncio.run(run_bot_with_backoff(settings))


if __name__ == "__main__":
    main()
