# AI Council MCP

3社の回答と、各回答が根拠に選んだ行への相互批評を返す、個人向けのローカル stdio MCP サーバーです。日本語の一般的な質問や、公開できる文章を扱います。

**0.1.0-alpha.1 プレリリース**。初期状態の demo は固定の模擬回答を返します。live は利用者の API キーで外部に送信し、料金が発生し得ます。実 API との接続確認は未実施です。モデルの出力形式や契約により完了できない場合があります。

## 手元で試す

macOS または Linux、Python 3.12、Node.js 26.15.1、npm を想定しています。Python は標準ライブラリのみ使用します。Node.js は MCP SDK の実行に必要です。

```sh
npm ci --ignore-scripts
pm audit
python3 -IBS test.py
python3 -IBS test_api.py
```

MCP クライアントの設定例です。絶対パスは環境に合わせて変更してください。クライアントの PATH から node を実行できるようにします。

```json
{
  "mcpServers": {
    "ai-council": {
      "command": "/usr/bin/python3",
      "args": ["-IBS", "/absolute/path/to/ai-council-mcp-oss/service.py"],
      "env": {"COUNCIL_MODE": "demo"}
    }
  }
}
```

1. `council_health` を空の引数で実行し、mode が demo、intake が READY であることを確認します。認証の有効性や残高の照会は行いません。
2. `council_start` に次の形式で渡します。実行ごとに新しい UUID v4 を用意します。同一依頼の通信断時は同じ ID を維持します。

```json
{"request_id":"00000000-0000-4000-8000-000000000001","source":"explicit_user_input","text":"架空の公園の名前を一つ提案してください。"}
```

3. `council_status` で返却済みの job_id を指定し、completed なら `council_result` を同じ ID で取得します。中止は `council_cancel` で要求し、状態を再確認します。failed と cancelled は終了状態です。
4. 結果の answers は各社の回答と根拠行、reviews は評価者別に他2社の根拠行を採点したものです。結論の正しさや合意を示すものではありません。

## 公式 API で実行する

本人の依頼だけを渡せる信頼できるクライアントで、次の環境変数を秘密管理機能からプロセスに渡します。キーをリポジトリや会話に貼らないでください。ログイン済み CLI の認証は使用しません。

| API | キー | モデル ID |
|---|---|---|
| [OpenAI Responses](https://developers.openai.com/api/docs/guides/migrate-to-responses/) | OPENAI_API_KEY | OPENAI_MODEL |
| [Anthropic Messages](https://platform.claude.com/docs/en/api/messages/create) | ANTHROPIC_API_KEY | ANTHROPIC_MODEL |
| [Gemini generateContent](https://ai.google.dev/api/generate-content) | GEMINI_API_KEY | GEMINI_MODEL |

各社で利用可能なテキストモデルの ID を指定します。Gemini は models/ を除きます。OpenAI と Gemini は JSON モード対応が必要です。Anthropic は余分な説明のない JSON 応答が必要です。設定後、明示的に COUNCIL_MODE=live を指定して再起動します。demo と live のジョブは別管理です。

**送信前の確認**　1件で最大6リクエスト。各社に、空行を除いた行番号付きの本文を独立回答時と批評時に渡します。批評時には他2社が挙げた根拠行番号を匿名で追加します。回答本文は相互転送しません。1件4,000文字・100行以内、同時1件。日次上限・予算制御・自動再試行はありません。先に各社の料金、保存条件、予算設定を確認してください。

## 内部処理と制約

Node.js の MCP SDK と Python の処理をソケットペアで接続します。Python が受付・SQLite 台帳・HTTPS 送信・応答形式検査を担当します。サーバーは外部向けの待受ポートを開きません。6回すべて有効な場合だけ結果を返します。形式不一致や通信エラーがあれば停止します。処理中の通信は取消後も終了まで続くことがあります。

[情報の扱いと脆弱性報告](SECURITY.md) ／ [MIT ライセンス](LICENSE)
