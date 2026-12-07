# AI家庭教師

Flask + SQLite + Groq APIで作った高校生向けAI家庭教師です。

## 必要なもの

- Python 3.10以上
- Groq APIキー

## 初回セットアップ（Windows / PowerShell）

プロジェクトフォルダで仮想環境を作成します。

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

`.env.example` をコピーして `.env` という名前にし、`GROQ_API_KEY` に自分のAPIキーを設定してください。
`.env` やAPIキーはGitHubなどに公開しないでください。

## 起動

```powershell
.\.venv\Scripts\python.exe app.py
```

ブラウザで http://127.0.0.1:5000 を開きます。

## 主な機能

- Groq APIを使った高校生向けAI家庭教師
- SQLiteへの会話履歴保存
- 生徒プロフィール
- 教科・単元・難易度を指定した練習問題の生成
- AI採点と単元ごとの理解度（0〜5）の保存
- 学習履歴を使った復習おすすめ
- 学習回数・正答率・理解度の表示
- AIによる1日単位の個別学習計画の自動作成
- タスクごとの完了状況の保存
- 学習時間・取り組みやすさ・振り返りの記録
- AIによる計画変更案の作成と、生徒が承認した場合のみ反映

## データについて

学習履歴と計画は `tutor.db` に保存されます。既存のデータベースを使う場合も、起動時に新しいテーブルが追加されます。既存の会話履歴・理解度・問題回答履歴のテーブルは削除しません。

## Renderなどにデプロイする場合

環境変数に `GROQ_API_KEY` と `FLASK_SECRET_KEY` を設定してください。SQLiteファイルは、利用するホスティング環境で永続ディスクを設定しないと再起動・再デプロイ時に消える場合があります。
