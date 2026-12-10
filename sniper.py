# sniper.py
import os
import re
import json
import asyncio
import discord
from discord.ext import commands

SNIPE_TOKEN = os.environ.get("SNIPE_TOKEN", "").strip()
CODE_STORE = "codes.json"
GIFT_REGEX = re.compile(r"discord\.gift/([A-Za-z0-9]+)")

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

class SniperClient(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix="!snipe!", self_bot=True)

    async def on_ready(self):
        print(f"[SNIPER] Ready as {self.user} ({self.user.id}) in {len(self.guilds)} guilds")

    async def on_message(self, message):
        if not message.guild or (self.user and message.author.id == self.user.id):
            return

        text = message.content or ""
        for emb in message.embeds or []:
            if emb.url: text += "\n" + emb.url
            if emb.description: text += "\n" + emb.description
            for f in emb.fields or []:
                if f.value: text += "\n" + f.value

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
            print(f"[SNIPER] {added} 件追加 (guild {message.guild.id})")

if __name__ == "__main__":
    if not SNIPE_TOKEN:
        print("[SNIPER] SNIPE_TOKEN が設定されていません。終了します。")
        exit(0)
    client = SniperClient()
    client.run(SNIPE_TOKEN)
