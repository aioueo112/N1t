# main.py
import os
import re
import json
import time
import threading
import urllib.request
import secrets
import string
import datetime
import asyncio
from http.server import BaseHTTPRequestHandler, HTTPServer

import aiohttp
import discord
from discord.ext import commands

# =========================================================
# 設定
# =========================================================
ADMIN_IDS = {697399899301609515}
CODE_OWNER_ID = 697399899301609515
NOTIFY_CHANNEL_ID = 1580237529452650587

BOT_TOKEN = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
SNIPE_TOKEN = os.environ.get("SNIPE_TOKEN", "").strip()
MAX_ACTIVE_SELFBOTS = 3

CODE_STORE = "codes.json"
REDEEM_URL = "https://discord.com/api/v9/entitlements/gift-codes/{code}/redeem"
USER_ME_URL = "https://discord.com/api/v9/users/@me"

SKU_NAME_MAP = {
    "978380684370378762": "Nitro Monthly",
    "978380692553465866": "Nitro Yearly",
    "1061212674538024970": "Nitro Basic Monthly",
    "1061212674538024971": "Nitro Basic Yearly",
}

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)

GIFT_REGEX = re.compile(r"discord\.gift/([A-Za-z0-9]+)")
SELF_PING_INTERVAL_SEC = 12 * 60

# =========================================================
# JSON ユーティリティ
# =========================================================
def load_json(path: str, default):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default
    return default

def save_json(path: str, data) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def generate_code() -> str:
    alphabet = string.ascii_uppercase + string.digits
    parts = ["".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(3)]
    return "NITRO-" + "-".join(parts)

def resolve_product_name(body: dict) -> str:
    plan = body.get("subscription_plan") or {}
    if plan.get("name"):
        return plan["name"]
    sku_id = body.get("sku_id") or plan.get("sku_id")
    if sku_id and str(sku_id) in SKU_NAME_MAP:
        return SKU_NAME_MAP[str(sku_id)]
    sku = body.get("sku") or {}
    if sku.get("name"):
        return sku["name"]
    return "Nitro"

# =========================================================
# Render用ヘルスサーバー + 自己Ping
# =========================================================
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK - Discord bot is running")
    def log_message(self, format, *args):
        pass

def start_health_server():
    port = int(os.environ.get("PORT", 8080))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"[HTTP] Health server listening on 0.0.0.0:{port}")

def start_self_ping():
    url = os.environ.get("RENDER_EXTERNAL_URL")
    if not url:
        print("[PING] RENDER_EXTERNAL_URL 未設定のため自己Ping無効")
        return
    def ping_loop():
        time.sleep(60)
        while True:
            try:
                req = urllib.request.Request(url, method="GET")
                with urllib.request.urlopen(req, timeout=10) as resp:
                    print(f"[PING] {url} -> {resp.status}")
            except Exception as e:
                print(f"[PING] 失敗: {e}")
            time.sleep(SELF_PING_INTERVAL_SEC)
    threading.Thread(target=ping_loop, daemon=True).start()
    print(f"[PING] 自己Ping起動 (URL: {url}, 間隔: {SELF_PING_INTERVAL_SEC // 60}分)")

# =========================================================
# Bot 初期化（Intentsなし）
# =========================================================
bot = commands.Bot(command_prefix="!")

# =========================================================
# 動的セルフボット管理（Intentsなし）
# =========================================================
class SnipeSelfBot(commands.Bot):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.add_listener(self.on_ready_snipe, "on_ready")
        self.add_listener(self.on_message_snipe, "on_message")

    async def on_ready_snipe(self):
        print(f"[SNIPE] Selfbot ready: {self.user} ({self.user.id}) in {len(self.guilds)} guilds")

    async def on_message_snipe(self, message: discord.Message):
        if not message.guild:
            return
        if self.user and message.author.id == self.user.id:
            return

        text = message.content or ""
        for emb in message.embeds or []:
            if emb.url:
                text += "\n" + emb.url
            if emb.description:
                text += "\n" + emb.description
            for f in emb.fields or []:
                if f.value:
                    text += "\n" + f.value

        matches = GIFT_REGEX.findall(text)
        if not matches:
            return

        store = load_json(CODE_STORE, {})
        added = 0
        for c in matches:
            if c not in store:
                store[c] = {
                    "kind": "gift",
                    "status": "unused",
                    "source": f"guild:{message.guild.id}/channel:{message.channel.id}",
                    "found_at": discord.utils.utcnow().isoformat(),
                }
                added += 1
        if added:
            save_json(CODE_STORE, store)
            print(f"[SNIPE] {added} 件追加 (guild {message.guild.id} / channel {message.channel.id})")

