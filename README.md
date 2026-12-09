# auto-kaisetsu-youtube

日常の「なぜ？」× 地理・科学・インフラの仕組みを深掘りする解説動画を、
毎日1本、自動で生成して YouTube にアップロードするパイプラインです。

## 処理の流れ

1. `history.json` の過去テーマを読み、重複しない新テーマを Gemini が選定
2. Gemini（`gemini-2.5-flash`）が台本全体（約3,000〜3,600文字・スライド32〜36枚）を構造化JSONで生成
3. Pillow / Matplotlib で図解スライド（1920×1080）を描画し、サムネイルも生成
4. edge-tts（既定: `ja-JP-KeitaNeural`）でスライドごとにナレーションを合成
5. ffmpeg でズームパン効果付き動画に合成（字幕はスライド下部の字幕帯に焼き付け）
6. YouTube Data API v3 でアップロードし、`history.json` に記録

## 必要な GitHub Secrets

リポジトリの Settings → Secrets and variables → Actions に登録してください。
秘密情報はコードに一切書かれていません（すべて環境変数経由）。

| Secret 名 | 内容 |
|---|---|
| `GEMINI_API_KEY` | Google AI Studio で発行した Gemini API キー |
| `YOUTUBE_CLIENT_ID` | Google Cloud の OAuth 2.0 クライアント ID |
| `YOUTUBE_CLIENT_SECRET` | 同クライアント シークレット |
| `YOUTUBE_REFRESH_TOKEN` | `youtube.upload` スコープのリフレッシュトークン |

任意の環境変数: `VIDEO_PRIVACY`（既定 `private`）、`TTS_VOICE`（既定 `ja-JP-KeitaNeural`）。

## 実行方法

- **自動**: GitHub Actions が毎日 06:00（JST）に実行（`.github/workflows/daily_video.yml`）
- **手動**: Actions タブ →「Daily Kaisetsu Video」→「Run workflow」
- **ローカル**: 以下を参照

```bash
sudo apt-get install -y ffmpeg fonts-noto-cjk   # Debian/Ubuntu の場合
pip install -r requirements.txt
export GEMINI_API_KEY=... YOUTUBE_CLIENT_ID=... \
       YOUTUBE_CLIENT_SECRET=... YOUTUBE_REFRESH_TOKEN=...
python main.py
```

## 注意点

- **未審査の YouTube Data API プロジェクトでは、API経由のアップロードは
  公開設定にかかわらず `private`（非公開）に固定されます。**
  限定公開・公開で運用するには Google の審査（コンプライアンス確認）が必要です。
  そのため当面は `VIDEO_PRIVACY=private` で運用し、アップロード後に
  YouTube Studio で内容を確認してから公開してください。
- OAuth 同意画面が「テスト」モードのままだとリフレッシュトークンは7日で失効します。
  同意画面を本番（公開）に切り替えてからトークンを取得してください。
- YouTube チャンネルが broscraftsabu@gmail.com に無い場合は、先に作成が必要です
  （チャンネルが無いアカウントではアップロードできません）。
- 生成動画は1日1本までを想定しています（APIクォータと無料枠の範囲内）。
