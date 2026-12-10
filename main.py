# main.py
import os
import json
import time
import secrets
import string
import datetime
import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

# =========================================================
# 設定
# =========================================================
ADMIN_IDS = {697399899301609515}
CODE_OWNER_ID = 697399899301609515
NOTIFY_CHANNEL_ID = 1580237529452650587
BOT_TOKEN = os.environ.get("DISCORD_BOT_TOKEN", "").strip()

CODE_STORE = "codes.json"
TOKEN_FILE = "active_token.txt"
REDEEM_URL = "https://discord.com/api/v9/entitlements/gift-codes/{code}/redeem"
USER_ME_URL = "https://discord.com/api/v9/users/@me"

SKU_NAME_MAP = {
    "978380684370378762": "Nitro Monthly",
    "978380692553465866": "Nitro Yearly",
    "1061212674538024970": "Nitro Basic Monthly",
    "1061212674538024971": "Nitro Basic Yearly",
}
DEFAULT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"

def load_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default
    return default

def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def generate_code() -> str:
    alphabet = string.ascii_uppercase + string.digits
    parts = ["".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(3)]
    return "NITRO-" + "-".join(parts)

def resolve_product_name(body: dict) -> str:
    plan = body.get("subscription_plan") or {}
    if plan.get("name"): return plan["name"]
    sku_id = body.get("sku_id") or plan.get("sku_id")
    if sku_id and str(sku_id) in SKU_NAME_MAP: return SKU_NAME_MAP[str(sku_id)]
    sku = body.get("sku") or {}
    if sku.get("name"): return sku["name"]
    return "Nitro"

# =========================================================
# Bot 初期化（ここが今回の修正ポイント！）
# =========================================================
intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)

@bot.event
async def on_ready():
    try:
        synced = await bot.tree.sync()
        print(f"[MAIN] Logged in as {bot.user} ({bot.user.id})")
        print(f"[MAIN] Synced {len(synced)} slash commands.")
    except Exception as e:
        print(f"[MAIN] Sync failed: {e}")

# =========================================================
# スラッシュコマンド
# =========================================================

@bot.tree.command(name="codegen", description="管理者専用: 引き換え用コードを発行")
@app_commands.describe(amount="発行するコード数（1〜10）", note="メモ（任意）")
async def codegen(interaction: discord.Interaction, amount: int = 1, note: str = ""):
    if interaction.user.id != CODE_OWNER_ID:
        await interaction.response.send_message("⛔ 権限がありません", ephemeral=True)
        return
    if not 1 <= amount <= 10:
        await interaction.response.send_message("⚠️ amount は 1〜10 で指定してください", ephemeral=True)
        return
    codes = load_json(CODE_STORE, {})
    issued = []
    now = discord.utils.utcnow().isoformat()
    for _ in range(amount):
        new_code = generate_code()
        while new_code in codes: new_code = generate_code()
        codes[new_code] = {"kind": "license", "status": "unused", "issued_by": interaction.user.id, "issued_at": now, "note": note, "redeemed_by": None, "redeemed_at": None, "product": None}
        issued.append(new_code)
    save_json(CODE_STORE, codes)
    lines = "\n".join(f"`{c}`" for c in issued)
    embed = discord.Embed(title="🎟️ コード発行完了", description=f"発行数: **{amount}**\nメモ: `{note or '-'}`\n\n{lines}", color=discord.Color.green())
    await interaction.response.send_message(embed=embed, ephemeral=True)

@bot.tree.command(name="codelist", description="管理者専用: 未使用の自前コード一覧")
async def codelist(interaction: discord.Interaction):
    if interaction.user.id != CODE_OWNER_ID:
        await interaction.response.send_message("⛔ 権限がありません", ephemeral=True)
        return
    codes = load_json(CODE_STORE, {})
    unused = [c for c, v in codes.items() if v.get("kind") == "license" and v.get("status") == "unused"]
    if not unused:
        await interaction.response.send_message("未使用コードはありません", ephemeral=True)
        return
    lines = "\n".join(f"`{c}`" for c in unused[:50])
    extra = "" if len(unused) <= 50 else f"\n...他 {len(unused) - 50} 件"
    await interaction.response.send_message(f"**未使用コード ({len(unused)})**\n{lines}{extra}", ephemeral=True)

