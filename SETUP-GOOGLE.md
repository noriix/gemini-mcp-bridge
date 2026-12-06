# 事前準備（初回のみ）

## Step 1: Tailscale のホスト名を確認

```powershell
(tailscale status --json | ConvertFrom-Json).Self.DNSName.TrimEnd('.')
```

表示された `<machine>.<tailnet>.ts.net` を控えます（Tailscale 管理画面で MagicDNS と Funnel が有効になっていることを確認してください）。

## Step 2: Google Cloud で OAuth クライアントを作成

Google は DCR 非対応のため、FastMCP の `GoogleProvider`（OAuth 2.1 Proxy）が橋渡しします。リダイレクト URI は Gemini の `https://oauth-redirect.googleusercontent.com/r/*` のみに固定制限します。

1. Google Cloud Console → 任意のプロジェクト → **APIs & Services → Credentials**
2. **Create Credentials → OAuth client ID → Web application**
   - Authorized JavaScript origins: `https://<machine>.<tailnet>.ts.net`
   - Authorized redirect URIs: `https://<machine>.<tailnet>.ts.net/auth/callback`
3. **OAuth consent screen**:
   - User Type: **External**（個人利用なので公開審査は不要）
   - Test users: **自分の Google アカウントのメールアドレスだけ**を追加
   > **注意（7日失効の仕様）**: Google OAuth の「Testing」状態のアプリは、仕様上リフレッシュトークンが **7日で失効** します。1週間に1回だけ Gemini 側で再ログイン（ワンクリック同意）が必要になります。
4. 発行された **Client ID** と **Client Secret** を控えます。

## Step 3: `secrets.ps1` を生成（この PC 内のみ）

手書きせず、付属スクリプトで生成します（暗号論的乱数で固定 `MCP_JWT_KEY` を生成し、ファイル権限も現在のユーザーのみに制限します）：

```powershell
.\init-secrets.ps1
```

- `secrets.ps1` は Git にコミットしたりチャットに貼ったりしないでください。
- `MCP_JWT_KEY` は固定値として保存されます（変えると発行済みトークンが全失効します）。
- OAuth トークン実体は `%LOCALAPPDATA%\PcBridgeV3\oauth-store` に **Fernet 暗号化** して永続化されます。

## Step 4: ホワイトリスト（`roots.txt`）を作成

`roots.txt.example` をコピーして編集するか、ヘルパースクリプトでアクセス許可ディレクトリを登録します（`roots.txt` はローカル専用で `.gitignore` 対象です）：

```powershell
Copy-Item roots.txt.example roots.txt
.\add-root.ps1 -Alias project -Path "C:\Projects\my-project"
```

## Step 5: CUDA コンテナイメージの事前取得

デフォルトではコンテナの外部通信を `--network none` で遮断しているため、使うイメージはあらかじめホスト側で build または pull しておきます。

付属の [Dockerfile.cuda](Dockerfile.cuda)（`ubuntu:24.04` ベース＋最小 CUDA 13.0 開発パッケージ＋gcc/cmake/ninja/ccache/python3）をビルドする場合：

```powershell
wslc build -t pcbridge-cuda:13.0 -f Dockerfile.cuda .
```

動作確認（GPU と `nvcc` が見えること）：

```powershell
wslc run --rm --gpus all --network none pcbridge-cuda:13.0 bash -lc "nvidia-smi --query-gpu=name --format=csv,noheader && nvcc --version"
```

## Step 6: Gemini へ登録

1. `.\start.ps1` を実行して表示された `https://<machine>.<tailnet>.ts.net/mcp` を控える。
2. Web 版 Gemini の Custom app（MCP）にその URL を登録し、ブラウザで自分の Google アカウントでログイン＋同意する。
3. 確認プロンプト例：`@pc-bridge-v3 で gpu_status と list_roots を実行して`
4. 使い終わったら必ず `.\stop.ps1` で Tailscale Funnel を閉じる。

### 連携を完全に解除したいとき
1. Gemini 側でカスタムアプリを削除
2. `.\stop.ps1` を実行
3. `%LOCALAPPDATA%\PcBridgeV3` フォルダを削除
