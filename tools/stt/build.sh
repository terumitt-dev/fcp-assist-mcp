#!/bin/sh
# 音声認識の補助コマンドを作る。使い方: tools/stt/build.sh [出力先 (既定 ./fcp-stt)]
set -eu
here=$(cd "$(dirname "$0")" && pwd)
out=${1:-./fcp-stt}
swiftc -O -parse-as-library "$here/stt.swift" -o "$out"
echo "作りました: $out"
echo "使うには、環境変数 FCP_SPEECH_BIN にこのファイルのフルパスを設定してください。"
