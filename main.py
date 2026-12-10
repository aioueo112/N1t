# bot.py
import os
import json
import time
import asyncio
import datetime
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

CODE_STORE = "codes.json"
REDEEM_URL = "https://discord.com/api/v9/entitlements/gift-codes/{code}/redeem"
USER_ME_URL = "https://discord.com/api/v9/users/@me"
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)

SKU_NAME_MAP = {
    "978380684370378762": "Nitro Monthly",
    "978380692553465866": "Nitro Yearly",
    "1061212674538024970": "Nitro Basic Monthly",
    "1061212674538024971": "Nitro Basic Yearly",
}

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

def resolve_product_name(body):
    plan = body.get("subscription_plan") or {}
    if plan.get("name"): return plan["name"]
    sku_id = body.get("sku_id") or plan.get("sku_id")
    if sku_id and str(sku_id) in SKU_NAME_MAP: return SKU_NAME_MAP[str(sku_id)]
    sku = body.get("sku") or {}
    if sku.get("name"): return sku["name"]
    return "Nitro"

# =========================================================
# Bot 初期化（Intentsなし）
# =========================================================
bot = commands.Bot(command_prefix="!")

@bot.event
async def on_ready():
    print(f"[BOT] Logged in as {bot.user} ({bot.user.id})")

# =========================================================
# コマンド定義
# =========================================================
@bot.command(name="codegen")
async def codegen(ctx: commands.Context, amount: int = 1):
    if ctx.author.id != CODE_OWNER_ID:
        await ctx.send("⛔ 権限がありません")
        return
    # コード生成処理（省略）
    await ctx.send(f"🎟️ {amount} 個のコードを発行しました（実装省略）")

@bot.command(name="redeemcodeclaim")
async def redeemcodeclaim(ctx: commands.Context, token: str, amount: int = 0):
    token = token.strip()
    if token.lower().startswith("bot "):
        token = token[4:].strip()

    status_msg = await ctx.send("⏳ 処理中...")
    store = load_json(CODE_STORE, {})
    pool = [c for c, v in store.items() if v.get("kind") == "gift" and v.get("status") == "unused"]
    
    if not pool:
        await status_msg.edit(content="⚠️ プールに未使用コードがありません。")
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

    await status_msg.edit(content=f"✅ 試行: {len(results)} 件 / 成功: {success_count} 件")
    # 通知処理（省略）

@bot.command(name="待機列")
async def queue_cmd_prefix(ctx: commands.Context):
    store = load_json(CODE_STORE, {})
    pool = [(c, v) for c, v in store.items() if v.get("kind") == "gift" and v.get("status") == "unused"]
    if not pool:
        embed = discord.Embed(title="📭 待機列", description="現在、未使用のギフトコードはありません。", color=discord.Color.orange())
        await ctx.send(embed=embed)
        return
    
    # 表示処理（省略）
    embed = discord.Embed(title="🎁 待機列", description=f"{len(pool)} 件のコードがあります。")
    await ctx.send(embed=embed)

if __name__ == "__main__":
    if not BOT_TOKEN:
        raise SystemExit("環境変数 DISCORD_BOT_TOKEN が設定されていません")
    bot.run(BOT_TOKEN)
