# fcp-assist-mcp

Final Cut Pro (FCP) の編集を、Claude や ChatGPT から MCP 経由で支援するローカルツールです。
素材の音と動きから見せ場を拾い、カットとマーカーを入れた FCPXML を出力することを目指しています。

> **開発中 (P1)**: 今できるのは「FCPXML を読む」「指定した時刻にマーカーを追加する」だけです。
> 見せ場の自動検出などは、これから作ります。

## 注意 (必ずお読みください)

- **使う前に、FCP のプロジェクトをバックアップしてください。**
- 無保証です。自己責任で利用してください。
- 元の FCPXML や動画は書き換えません。結果は必ず別名の新しいファイルとして保存します。
- 処理はすべて手元の Mac の中で完結し、動画や音声を外部に送りません。

## 必要なもの

- macOS と Final Cut Pro (動作確認は FCP 13.0 / FCPXML 1.13 の形式で行っています)
- [uv](https://docs.astral.sh/uv/) (`brew install uv`)
- ffmpeg (`brew install ffmpeg`)。P2 以降の音声・動画の分析で使います

## 使い方 (Claude から、ローカルで)

1. FCP で「ファイル → XMLを書き出す」を実行し、FCPXML を 1 つのフォルダに置きます。
   このフォルダだけが、ツールの読み書きできる範囲になります。
2. Claude の MCP 設定に、次のサーバを登録します (パスは自分の環境に合わせてください)。

```json
{
  "mcpServers": {
    "fcp-assist-mcp": {
      "command": "uv",
      "args": ["run", "--project", "/path/to/fcp-assist-mcp", "fcp-assist-mcp"],
      "env": { "FCP_PROJECTS_DIR": "/path/to/your/fcpxml-folder" }
    }
  }
}
```

`FCP_PROJECTS_DIR` を設定しないと、サーバは何も読み書きしません。

## ツール

| ツール | 役割 |
|---|---|
| `fcp_read_timeline` | FCPXML を読んで、プロジェクト・クリップ・長さ・マーカーの一覧を返す |
| `fcp_add_markers` | 指定した時刻 (タイムライン先頭からの経過時間) にマーカーを追加し、新しい FCPXML として保存する |

## 安全のための設計

- 読み書きは `FCP_PROJECTS_DIR` の中だけ。`..` やシンボリックリンクで外へ出ようとしても拒否します。
- 外部実体参照などを無効にした XML パーサ (defusedxml) で読み込みます。
- 出力は新規作成のみで、既存ファイルを上書きしません。
- 時間は分数のまま扱い、浮動小数による誤差を出しません。

## 開発

```sh
uv sync
uv run ruff check . && uv run ruff format --check .
uv run pytest
```

FCP と xmllint がある Mac では、FCP 内蔵の DTD による FCPXML の形式検証もテストで行います
(DTD は Apple のファイルなので、この repo には含めません)。
環境の記録は [docs/environment.md](docs/environment.md) を参照してください。

## まだ確認できていないこと

- 実際の FCP プロジェクトから書き出した FCPXML での動作 (これまでのテストは自作のサンプルのみ)
- マーカー付きの出力を FCP で開いて取り込めること
- 開始タイムコードが 0 でないプロジェクトで、クリップの位置 (offset) が開始タイムコードを含む値になっているという想定
- gap (隙間) の上へのマーカー追加が FCP で正しく扱われること (形式は DTD で検証済み)
- 接続クリップは読み取りのみ対応です (マーカー追加は spine 直下のクリップだけ)。入れ子のストーリーラインなど、読み取れない構造は結果の `omitted` に表示します

## AI レビュー

Claude と Codex が PR を自動レビューします。設定は `CLAUDE.md` (Claude 用) と `AGENTS.md` (Codex 用) を参照してください。
