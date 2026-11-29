"""Bot Join to Create (phòng voice tạm) viết bằng Python + discord.py 2.x"""
from __future__ import annotations

import os
import re
import sys
import time
from typing import Dict, Optional

import discord
from discord import app_commands
from dotenv import load_dotenv

from status import start_status

load_dotenv()

TOKEN = os.getenv("TOKEN", "").strip()
GUILD_ID = os.getenv("GUILD_ID", "").strip()
# Hỗ trợ nhiều kênh "Join to Create": JOIN_CHANNEL_IDS=id1,id2 (vẫn nhận JOIN_CHANNEL_ID cũ)
JOIN_IDS = {
    int(x)
    for x in re.split(r"[,\s]+", os.getenv("JOIN_CHANNEL_IDS") or os.getenv("JOIN_CHANNEL_ID") or "")
    if x.isdigit()
}

missing = []
if not TOKEN:
    missing.append("TOKEN")
if not JOIN_IDS:
    missing.append("JOIN_CHANNEL_IDS")
if missing:
    print(f"❌ Thiếu biến môi trường: {', '.join(missing)}")
    sys.exit(1)

COLOR = 0x2B2D31  # trùng nền dark mode của Discord nên nhìn như "trong suốt"
CREATE_COOLDOWN = 5  # giây
STATUS_INTERVAL = float(os.getenv("STATUS_INTERVAL") or 10)  # mặc định đổi trạng thái mỗi 10 giây
STATUS_PRESENCE = os.getenv("STATUS_PRESENCE") or "online"


class VoiceBot(discord.Client):
    def __init__(self) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        intents.voice_states = True  # không cần intent đặc biệt nào
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self.cooldowns: Dict[int, float] = {}
        self.cleaned = False

    async def setup_hook(self) -> None:
        # View có custom_id cố định nên bảng điều khiển cũ vẫn bấm được sau khi bot khởi động lại
        self.add_view(PanelView())
        self.tree.add_command(voice_group)

        try:
            if GUILD_ID.isdigit():
                guild = discord.Object(id=int(GUILD_ID))
                self.tree.copy_global_to(guild=guild)
                await self.tree.sync(guild=guild)
            else:
                await self.tree.sync()
            print("📌 Đã đăng ký lệnh")
        except discord.HTTPException as err:
            print(f"❌ Không đăng ký được lệnh (kiểm tra GUILD_ID và bot đã vào server chưa): {err}")

        start_status(
            self,
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "statuses.json"),
            interval=STATUS_INTERVAL,
            presence=STATUS_PRESENCE,
            extra={"rooms": self.count_rooms},
        )
        await start_web()

    def count_rooms(self) -> int:
        return sum(1 for g in self.guilds for c in g.voice_channels if is_temp(c))

    async def on_ready(self) -> None:
        print(f"✅ Đăng nhập: {self.user}")
        if self.cleaned:
            return
        self.cleaned = True
        # Dọn các phòng trống còn sót lại sau khi bot khởi động lại
        for guild in self.guilds:
            for ch in guild.voice_channels:
                if is_temp(ch) and not ch.members:
                    try:
                        await ch.delete(reason="Dọn phòng trống")
                    except discord.HTTPException:
                        pass

    async def on_voice_state_update(
        self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState
    ) -> None:
        try:
            # Vào kênh Join to Create -> tạo phòng
            if after.channel and after.channel.id in JOIN_IDS and not member.bot:
                await create_room(member, after.channel)

            old = before.channel
            if old is None or old == after.channel or not is_temp(old):
                return

            if not old.members:
                await old.delete(reason="Phòng trống")
            elif member.id == get_owner_id(old):
                # Chủ phòng rời đi mà còn người khác -> tự chuyển quyền
                nxt = next((m for m in old.members if not m.bot), None)
                if nxt:
                    await set_owner(old, nxt)
        except discord.HTTPException as err:
            print(f"⚠️ Lỗi xử lý voice: {err}")


client = VoiceBot()


# ---------- Quyền chủ phòng (không cần database) ----------
# Chủ phòng = thành viên có overwrite "Manage Channels" riêng trong phòng đó.
# Nhờ vậy bot khởi động lại vẫn biết ai là chủ.
def get_owner_id(ch: discord.VoiceChannel) -> Optional[int]:
    members, others = [], []
    for target, ow in ch.overwrites.items():
        if isinstance(target, discord.Role) or getattr(target, "type", None) is discord.Role:
            continue
        if ow.manage_channels is not True:
            continue
        (members if isinstance(target, discord.Member) else others).append(target)

    present = [m for m in members if m in ch.members]
    for group in (present, members, others):
        if group:
            return group[0].id
    return None


def is_temp(ch: object) -> bool:
    if not isinstance(ch, discord.VoiceChannel) or ch.id in JOIN_IDS:
        return False
    cats = {t.category_id for t in (client.get_channel(i) for i in JOIN_IDS) if t is not None}
    return ch.category_id in cats and get_owner_id(ch) is not None


