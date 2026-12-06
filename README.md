# Gemini MCP Bridge

Web 版 Gemini（Custom app / MCP）から、自宅 PC の NVIDIA GPU とローカル開発環境を**オンデマンドかつ安全に**利用するための MCP ブリッジサーバーです。

OAuth 2.1 認証（Google OAuth Proxy + 所有者限定検証）、Tailscale Funnel による固定 HTTPS 公開、`wslc` によるオフライン CUDA コンテナ隔離を組み合わせることで、自宅ワークステーションを外部公開するリスクを最小化しつつ、リモートからの CUDA カーネル開発・ビルド・ベンチマーク実行を実現します。

## 背景と解決する課題

- **自宅 GPU への安全なリモートアクセス**：Web 版 Gemini からローカルのビルド・GPU 計測を直接回したいが、ルーターのポート開放や静的 Bearer トークン運用はリスクが高い。
- **コマンド実行の隔離（プロンプトインジェクション対策）**：AI エージェントによるシェル実行がホスト OS や認証情報・他プロジェクトに波及しない境界が必要。
- **長時間ビルド／カーネル実行の制御**：MCP ツール呼び出しのタイムアウトを回避しつつ、実行中ログの逐次確認や GPU ハング時の強制停止を行いたい。

## アーキテクチャ

```text
Gemini Web (Custom app / MCP)
  │  HTTPS (OAuth 2.1 + PKCE S256)
  ▼
Tailscale Funnel (固定 *.ts.net URL / 必要時のみ起動)
  │  127.0.0.1:8765
  ▼
Host MCP Gateway (server.py / FastMCP)
  ├─ OAuth 2.1 Proxy + 所有者メール検証 + Fernet 暗号化トークン保存
  ├─ ホワイトリスト制御付きファイル I/O (roots.txt)
  ├─ 非同期ジョブ管理・ログストリーミング・GPU テレメトリ (nvidia-smi)
  └─▶ wslc CUDA Container (pcbridge-cuda:13.0)
        ├─ --gpus all          (NVIDIA GPU パススルー)
        ├─ --network none      (外部通信をデフォルト遮断)
        ├─ --cap-drop ALL      (Linux ケーパビリティ全剥離)
        └─ -v <root>:/workspace (指定ルート 1 件のみマウント)
```

## セキュリティ設計（脅威モデルと対策）

| 脅威・リスク | 対策 |
|---|---|
| 第三者による不正アクセス | FastMCP `GoogleProvider`（OAuth 2.1 Proxy）に加え、全ツール呼び出しで `email` と `email_verified` を所有者アカウントと照合。リダイレクト URI も `https://oauth-redirect.googleusercontent.com/r/*` に固定制限。 |
| 認証情報・トークンの漏洩 | `init-secrets.ps1` で暗号論的乱数の固定 `MCP_JWT_KEY` を生成し、ファイル ACL を実行ユーザーのみに制限。OAuth トークン保存先（`oauth-store`）は `FernetEncryptionWrapper` で暗号化。 |
| 任意コマンド実行によるホスト侵害 | デフォルトのコマンド実行（`container_run`）は使い捨ての `wslc` Linux コンテナ（`--rm --network none --cap-drop ALL`）へ完全隔離し、選択したホワイトリストディレクトリのみ `/workspace` にマウント。 |
| ネイティブ実行時のシークレット露出 | Windows ネイティブ実行（`host_run`）はデフォルト無効（ツール自体を未登録）。`-EnableHostExec` で明示有効化した場合も、子プロセス環境変数から `GOOGLE_*` / `MCP_*` を自動剥離。 |
| パストラバーサル・内部情報露出 | `resolve()` がシンボリックリンク解決後にホワイトリスト外への脱出を検証・拒否。`/healthz` は `{"ok": true}` のみ返し、ディレクトリ名などの内部情報を露出しない。 |
| 公開しっぱなし・残存プロセス | `start.ps1` で AC スリープ設定を退避・抑止し、`stop.ps1` で Funnel 停止 → サーバー終了 → 残存 `pcbridge-*` コンテナ回収 → スリープ設定復元を一括実施。 |

## 提供ツール一覧