active_selfbots: dict[str, SnipeSelfBot] = {}
selfbot_lock = asyncio.Lock()

async def ensure_selfbot(token: str) -> tuple[SnipeSelfBot | None, str]:
    async with selfbot_lock:
        existing = active_selfbots.get(token)
        if existing and not existing.is_closed():
            return existing, "既存の接続を再利用します"

        alive = [t for t, c in active_selfbots.items() if not c.is_closed()]
        if len(alive) >= MAX_ACTIVE_SELFBOTS:
            return None, f"⚠️ 同時起動上限（{MAX_ACTIVE_SELFBOTS}）に達しています。`!stopsnipe` で停止してください。"

        client = SnipeSelfBot(
            command_prefix="!snipe-impossible-prefix!",
            self_bot=True,
        )
        active_selfbots[token] = client

        async def runner():
            try:
                await client.start(token)
            except Exception as e:
                print(f"[SNIPE] Selfbot起動失敗: {e}")
                active_selfbots.pop(token, None)

        asyncio.create_task(runner())
        return client, "新しい接続を開始しました（バックグラウンドで起動中）"

# =========================================================
# !codegen
# =========================================================
@bot.command(name="codegen")
async def codegen(ctx: commands.Context, amount: int = 1, *, note: str = ""):
    if ctx.author.id != CODE_OWNER_ID:
        await ctx.send("⛔ 権限がありません")
        return
    if not 1 <= amount <= 10:
        await ctx.send("⚠️ amount は 1〜10 で指定してください")
        return

    codes = load_json(CODE_STORE, {})
    issued = []
    now = discord.utils.utcnow().isoformat()
    for _ in range(amount):
        new_code = generate_code()
        while new_code in codes:
            new_code = generate_code()
        codes[new_code] = {
            "kind": "license", "status": "unused",
            "issued_by": ctx.author.id, "issued_at": now,
            "note": note, "redeemed_by": None, "redeemed_at": None, "product": None,
        }
        issued.append(new_code)
    save_json(CODE_STORE, codes)

    lines = "\n".join(f"`{c}`" for c in issued)
    embed = discord.Embed(
        title="🎟️ コード発行完了",
        description=f"発行数: **{amount}**\nメモ: `{note or '-'}`\n\n{lines}",
        color=discord.Color.green(),
    )
    await ctx.send(embed=embed)