async def set_owner(ch: discord.VoiceChannel, new_owner: discord.abc.User) -> None:
    for target, ow in ch.overwrites.items():
        if isinstance(target, discord.Member) and target.id != new_owner.id and ow.manage_channels:
            await ch.set_permissions(target, manage_channels=None)
    await ch.set_permissions(new_owner, view_channel=True, connect=True, manage_channels=True)


# ---------- Tạo phòng ----------
async def create_room(member: discord.Member, trigger: discord.VoiceChannel) -> None:
    now = time.monotonic()
    if now - client.cooldowns.get(member.id, 0) < CREATE_COOLDOWN:
        return
    client.cooldowns[member.id] = now

    room = await member.guild.create_voice_channel(
        name=f"Phòng của {member.display_name}"[:100],
        category=trigger.category,  # cùng category với kênh "Join to Create"
        reason=f"Phòng tạm của {member}",
    )
    await set_owner(room, member)

    try:
        await member.move_to(room)
    except discord.HTTPException:
        await room.delete()  # người dùng đã thoát kịp
        return

    try:
        await room.send(embed=panel_embed(), view=PanelView())
    except discord.HTTPException as err:
        print(f"⚠️ Không gửi được bảng điều khiển: {err}")


def panel_embed() -> discord.Embed:
    return discord.Embed(
        title="Điều khiển phòng voice",
        description="Chỉ **chủ phòng** dùng được các nút bên dưới.\nPhòng sẽ tự xoá khi không còn ai trong đó.",
        color=COLOR,
    )


# ---------- Kiểm tra quyền trước khi điều khiển ----------
async def say(interaction: discord.Interaction, text: str) -> None:
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True)
    else:
        await interaction.response.send_message(text, ephemeral=True)


async def get_room(interaction: discord.Interaction, owner_only: bool = True) -> Optional[discord.VoiceChannel]:
    ch = interaction.channel
    if not isinstance(ch, discord.VoiceChannel) or not is_temp(ch):
        await say(interaction, "❌ Chỉ dùng được trong phòng voice tạm.")
        return None
    if owner_only and interaction.user.id != get_owner_id(ch):
        await say(interaction, "❌ Chỉ chủ phòng mới dùng được.")
        return None
    return ch


# ---------- Form nhập (modal) ----------
class RenameModal(discord.ui.Modal, title="Đổi tên phòng"):
    value = discord.ui.TextInput(label="Tên mới (có thể thêm emoji)", placeholder="Phòng chill", max_length=100)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        ch = await get_room(interaction)
        if not ch:
            return
        try:
            await ch.edit(name=str(self.value).strip()[:100] or ch.name)
            await say(interaction, "✏️ Đã đổi tên phòng.")
        except discord.HTTPException:
            await say(interaction, "❌ Không đổi được tên. Discord chỉ cho đổi tên kênh 2 lần mỗi 10 phút, thử lại sau nhé.")


class LimitModal(discord.ui.Modal, title="Giới hạn người"):
    value = discord.ui.TextInput(label="Số người (0 = không giới hạn)", placeholder="0 - 99", max_length=2)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        ch = await get_room(interaction)
        if not ch:
            return
        raw = str(self.value).strip()
        if not raw.isdigit() or not 0 <= int(raw) <= 99:
            await say(interaction, "❌ Hãy nhập một số từ 0 đến 99.")
            return
        n = int(raw)
        await ch.edit(user_limit=n)
        await say(interaction, "👥 Đã bỏ giới hạn số người." if n == 0 else f"👥 Đã giới hạn tối đa {n} người.")


