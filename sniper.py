# sniper.py
import os
import re
import json
import asyncio
import datetime

# discord ではなく selfcord をインポート
import selfcord
from selfcord.ext import commands

# =========================================================
# 設定
# =========================================================
CODE_STORE = "codes.json"
TOKEN_FILE = "active_token.txt"
GIFT_REGEX = re.compile(r"discord\.gift/([A-Za-z0-9]+)")

# =========================================================
# JSON ユーティリティ
# =========================================================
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

# =========================================================
# スナイパー用セルフボット
# =========================================================
class SniperClient(commands.Bot):
    def __init__(self):
        # self_bot=True でユーザートークンとしてログイン
        super().__init__(command_prefix="!snipe!", self_bot=True)

    async def on_ready(self):
        print(f"[SNIPER] Ready as {self.user} ({self.user.id}) in {len(self.guilds)} guilds")

    async def on_message(self, message):
        # DMや自分自身のメッセージは無視
        if not message.guild or (self.user and message.author.id == self.user.id):
            return

        # メッセージ本文と埋め込み（Embed）からテキストを抽出
        text = message.content or ""
        for emb in message.embeds or []:
            if emb.url:
                text += "\n" + emb.url
            if emb.description:
                text += "\n" + emb.description
            for f in emb.fields or []:
                if f.value:
                    text += "\n" + f.value

        # ギフトコードを検索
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
                    # selfcord の utils を使用
                    "found_at": selfcord.utils.utcnow().isoformat(),
                }
                added += 1
        
        if added:
            save_json(CODE_STORE, store)
            print(f"[SNIPER] {added} 件追加 (guild {message.guild.id})")

# =========================================================
# メインループ
# =========================================================
async def main():
    current_token = None
    client = None

    print("[SNIPER] トークンファイルの監視を開始しました。")
    
    while True:
        if os.path.exists(TOKEN_FILE):
            try:
                with open(TOKEN_FILE, "r") as f:
                    file_token = f.read().strip()
            except Exception as e:
                print(f"[SNIPER] トークンファイル読み込みエラー: {e}")
                file_token = None

            # 新しいトークンが書き込まれ、かつ現在のトークンと違う場合
            if file_token and file_token != current_token:
                print(f"[SNIPER] 新しいトークンを検知しました。接続を切り替えます...")
                
                # 既存の接続があれば切断
                if client and not client.is_closed():
                    await client.close()
                
                current_token = file_token
                client = SniperClient()
                
                # バックグラウンドでクライアントを起動
                asyncio.create_task(client.start(current_token))
                
        # 5秒ごとにファイルをチェック
        await asyncio.sleep(5)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("[SNIPER] 終了します。")
