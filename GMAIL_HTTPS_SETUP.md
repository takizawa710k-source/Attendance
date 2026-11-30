# Gmail出席報告：管理画面から送信先・確認時刻を設定

RailwayからGoogle Apps ScriptへHTTPSで依頼し、Google側からGmailのメールを送ります。
Railwayのプラン変更やGmailアプリパスワードは不要です。
Apps Scriptを登録するGoogleアカウントが送信元になります。

## 1. Googleの設定

1. 送信元のGmailで https://script.google.com/ にログインします。
2. 「新しいプロジェクト」を作り、名前を「出席報告」にします。
3. 最初のコードをすべて消し、同梱の `GmailRelay.gs` の内容をすべて貼り付けて保存します。
4. 左の歯車「プロジェクトの設定」→「スクリプト プロパティ」に以下を追加します。

   | プロパティ | 値 |
   |---|---|
   | RELAY_TOKEN | 自分で用意したランダムな32文字以上の文字列 |
   | REPORT_TO | 従来の宛先。管理画面で宛先を保存するまではこの値を使います。 |

   ランダムなトークンはPowerShellで次を実行して生成できます。

   ```powershell
   [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
   ```

   表示された文字列をコピーして登録します。同じ文字列を後でRailwayにも登録します。
   チャットには貼らなくて大丈夫です。宛先は送信元と同じでも構いません。
5. エディタに戻り、関数欄で `authorizeMail` を選択して「実行」を押します。
   Googleアカウントを選択し、メール送信の権限を許可します。この関数はメールを送りません。
6. 右上「デプロイ」→「新しいデプロイ」→種類の歯車→「ウェブアプリ」を選びます。
7. 「次のユーザーとして実行」は「自分」、アクセスできるユーザーは「全員」にします。
   コード内でトークンの一致を確認し、管理画面に登録した宛先に送る仕組みです。
   組織の制限で「全員」を選べない場合は、設定を進めず相談してください。
8. 「デプロイ」を押し、発行される `/exec` で終わるURLをコピーします。

## 2. Railwayの設定

既存の出席システムのサービス→Variablesに追加します。

| 変数名 | 値 |
|---|---|
| GMAIL_RELAY_URL | コピーしたウェブアプリURL |
| GMAIL_RELAY_TOKEN | Googleに登録したRELAY_TOKENと同じ文字列 |

GMAIL_USER、GMAIL_APP_PASSWORD、REPORT_TOはRailwayには不要です。
DiscordのWebhook変数も使いません。
既存のTEACHER_PASSWORD、DATA_DIR、Volumeは維持します。
サービスのServerless／自動スリープを無効にし、1レプリカで運用します。

## 3. 更新版を反映

GitHubの最新版をRailwayへ反映します。**管理画面から宛先や時刻を変更する前に**、Google Apps Script側も同梱GmailRelay.gsで更新し、ウェブアプリを新バージョンで再デプロイしてください。古いスクリプトでは09:00と10:00のメールが従来のREPORT_TO宛に送られる場合があります。詳しい動作条件はREADME.mdを参照してください。

ZIP内の M1_QR_Attendance_v19_gmail_cloud フォルダを C:\railway に置き、PowerShellで実行します。

```powershell
cd "C:\railway\M1_QR_Attendance_v19_gmail_cloud"
C:\railway\railway.exe link
C:\railway\railway.exe up --service attendance-web
```

linkは既存プロジェクト・productionを選びます。サービス名は既存の名前を指定します。
既存の出席データとVolumeを引き継ぎます。元のローカルフォルダは変更していません。

## 4. 管理画面の設定と動作確認

教師ログイン後、「メール設定」を開きます。初回はGoogle側のREPORT_TOに登録した送信先を1行に1件ずつ入力して保存します。時刻は「09:00」「10:00」を初期表示し、1行に1時刻ずつ追加・削除できます。1～12回、早い順、24時間表記で指定します。宛先は1～30件です。

`[Gmail] Weekday attendance reports enabled` は送信機能の起動を示します。
実際のGoogle認証やメール送信の確認ではありません。
次の対象日の朝9時にメールが届くことを確認してください。迷惑メールも確認します。
`[Gmail] 日付 時刻: sent (1 messages)` はGoogle側の送信受付が成功した結果です。

## 投稿内容・運用

- 平日の設定した1回目（判定は日本時間）に人数とクラス別の未登校者名を1通で送ります。
- 1回目までの登校登録が0件なら初回メールを省略し、2回目以降は初回の未登校者がいる場合に状況を送ります。土日は送らず、祝日は個別判定しません。
- 「（日本時間）」・注記・ページ番号は本文に付けません。
- 一時障害は5分間隔で当日中に再試行します。認証・設定エラーは当日の再送を停止します。
- 時刻別の送信履歴と送信先はgmail_report_runs、初回の未登校対象者はgmail_pending_studentsに保存します。従来の送信履歴も移行時に引き継ぎます。
- Google側でも時刻別に直近の報告IDを保存して通常の再試行による重複を防ぎます。
  送信直後にGoogle側が停止した場合などには重複の可能性が残ります。
- 設定時刻から10分未満の再起動時は、その時刻以前の登校記録を使って復旧集計します。
  10分後以降は新たな報告を作りません。集計後の訂正や宛先変更では作成済みメールを変更しません。
- Googleの送信上限・組織ポリシーが適用されます。
- Google側のコードを変更した場合は、ウェブアプリの新バージョンをデプロイします。
- ローカルの一時DBと模擬HTTPSで検証済みです。実際のデプロイ・メール送信は未実施です。

## 本文例

```text
【登校状況】2026-10-16 09:00時点
在籍 30名 ／ 登校 27名 ／ 未登校 3名

■ Aクラス：登校 14/15名・未登校 1名
・学生A

■ Bクラス：登校 13/15名・未登校 2名
・学生B
・学生C
```

公式資料：
- https://developers.google.com/apps-script/guides/web
- https://developers.google.com/apps-script/reference/mail/mail-app
- https://docs.railway.com/networking/outbound-networking