# ---------- Bảng điều khiển ----------
class PanelView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(label="Khoá / Mở", emoji="🔒", custom_id="vc_lock", row=0)
    async def lock(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        ch = await get_room(interaction)
        if not ch:
            return
        everyone = ch.guild.default_role
        ow = ch.overwrites_for(everyone)
        locked = ow.connect is False
        ow.connect = None if locked else False
        await ch.set_permissions(everyone, overwrite=ow)
        await say(interaction, "🔓 Đã mở phòng." if locked else "🔒 Đã khoá phòng. Chỉ người được cho phép mới vào được.")

    @discord.ui.button(label="Ẩn / Hiện", emoji="👁️", custom_id="vc_hide", row=0)
    async def hide(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        ch = await get_room(interaction)
        if not ch:
            return
        everyone = ch.guild.default_role
        ow = ch.overwrites_for(everyone)
        hidden = ow.view_channel is False
        ow.view_channel = None if hidden else False
        await ch.set_permissions(everyone, overwrite=ow)
        await say(interaction, "👁️ Phòng đã hiện lại." if hidden else "🙈 Đã ẩn phòng khỏi danh sách.")

    @discord.ui.button(label="Đổi tên", emoji="✏️", custom_id="vc_rename", row=0)
    async def rename(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if await get_room(interaction):
            await interaction.response.send_modal(RenameModal())

    @discord.ui.button(label="Giới hạn", emoji="👥", custom_id="vc_limit", row=0)
    async def limit(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if await get_room(interaction):
            await interaction.response.send_modal(LimitModal())

    @discord.ui.button(label="Nhận phòng", emoji="👑", custom_id="vc_claim", row=1)
    async def claim(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        ch = await get_room(interaction, owner_only=False)
        if not ch:
            return
        if interaction.user not in ch.members:
            await say(interaction, "❌ Bạn phải đang ở trong phòng này.")
            return
        owner_id = get_owner_id(ch)
        if any(m.id == owner_id for m in ch.members):
            await say(interaction, "❌ Chủ phòng vẫn đang ở trong phòng.")
            return
        await set_owner(ch, interaction.user)
        await say(interaction, "👑 Bạn là chủ phòng mới.")

    @discord.ui.button(label="Xoá phòng", emoji="🗑️", style=discord.ButtonStyle.danger, custom_id="vc_delete", row=1)
    async def delete(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        ch = await get_room(interaction)
        if not ch:
            return
        await say(interaction, "🗑️ Đang xoá phòng...")
        await ch.delete(reason=f"{interaction.user} xoá phòng")

    @discord.ui.select(
        cls=discord.ui.UserSelect, custom_id="vc_permit", placeholder="Cho phép thành viên vào phòng",
        min_values=1, max_values=1, row=2,
    )
    async def permit(self, interaction: discord.Interaction, select: discord.ui.UserSelect) -> None:
        ch = await get_room(interaction)
        if not ch:
            return
        target = select.values[0]
        await ch.set_permissions(target, view_channel=True, connect=True)
        await say(interaction, f"✅ Đã cho phép {target.mention} vào phòng.")

    @discord.ui.select(
        cls=discord.ui.UserSelect, custom_id="vc_kick", placeholder="Kick và chặn thành viên",
        min_values=1, max_values=1, row=3,
    )
    async def kick(self, interaction: discord.Interaction, select: discord.ui.UserSelect) -> None:
        ch = await get_room(interaction)
        if not ch:
            return
        target = select.values[0]
        if target.id == interaction.user.id:
            await say(interaction, "❌ Bạn không thể kick chính mình.")
            return
        await ch.set_permissions(target, connect=False)
        if isinstance(target, discord.Member) and target in ch.members:
            try:
                await target.move_to(None)
            except discord.HTTPException:
                pass
        await say(interaction, f"🚫 Đã kick và chặn {target.mention} vào lại phòng này.")

    @discord.ui.select(
        cls=discord.ui.UserSelect, custom_id="vc_transfer", placeholder="Chuyển quyền chủ phòng",
        min_values=1, max_values=1, row=4,
    )
    async def transfer(self, interaction: discord.Interaction, select: discord.ui.UserSelect) -> None:
        ch = await get_room(interaction)
        if not ch:
            return
        target = select.values[0]
        if target.id == interaction.user.id:
            await say(interaction, "❌ Bạn đang là chủ phòng rồi.")
            return
        if target.bot:
            await say(interaction, "❌ Không thể chuyển quyền cho bot.")
            return
        if not isinstance(target, discord.Member):
            await say(interaction, "❌ Người này không ở trong server.")
            return
        await set_owner(ch, target)
        await say(interaction, f"👑 Đã chuyển quyền chủ phòng cho {target.mention}.")


# ---------- Slash command: /voice panel ----------
voice_group = app_commands.Group(name="voice", description="Quản lý phòng voice tạm", guild_only=True)


@voice_group.command(name="panel", description="Gửi lại bảng điều khiển phòng của bạn")
async def voice_panel(interaction: discord.Interaction) -> None:
    member = interaction.user
    vc = member.voice.channel if isinstance(member, discord.Member) and member.voice else None
    if not isinstance(vc, discord.VoiceChannel) or not is_temp(vc):
        await say(interaction, "❌ Bạn phải đang ở trong một phòng voice tạm.")
        return
    if get_owner_id(vc) != member.id:
        await say(interaction, "❌ Chỉ chủ phòng mới gửi được bảng điều khiển.")
        return
    await vc.send(embed=panel_embed(), view=PanelView())
    await say(interaction, "✅ Đã gửi bảng điều khiển vào phòng của bạn.")


@client.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    print(f"⚠️ Lỗi lệnh: {error}")
    await say(interaction, "❌ Có lỗi xảy ra, thử lại sau nhé.")


# ---------- Server HTTP nhỏ (chỉ bật khi có biến PORT, ví dụ trên Render) ----------
async def start_web() -> None:
    port = os.getenv("PORT")
    if not port:
        return
    from aiohttp import web

    async def alive(_request: web.Request) -> web.Response:
        return web.Response(text="Bot is alive")

    app = web.Application()
    app.router.add_get("/", alive)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(port)).start()
    print("🌐 HTTP server đang chạy")


if __name__ == "__main__":
    client.run(TOKEN)