| ツール | 概要 |
|---|---|
| `list_roots` / `list_dir` | ホワイトリスト登録済みディレクトリの一覧取得 |
| `read_text(path, start_line, end_line)` | UTF-8 テキスト読み取り（1 MB 上限の事前チェック・行範囲指定対応） |
| `write_text(path, content)` | ホワイトリスト内へのアトミックなファイル書き込み |
| `container_run(command, root, timeout_sec)` | 隔離された `wslc` CUDA コンテナ内で `bash -lc` を実行（50 秒超で自動バックグラウンドジョブ化） |
| `host_run(command, root, timeout_sec)` | Windows `pwsh` 実行（`-EnableHostExec` 指定時のみ公開） |
| `job_output(job_id, tail_chars)` | 実行中・完了済みジョブのステータスと最新ログ末尾を取得 |
| `job_kill(job_id)` | コンテナおよびプロセスツリーの強制停止（GPU ハング・無限ループ対策） |
| `job_list` | 現セッションのジョブ一覧・経過時間・終了コードを確認 |
| `gpu_status` | `nvidia-smi` による GPU 使用率・VRAM・温度・消費電力・実行中コンピュートプロセス確認 |

## 前提条件

- Windows 10 / 11 + PowerShell 7 (`pwsh`)
- Python 3.12+ / [uv](https://docs.astral.sh/uv/)
- [Tailscale](https://tailscale.com/)（MagicDNS および Funnel 有効化済み）
- NVIDIA GPU + `nvidia-smi` + `wslc`（Docker 互換コンテナランタイム）
- Google Cloud アカウント（OAuth 2.0 Web クライアント作成用）

## セットアップ

詳細な手順は [SETUP-GOOGLE.md](SETUP-GOOGLE.md) を参照してください。

1. **Google OAuth クライアント作成とシークレット初期化**
   ```powershell
   .\init-secrets.ps1
   ```
   `secrets.ps1` が生成され、ACL が現在のユーザーのみに制限されます（`.gitignore` 対象）。

2. **ホワイトリスト（`roots.txt`）の作成**
   ```powershell
   Copy-Item roots.txt.example roots.txt
   .\add-root.ps1 -Alias project -Path "C:\Projects\my-project"
   ```

3. **オフライン CUDA コンテナイメージのビルド**
   ```powershell
   wslc build -t pcbridge-cuda:13.0 -f Dockerfile.cuda .
   ```

## 使い方

```powershell
# 通常起動（安全デフォルト：コンテナ隔離・ネット遮断・ホスト実行無効）
.\start.ps1

# コンテナ内の外部ネットワークを一時許可したい場合（apt / pip 等）
.\start.ps1 -AllowContainerNet

# Windows ネイティブ実行（MSVC 等）が必要なセッションのみ
.\start.ps1 -EnableHostExec

# 終了（Funnel 停止・残存コンテナ回収・スリープ設定復元）
.\stop.ps1
```

起動時に表示される `https://<machine>.<tailnet>.ts.net/mcp` を Web 版 Gemini の Custom app（MCP）に登録して利用します。AI 側への環境ガイドとして [AI_CONTEXT.md](AI_CONTEXT.md) を同梱しています。

## テスト

セキュリティ境界（リダイレクト URI 制限、暗号化ストレージ、`/healthz` 非露出、パストラバーサル防止、所有者検証、サイズ上限、シークレット環境変数の剥離、`host_run` オプトイン登録、ライブジョブ出力と強制停止）を検証するセルフテストを実行できます。

```powershell
uv venv
uv pip install -p .venv "fastmcp>=4"
.\.venv\Scripts\python.exe test_server.py
```

成功すると `ALL V3 SELF-CHECKS PASSED` が出力されます。

## プロジェクト構成

```text
.
├── server.py           # FastMCP サーバー本体（OAuth 2.1・ツール・非同期ジョブ制御）
├── test_server.py      # セキュリティ境界・ジョブ制御のセルフテスト
├── Dockerfile.cuda     # オフライン実行向け最小 CUDA 13.0 コンテナ定義
├── start.ps1           # サーバー起動・ヘルスチェック・Tailscale Funnel 開始
├── stop.ps1            # Funnel 停止・サーバー／コンテナ終了・スリープ設定復元
├── run-server.ps1      # 仮想環境の自動初期化とサーバー起動ラッパー
├── init-secrets.ps1    # 固定 JWT 鍵生成と ACL 制限付き secrets.ps1 作成
├── add-root.ps1        # ホワイトリストディレクトリ追加ヘルパー
├── roots.txt.example   # roots.txt 設定テンプレート
├── SETUP-GOOGLE.md     # Google OAuth・Tailscale・Gemini 登録の詳細手順
├── AI_CONTEXT.md       # Gemini 側へ渡すツール仕様・コンテナ環境ガイド
├── pyproject.toml      # プロジェクトメタデータと依存関係
└── LICENSE             # MIT License
```

## ライセンス

[MIT License](LICENSE)
