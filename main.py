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
# 共通のスナイプ処理（手に入るまで永遠にループ）
# =========================================================
async def snipe_process(interaction: discord.Interaction, token: str, only_nitro: bool):
    headers = {"Authorization": token, "Content-Type": "application/json", "User-Agent": DEFAULT_UA}
    username, user_id = "unknown", None
    
    # ユーザー情報の確認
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
    tried, success = set(), False
    claimed_product, claimed_elapsed = None, None

    async with aiohttp.ClientSession() as session:
        while True: # 無限ループ
            store = load_json(CODE_STORE, {})
            candidates = [c for c, v in store.items() if v.get("kind") == "gift" and v.get("status") == "unused" and c not in tried]
            
            if not candidates:
                await discord.utils.sleep_until(discord.utils.utcnow() + datetime.timedelta(seconds=3))
                continue

            for c in candidates:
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
                    
                    # Nitro限定モードの場合、Nitro以外ならスキップ
                    if only_nitro and "Nitro" not in product_name:
                        store = load_json(CODE_STORE, {})
                        if c in store:
                            store[c].update({"status": "used", "redeemed_by": username, "redeemed_at": discord.utils.utcnow().isoformat(), "product": product_name})
                            save_json(CODE_STORE, store)
                        continue

                    # 条件達成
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

            if success:
                break # ループを抜ける

    total_elapsed = time.perf_counter() - start_time

    if success:
        await interaction.followup.send(f"🎉 **成功**\n**アカウント:** `{username}`\n**商品:** `{claimed_product}`\n**処理時間:** `{claimed_elapsed:.2f}s`\n**総待機:** `{total_elapsed:.2f}s`", ephemeral=True)
        channel = bot.get_channel(NOTIFY_CHANNEL_ID)
        if channel:
            try: await channel.send(f"Successfully claimed `{claimed_product}` in `{claimed_elapsed:.2f}s` for {mention}")
            except Exception: pass


# =========================================================
# Bot 初期化
# =========================================================
intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)

@bot.event
async def on_ready():
    print(f"[MAIN] Logged in as {bot.user} ({bot.user.id})")
    try:
        synced = await bot.tree.sync()
        print(f"[MAIN] Synced {len(synced)} slash commands globally:")
        for cmd in synced:
            print(f"  - /{cmd.name}: {cmd.description}")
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

@bot.tree.command(name="redeemcodeclaim", description="コードを待機列に追加し、何かが当たるまで永遠にスナイプする")
@app_commands.describe(
    token="自分のアカウントのトークン（本人のみ表示）",
    code="引き換えたいギフトコード（必須）"
)
async def redeemcodeclaim(interaction: discord.Interaction, token: str, code: str):
    await interaction.response.defer(ephemeral=True, thinking=True)
    
    token = token.strip()
    if token.lower().startswith("bot "): token = token[4:].strip()
    
    with open(TOKEN_FILE, "w") as f: f.write(token)

    c = code.strip().replace("discord.gift/", "").replace("https://", "").strip("/")
    if not c:
        await interaction.followup.send("⚠️ 有効なギフトコードを入力してください。", ephemeral=True)
        return

    store = load_json(CODE_STORE, {})
    if c not in store:
        store[c] = {
            "kind": "gift", 
            "status": "unused", 
            "source": f"manual_by:{interaction.user.id}", 
            "found_at": discord.utils.utcnow().isoformat()
        }
        save_json(CODE_STORE, store)
        await interaction.followup.send(f"✅ スナイプを開始しました（何でもOKモード）。\nコード `{c[:6]}...` を待機列に追加しました。", ephemeral=True)
    else:
        await interaction.followup.send(f"✅ スナイプを開始しました（何でもOKモード）。\nコード `{c[:6]}...` は既に待機列に存在します。", ephemeral=True)

    await snipe_process(interaction, token, only_nitro=False)

@bot.tree.command(name="redeemcodenitro", description="コードを待機列に追加し、Nitroが当たるまで永遠にスナイプする")
@app_commands.describe(
    token="自分のアカウントのトークン（本人のみ表示）",
    code="引き換えたいギフトコード（必須）"
)
async def redeemcodenitro(interaction: discord.Interaction, token: str, code: str):
    await interaction.response.defer(ephemeral=True, thinking=True)
    
    token = token.strip()
    if token.lower().startswith("bot "): token = token[4:].strip()
    
    with open(TOKEN_FILE, "w") as f: f.write(token)

    c = code.strip().replace("discord.gift/", "").replace("https://", "").strip("/")
    if not c:
        await interaction.followup.send("⚠️ 有効なギフトコードを入力してください。", ephemeral=True)
        return

    store = load_json(CODE_STORE, {})
    if c not in store:
        store[c] = {
            "kind": "gift", 
            "status": "unused", 
            "source": f"manual_by:{interaction.user.id}", 
            "found_at": discord.utils.utcnow().isoformat()
        }
        save_json(CODE_STORE, store)
        await interaction.followup.send(f"✅ スナイプを開始しました（Nitro限定モード）。\nコード `{c[:6]}...` を待機列に追加しました。", ephemeral=True)
    else:
        await interaction.followup.send(f"✅ スナイプを開始しました（Nitro限定モード）。\nコード `{c[:6]}...` は既に待機列に存在します。", ephemeral=True)

    await snipe_process(interaction, token, only_nitro=True)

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