# =========================================================
# !redeemcodeclaim TOKEN [AMOUNT]
# =========================================================
@bot.command(name="redeemcodeclaim")
async def redeemcodeclaim(ctx: commands.Context, token: str, amount: int = 0):
    token = token.strip()
    if token.lower().startswith("bot "):
        token = token[4:].strip()

    status_msg = await ctx.send("⏳ 処理中...")

    client, msg = await ensure_selfbot(token)

    store = load_json(CODE_STORE, {})
    pool = [c for c, v in store.items() if v.get("kind") == "gift" and v.get("status") == "unused"]
    if not pool:
        await status_msg.edit(content=f"**セルフボット:** {msg}\n⚠️ プールに未使用コードがありません。収集が進むのを待ってください。")
        return

    gift_codes = pool[:amount] if amount > 0 else pool

    headers = {"Authorization": token, "Content-Type": "application/json", "User-Agent": DEFAULT_UA}
    results = []
    success_count = 0

    try:
        async with aiohttp.ClientSession() as session:
            username, user_id = "unknown", None
            try:
                async with session.get(USER_ME_URL, headers=headers, timeout=aiohttp.ClientTimeout(total=10)) as uresp:
                    if uresp.status == 200:
                        u = await uresp.json()
                        username, user_id = u.get("username", "unknown"), u.get("id")
                    elif uresp.status == 401:
                        await status_msg.edit(content="❌ トークンが無効です")
                        return
            except Exception:
                pass

            for c in gift_codes:
                start = time.perf_counter()
                status, body = None, {}
                try:
                    async with session.post(REDEEM_URL.format(code=c), headers=headers, json={}, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                        status = resp.status
                        try:
                            body = await resp.json()
                        except Exception:
                            body = {"raw": await resp.text()}
                except Exception as e:
                    body, status = {"error": str(e)}, -1

                elapsed = time.perf_counter() - start
                product_name = resolve_product_name(body) if status == 200 else None
                results.append((c, status, body, elapsed, product_name))

                store = load_json(CODE_STORE, {})
                if c in store:
                    if status == 200:
                        store[c].update({"status": "used", "redeemed_by": username, "redeemed_at": discord.utils.utcnow().isoformat(), "product": product_name})
                        success_count += 1
                    elif status == 429:
                        wait = float(body.get("retry_after", 1.0))
                        await discord.utils.sleep_until(discord.utils.utcnow() + datetime.timedelta(seconds=wait))
                    elif status == 404:
                        store[c]["status"] = "invalid"
                    elif status == 401:
                        store[c].update({"status": "failed", "last_status": status})
                        save_json(CODE_STORE, store)
                        await status_msg.edit(content="❌ トークンが無効になったため中断します。")
                        return
                    else:
                        store[c].update({"status": "failed", "last_status": status})
                    save_json(CODE_STORE, store)

    except Exception as e:
        await status_msg.edit(content=f"⚠️ エラー: `{e}`")
        return

    summary_lines = []
    for i, (c, status, body, elapsed, product_name) in enumerate(results, start=1):
        if status == 200:
            summary_lines.append(f"{i}. ✅ `{c[:6]}...` → `{product_name}` ({elapsed:.2f}s)")
        elif status == 404:
            summary_lines.append(f"{i}. ❌ `{c[:6]}...` → 無効/期限切れ")
        elif status == 429:
            summary_lines.append(f"{i}. ⏳ `{c[:6]}...` → レート制限 ({body.get('retry_after', '?')}s)")
        elif status == 401:
            summary_lines.append(f"{i}. ❌ `{c[:6]}...` → トークン無効")
        else:
            summary_lines.append(f"{i}. ⚠️ `{c[:6]}...` → HTTP {status}")

    await status_msg.edit(content=(
        f"**セルフボット:** {msg}\n"
        f"**アカウント:** `{username}`" + (f" (`{user_id}`)" if user_id else "")
        + f"\n**試行:** {len(results)} 件 / **成功:** {success_count} 件\n\n" + "\n".join(summary_lines)
    ))

    if success_count > 0:
        channel = bot.get_channel(NOTIFY_CHANNEL_ID) or await bot.fetch_channel(NOTIFY_CHANNEL_ID)
        mention = f"<@{user_id}>" if user_id else f"@{username}"
        if channel:
            for c, status, body, elapsed, product_name in results:
                if status != 200:
                    continue
                try:
                    await channel.send(f"Successfully claimed `{product_name}` in `{elapsed:.2f}s` for {mention}")
                except Exception as e:
                    await ctx.send(f"⚠️ 通知送信失敗: `{e}`")

# =========================================================
# !redeemcodenitro TOKEN [TIMEOUT]
# =========================================================
@bot.command(name="redeemcodenitro")
async def redeemcodenitro(ctx: commands.Context, token: str, timeout: int = 1800):
    token = token.strip()
    if token.lower().startswith("bot "):
        token = token[4:].strip()

    status_msg = await ctx.send("⏳ 処理中...")

    headers = {"Authorization": token, "Content-Type": "application/json", "User-Agent": DEFAULT_UA}

    username, user_id = "unknown", None
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(USER_ME_URL, headers=headers, timeout=aiohttp.ClientTimeout(total=10)) as uresp:
                if uresp.status == 200:
                    u = await uresp.json()
                    username, user_id = u.get("username", "unknown"), u.get("id")
                elif uresp.status == 401:
                    await status_msg.edit(content="❌ トークンが無効です")
                    return
    except Exception as e:
        await status_msg.edit(content=f"⚠️ ユーザー情報取得失敗: `{e}`")
        return

    mention = f"<@{user_id}>" if user_id else f"@{username}"
    start_time = time.perf_counter()
    deadline = start_time + timeout
    tried, success = set(), False
    claimed_product, claimed_elapsed = None, None

    async with aiohttp.ClientSession() as session:
        while time.perf_counter() < deadline and not success:
            store = load_json(CODE_STORE, {})
            candidates = [c for c, v in store.items() if v.get("kind") == "gift" and v.get("status") == "unused" and c not in tried]
            if not candidates:
                await discord.utils.sleep_until(discord.utils.utcnow() + datetime.timedelta(seconds=3))
                continue

            for c in candidates:
                if time.perf_counter() >= deadline:
                    break
                tried.add(c)
                t0 = time.perf_counter()
                status, body = None, {}
                try:
                    async with session.post(REDEEM_URL.format(code=c), headers=headers, json={}, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                        status = resp.status
                        try:
                            body = await resp.json()
                        except Exception:
                            body = {"raw": await resp.text()}
                except Exception as e:
                    body, status = {"error": str(e)}, -1
                elapsed = time.perf_counter() - t0

                if status == 200:
                    product_name = resolve_product_name(body)
                    claimed_product, claimed_elapsed = product_name, elapsed
                    store = load_json(CODE_STORE, {})
                    if c in store:
                        store[c].update({"status": "used", "redeemed_by": username, "redeemed_at": discord.utils.utcnow().isoformat(), "product": product_name})
                        save_json(CODE_STORE, store)
                    success = True
                    break
                else:
                    store = load_json(CODE_STORE, {})
                    if c in store:
                        if status == 429:
                            wait = float(body.get("retry_after", 1.0))
                            await discord.utils.sleep_until(discord.utils.utcnow() + datetime.timedelta(seconds=wait))
                            tried.discard(c)
                            continue
                        elif status == 404:
                            store[c]["status"] = "invalid"
                        else:
                            store[c]["status"] = "failed"
                        store[c]["last_status"] = status
                        save_json(CODE_STORE, store)

    total_elapsed = time.perf_counter() - start_time

    if success:
        await status_msg.edit(content=(
            f"🎉 **成功**\n**アカウント:** `{username}`\n**商品:** `{claimed_product}`\n"
            f"**処理時間:** `{claimed_elapsed:.2f}s`\n**総待機:** `{total_elapsed:.2f}s`"
        ))
        channel = bot.get_channel(NOTIFY_CHANNEL_ID) or await bot.fetch_channel(NOTIFY_CHANNEL_ID)
        if channel:
            try:
                await channel.send(f"Successfully claimed `{claimed_product}` in `{claimed_elapsed:.2f}s` for {mention}")
            except Exception as e:
                await ctx.send(f"⚠️ 通知送信失敗: `{e}`")
    else:
        await status_msg.edit(content=(
            f"⏳ **タイムアウト**\n**アカウント:** `{username}`\n**試行:** {len(tried)} 件\n"
            f"**待機時間:** `{total_elapsed:.2f}s`\n\n当たりコードが流れませんでした。"
        ))

# =========================================================
# !stopsnipe TOKEN
# =========================================================
@bot.command(name="stopsnipe")
async def stopsnipe(ctx: commands.Context, token: str):
    if ctx.author.id not in ADMIN_IDS:
        await ctx.send("⛔ 権限がありません")
        return

    token = token.strip()
    if token.lower().startswith("bot "):
        token = token[4:].strip()

    async with selfbot_lock:
        client = active_selfbots.get(token)
        if not client:
            await ctx.send("⚠️ 該当トークンのセルフボットは稼働していません。")
            return
        try:
            await client.close()
        except Exception as e:
            await ctx.send(f"⚠️ 停止中にエラー: `{e}`")
            return
        active_selfbots.pop(token, None)
    await ctx.send("✅ セルフボットを停止しました。")

# =========================================================
# !sniplist
# =========================================================
@bot.command(name="sniplist")
async def sniplist(ctx: commands.Context):
    if ctx.author.id not in ADMIN_IDS:
        await ctx.send("⛔ 権限がありません")
        return

    if not active_selfbots:
        await ctx.send("稼働中のセルフボットはありません。")
        return

    lines = []
    for i, (token, client) in enumerate(active_selfbots.items(), start=1):
        suffix = token[-4:]
        if client.is_closed():
            lines.append(f"{i}. `...{suffix}` — 停止済み")
        elif client.user:
            lines.append(f"{i}. `...{suffix}` — {client.user} ({client.user.id}) / {len(client.guilds)} guilds")
        else:
            lines.append(f"{i}. `...{suffix}` — 起動中（未接続）")
    await ctx.send("**稼働中セルフボット**\n" + "\n".join(lines))

# =========================================================
# !codelist
# =========================================================
@bot.command(name="codelist")
async def codelist(ctx: commands.Context):
    if ctx.author.id != CODE_OWNER_ID:
        await ctx.send("⛔ 権限がありません")
        return
    codes = load_json(CODE_STORE, {})
    unused = [c for c, v in codes.items() if v.get("kind") == "license" and v.get("status") == "unused"]
    if not unused:
        await ctx.send("未使用コードはありません")
        return
    lines = "\n".join(f"`{c}`" for c in unused[:50])
    extra = "" if len(unused) <= 50 else f"\n...他 {len(unused) - 50} 件"
    await ctx.send(f"**未使用コード ({len(unused)})**\n{lines}{extra}")

# =========================================================
# !待機列  (誰でも見える埋め込みメッセージ)
# =========================================================
@bot.command(name="待機列")
async def queue_cmd_prefix(ctx: commands.Context):
    store = load_json(CODE_STORE, {})
    pool = [
        (c, v) for c, v in store.items()
        if v.get("kind") == "gift" and v.get("status") == "unused"
    ]

    if not pool:
        embed = discord.Embed(
            title="📭 待機列",
            description="現在、未使用のギフトコードはありません。\nスナイプでコードが集まるのを待ってください。",
            color=discord.Color.orange(),
        )
        await ctx.send(embed=embed)
        return

    pool.sort(key=lambda kv: kv[1].get("found_at", ""))
    total = len(pool)
    limit = 20
    shown = pool[:limit]

    lines = []
    for i, (c, v) in enumerate(shown, start=1):
        display_code = f"{c[:6]}...{c[-2:]}" if len(c) > 8 else f"{c[:6]}..."
        found = v.get("found_at", "-")
        if isinstance(found, str) and "T" in found:
            found = found.replace("T", " ")[:19]
        lines.append(f"`{i:>2}.` `{display_code}` — {v.get('source', '-')} @ {found}")

    embed = discord.Embed(
        title="🎁 待機列（未使用ギフトコード）",
        description="\n".join(lines),
        color=discord.Color.blurple(),
    )
    embed.set_footer(
        text=f"合計 {total} 件中 {len(shown)} 件表示 ／ コードはマスク表示"
    )
    await ctx.send(embed=embed)

# =========================================================
# 起動
# =========================================================
@bot.event
async def on_ready():
    print(f"[OK] Logged in as {bot.user} ({bot.user.id})")

async def main():
    start_health_server()
    start_self_ping()

    if not BOT_TOKEN:
        raise SystemExit("環境変数 DISCORD_BOT_TOKEN が設定されていません")

    # 固定トークンがあれば起動時に1つ接続
    if SNIPE_TOKEN:
        client, msg = await ensure_selfbot(SNIPE_TOKEN)
        print(f"[SNIPE] 固定トークン: {msg}")

    # discord.py-self では bot.run() や bot.start() でBotトークンを渡すと
    # ユーザーログインとして処理されて401になるため、
    # 内部的な HTTP クライアントを直接叩いて Bot ログインを偽装します。
    # ※ 本来は discord.py (通常版) を使うべきですが、selfbotと共存させるための苦肉の策です。
    
    # discord.py-self は Bot ログインを想定していないため、
    # 通常の discord.Client.login() の代わりに、内部で "Bot " プレフィックスを付与して
    # REST API にアクセスする形に強制します。
    
    # 一番安全なのは、Bot専用の処理を discord.py-self の外に出すことですが、
    # コード1つで完結させるため、以下のように login をモンキーパッチします。
    
    original_static_login = discord.http.HTTPClient.static_login
    
    async def custom_static_login(self, token, **kwargs):
        # Discordの仕様に合わせ、Botトークンには "Bot " を付与する
        if not token.startswith("Bot "):
            token = f"Bot {token}"
        # 内部の認証処理に渡す
        return await original_static_login(self, token, **kwargs)

    discord.http.HTTPClient.static_login = custom_static_login

    try:
        await bot.start(BOT_TOKEN)
    except Exception as e:
        print(f"[ERR] Bot起動エラー: {e}")

if __name__ == "__main__":
    asyncio.run(main())
