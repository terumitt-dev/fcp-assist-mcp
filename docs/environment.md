# 開発環境の記録 (P0)

要件定義 第8節 P0「Python、ffmpeg、FCP のバージョンを確認し、一覧にまとめる」の成果物。

確認日: 2026-12-09

## バージョン一覧

| 項目 | バージョン | 備考 |
|---|---|---|
| macOS | 27.2.1 (arm64) | 動作保証は Mac のみ |
| Python | 3.15.2 (Homebrew) | 要件は 3.10 以上。下の「Python のバージョン」を参照 |
| uv | 0.13.13 | `brew install uv` |
| ffmpeg | 9.1 | `brew install ffmpeg` (ffprobe も同梱) |
| Final Cut Pro | 13.0 (build 460023) | アプリ名は `Final Cut Pro Creator Studio.app` |
| git | 2.56.1 | |

## Final Cut Pro について

- Bundle ID は `com.apple.FinalCutApp`。アプリ名は環境によって異なる (今回は `Final Cut Pro Creator Studio.app`) ため、`push_to_fcp` (P6) ではアプリ名を決め打ちせず、Bundle ID で指定する。
- FCP 13.0 は FCPXML v1.0 〜 v1.15 の DTD を内蔵している (アプリ内の `Interchange.framework` の Resources)。
  - 書き出す FCPXML の検証 (FCP で開く前の形式チェック) に使える。
  - DTD は Apple のファイルなので、この repo にはコピーしない。検証時にローカルのパスを参照する。
- FCPXML のバージョンで構造が変わるため、実際に FCP から書き出したファイルを使って往復テストする (要件定義 第11節 5)。

## Python のバージョン

- システムの Python は 3.15 と新しく、MCP の公式 SDK などの依存が対応しているか未確認。
- 開発は `uv` で Python のバージョンを固定する方針とする (具体的なバージョンは P1 の雛形で決める)。

## 未確認・未解決

- 要件定義 第10節の未確定事項のうち、FCP のバージョンのみ解決済み。残りは P1 着手前後に確認する。
