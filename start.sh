#!/bin/bash

# ダミーHTTPサーバーを起動 (Renderのヘルスチェック用)
python -m http.server $PORT &
HTTP_PID=$!

# スナイパーをバックグラウンドで起動
python sniper.py &
SNIPER_PID=$!

# メインBotをフォアグラウンドで起動
python main.py

# 終了時にプロセスをクリーンアップ
kill $HTTP_PID $SNIPER_PID