@bot.tree.command(name="redeemcodeclaim", description="スナイプで貯まったコードをすぐ引き換え")
@app_commands.describe(token="自分のアカウントのトークン", amount="引き換える最大件数（省略時は全件）")
async def redeemcodeclaim(interaction: discord.Interaction, token: str, amount: int = 0):
    await interaction.response.defer(ephemeral=True, thinking=True)
    token = token.strip()
    if token.lower().startswith("bot "): token = token[4:].strip()
    
    with open(TOKEN_FILE, "w") as f: f.write(token)

    store = load_json(CODE_STORE, {})
    pool = [c for c, v in store.items() if v.get("kind") == "gift" and v.get("status") == "unused"]
    if not pool:
        await interaction.followup.send("⚠️ プールに未使用コードがありません。収集が進むのを待ってください。", ephemeral=True)
        return

    gift_codes = pool[:amount] if amount > 0 else pool
    headers = {"Authorization": token, "Content-Type": "application/json", "User-Agent": DEFAULT_UA}
    results, success_count = [], 0

    try:
        async with aiohttp.ClientSession() as session:
            username, user_id = "unknown", None
            try:
                async with session.get(USER_ME_URL, headers=headers, timeout=aiohttp.ClientTimeout(total=10)) as uresp:
                    if uresp.status == 200:
                        u = await uresp.json()
                        username, user_id = u.get("username", "unknown"), u.get("id")
                    elif uresp.status == 401:
                        await interaction.followup.send("❌ トークンが無効です", ephemeral=True)
                        return
            except Exception: pass

            for c in gift_codes:
                start = time.perf_counter()
                status, body = None, {}
                try:
                    async with session.post(REDEEM_URL.format(code=c), headers=headers, json={}, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                        status = resp.status
                        try: body = await resp.json()
                        except Exception: body = {"raw": await resp.text()}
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
                        await interaction.followup.send("❌ トークンが無効になったため中断します。", ephemeral=True)
                        return
                    else:
                        store[c].update({"status": "failed", "last_status": status})
                    save_json(CODE_STORE, store)
    except Exception as e:
        await interaction.followup.send(f"⚠️ エラー: `{e}`", ephemeral=True)
        return

    summary_lines = []
    for i, (c, status, body, elapsed, product_name) in enumerate(results, start=1):
        if status == 200: summary_lines.append(f"{i}. ✅ `{c[:6]}...` → `{product_name}` ({elapsed:.2f}s)")
        elif status == 404: summary_lines.append(f"{i}. ❌ `{c[:6]}...` → 無効/期限切れ")
        elif status == 429: summary_lines.append(f"{i}. ⏳ `{c[:6]}...` → レート制限 ({body.get('retry_after', '?')}s)")
        elif status == 401: summary_lines.append(f"{i}. ❌ `{c[:6]}...` → トークン無効")
        else: summary_lines.append(f"{i}. ⚠️ `{c[:6]}...` → HTTP {status}")

    await interaction.followup.send(f"**アカウント:** `{username}`" + (f" (`{user_id}`)" if user_id else "") + f"\n**試行:** {len(results)} 件 / **成功:** {success_count} 件\n\n" + "\n".join(summary_lines), ephemeral=True)

    if success_count > 0:
        channel = bot.get_channel(NOTIFY_CHANNEL_ID) or await bot.fetch_channel(NOTIFY_CHANNEL_ID)
        mention = f"<@{user_id}>" if user_id else f"@{username}"
        if channel:
            for c, status, body, elapsed, product_name in results:
                if status != 200: continue
                try: await channel.send(f"Successfully claimed `{product_name}` in `{elapsed:.2f}s` for {mention}")
                except Exception as e: await interaction.followup.send(f"⚠️ 通知送信失敗: `{e}`", ephemeral=True)

@bot.tree.command(name="redeemcodenitro", description="Nitroが当たるまでスナイプコードを引き換え続ける")
@app_commands.describe(token="自分のアカウントのトークン", timeout="待機する最大秒数（省略時は1800秒）")
async def redeemcodenitro(interaction: discord.Interaction, token: str, timeout: int = 1800):
    await interaction.response.defer(ephemeral=True, thinking=True)
    token = token.strip()
    if token.lower().startswith("bot "): token = token[4:].strip()
    
    with open(TOKEN_FILE, "w") as f: f.write(token)

    headers = {"Authorization": token, "Content-Type": "application/json", "User-Agent": DEFAULT_UA}
    username, user_id = "unknown", None
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(USER_ME_URL, headers=headers, timeout=aiohttp.ClientTimeout(total=10)) as uresp:
                if uresp.status == 200:
                    u = await uresp.json()
                    username, user_id = u.get("username", "unknown"), u.get("id")
                elif uresp.status == 401:
                    await interaction.followup.send("❌ トークンが無効です", ephemeral=True)
                    return
    except Exception as e:
        await interaction.followup.send(f"⚠️ ユーザー情報取得失敗: `{e}`", ephemeral=True)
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
                if time.perf_counter() >= deadline: break
                tried.add(c)
                t0 = time.perf_counter()
                status, body = None, {}
                try:
                    async with session.post(REDEEM_URL.format(code=c), headers=headers, json={}, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                        status = resp.status
                        try: body = await resp.json()
                        except Exception: body = {"raw": await resp.text()}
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
                        elif status == 404: store[c]["status"] = "invalid"
                        else: store[c]["status"] = "failed"
                        store[c]["last_status"] = status
                        save_json(CODE_STORE, store)

    total_elapsed = time.perf_counter() - start_time

    if success:
        await interaction.followup.send(f"🎉 **成功**\n**アカウント:** `{username}`\n**商品:** `{claimed_product}`\n**処理時間:** `{claimed_elapsed:.2f}s`\n**総待機:** `{total_elapsed:.2f}s`", ephemeral=True)
        channel = bot.get_channel(NOTIFY_CHANNEL_ID) or await bot.fetch_channel(NOTIFY_CHANNEL_ID)
        if channel:
            try: await channel.send(f"Successfully claimed `{claimed_product}` in `{claimed_elapsed:.2f}s` for {mention}")
            except Exception as e: await interaction.followup.send(f"⚠️ 通知送信失敗: `{e}`", ephemeral=True)
    else:
        await interaction.followup.send(f"⏳ **タイムアウト**\n**アカウント:** `{username}`\n**試行:** {len(tried)} 件\n**待機時間:** `{total_elapsed:.2f}s`\n\n当たりコードが流れませんでした。", ephemeral=True)

@bot.tree.command(name="待機列", description="スナイプで貯まった未使用コードの待機列を表示")
@app_commands.describe(show_full="コード全体を表示する（管理者のみ）", limit="表示する最大件数（省略時20件）")
async def queue_cmd(interaction: discord.Interaction, show_full: bool = False, limit: int = 20):
    await interaction.response.defer(thinking=True)
    if show_full and interaction.user.id not in ADMIN_IDS:
        await interaction.followup.send("⚠️ `show_full` は管理者のみ使用できます。", ephemeral=True)
        return
    store = load_json(CODE_STORE, {})
    pool = [(c, v) for c, v in store.items() if v.get("kind") == "gift" and v.get("status") == "unused"]
    if not pool:
        embed = discord.Embed(title="📭 待機列", description="現在、未使用のギフトコードはありません。\nスナイプでコードが集まるのを待ってください。", color=discord.Color.orange())
        await interaction.followup.send(embed=embed)
        return
    pool.sort(key=lambda kv: kv[1].get("found_at", ""))
    total = len(pool)
    limit = max(1, min(limit, 50))
    shown = pool[:limit]
    lines = []
    for i, (c, v) in enumerate(shown, start=1):
        display_code = c if show_full else (f"{c[:6]}...{c[-2:]}" if len(c) > 8 else f"{c[:6]}...")
        found = v.get("found_at", "-")
        if isinstance(found, str) and "T" in found: found = found.replace("T", " ")[:19]
        lines.append(f"`{i:>2}.` `{display_code}` — {v.get('source', '-')} @ {found}")
    embed = discord.Embed(title="🎁 待機列（未使用ギフトコード）", description="\n".join(lines), color=discord.Color.blurple())
    embed.set_footer(text=f"合計 {total} 件中 {len(shown)} 件表示" + ("" if show_full else " ／ コードはマスク表示"))
    await interaction.followup.send(embed=embed)

if __name__ == "__main__":
    if not BOT_TOKEN: raise SystemExit("環境変数 DISCORD_BOT_TOKEN が設定されていません")
    bot.run(BOT_TOKEN)
