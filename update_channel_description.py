#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""チャンネル「脳のバグ研究所」の説明文を channel_description.txt の内容に更新する。

使い方:
  YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET / YOUTUBE_REFRESH_TOKEN を
  環境変数に設定して実行する（GitHub Actions上、または手元で）。

注意:
  channels.update には youtube.upload だけでは足りず、
  https://www.googleapis.com/auth/youtube.force-ssl （または youtube）
  スコープのrefresh tokenが必要。権限不足の場合はその旨を表示して終了する。
  その場合はOAuth Playgroundで force-ssl スコープのトークンを再取得するか、
  YouTube Studioから手動で説明文を貼り替えること。
"""
import os
import sys

DESCRIPTION_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "channel_description.txt")


def main():
    client_id = os.environ.get("YOUTUBE_CLIENT_ID")
    client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET")
    refresh_token = os.environ.get("YOUTUBE_REFRESH_TOKEN")
    if not (client_id and client_secret and refresh_token):
        print("YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET / "
              "YOUTUBE_REFRESH_TOKEN が未設定です。"
              "トークンはGitHub Secrets内にあるため、Actions上か、"
              "手元に値を設定して実行してください。")
        return 2

    with open(DESCRIPTION_PATH, encoding="utf-8") as f:
        description = f.read().strip()

    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError

    creds = Credentials(
        token=None, refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id, client_secret=client_secret,
        scopes=["https://www.googleapis.com/auth/youtube.force-ssl"])
    try:
        creds.refresh(Request())
    except Exception as e:  # noqa: BLE001
        if "invalid_grant" in str(e).lower():
            print("OAuthトークン期限切れのため再認証が必要です。"
                  "OAuth Playgroundでrefresh tokenを再取得し、"
                  "GitHub SecretsのYOUTUBE_REFRESH_TOKENを更新してください。")
        else:
            print(f"トークンのリフレッシュに失敗しました: {e}")
        return 1

    youtube = build("youtube", "v3", credentials=creds,
                    cache_discovery=False)
    try:
        mine = youtube.channels().list(
            part="id,brandingSettings", mine=True).execute()
        items = mine.get("items") or []
        if not items:
            print("チャンネルが見つかりませんでした。")
            return 1
        channel = items[0]
        branding = channel.get("brandingSettings") or {}
        branding.setdefault("channel", {})["description"] = description
        youtube.channels().update(
            part="brandingSettings",
            body={"id": channel["id"], "brandingSettings": branding},
        ).execute()
    except HttpError as e:
        text = str(e)
        if e.resp.status in (401, 403) and (
                "insufficient" in text.lower()
                or "forbidden" in text.lower()
                or "scope" in text.lower()):
            print("権限不足のため更新できませんでした。現在のrefresh tokenは"
                  " youtube.upload スコープのみの可能性が高いです。")
            print("channels.update には "
                  "https://www.googleapis.com/auth/youtube.force-ssl "
                  "スコープが必要です。OAuth Playgroundでそのスコープの"
                  "refresh tokenを再取得するか、YouTube Studioから"
                  "channel_description.txt の内容を手動で貼り替えてください。")
            return 1
        print(f"チャンネル説明文の更新に失敗しました: {e}")
        return 1

    print("チャンネル説明文を更新しました。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
