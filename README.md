# gofile-feed

X（旧Twitter）で **gofile.io へのリンクが付いた日本語の投稿** を 1 時間ごとに集め、1 つの JSON に置いています。表示回数や投稿の古さでは落としません。フィードに出たアカウントについては、過去の gofile.io 投稿も条件なしで集めます。

**フィードの URL**

https://raw.githubusercontent.com/zeichi126-dot/gofile-feed/main/data/gofile-feed.json

画面は GitHub Pages です。 https://zeichi126-dot.github.io/gofile-feed/

`index.html` が同じ場所の `data/gofile-feed.json` を読んで表示します。毎時の `bin/publish.sh` は `data` と `state` だけをコミットするので、閲覧ページは上書きしません。ログイン情報、トークン、Cookie は置いていません。gofile.io のページもファイルも開きません。閲覧ページは「タイトル」列に OGP のタイトルと「タイトルをコピー」ボタンを出し、「投稿」列に「gofileを開く」ボタン（`https://gofile.io/` と `https://www.gofile.io/` だけ）を出します。

## フィードの中身

`data/gofile-feed.json`（UTF-8）。毎回ファイル全体を書き直します。新しい投稿が先です。

- `generated_at`: 書き出した日時（日本時間 `+09:00`）
- `count`: `posts` の件数
- `posts`: 1 投稿につき 1 つ
  - `id`, `url`（`https://x.com/<ハンドル>/status/<id>`）
  - `handle`, `name`, `posted_at`（日本時間）, `lang`
  - `impressions`, `likes`, `reposts`, `replies`, `quotes`, `bookmarks`, `counted_at`
  - `gofile_links`: 展開済みの gofile.io の URL（t.co のままにはしない）
  - `gofile_titles`: 任意。`{gofile.io の URL: X のリンクカード（OGP）のタイトル}`。タイトルは X の応答の `entities.urls[].title` から取り、gofile.io は開かない。タイトルが無いリンクや投稿では省く
  - `text_raw`: 本文。t.co は展開先に戻してある
  - `text`: 配信用の本文。URL を全部消し、既存の `#gofile`（大文字小文字を問わない）を消し、行末の空白を消し、先頭と末尾の空行を消し、3 行以上の空行は 2 行にまとめてから、空行と `#gofile` を足す。本文が残れば `<本文>\n\n#gofile`、何も残らなければ `#gofile` だけ
  - `gone`: 削除された投稿は `true`。7 日残してから消す
  - `merged_ids`: 同じ本文としてこちらにまとめた他の投稿 id。代表は表示回数が多い方。無いときはこのキー自体が無い

採用は「日本語の本文があり、実際の `gofile.io` リンクがある」ことだけです。表示回数の下限も、投稿からの経過時間の上限もありません。見つけた時点ですぐ入れます。本文が同じ投稿は1件にまとめ、`merged_ids` に他の id を残します。件数とファイルサイズの上限を超えたときは、古い投稿から外します。

## 読み取りをどう節約しているか

X の上限は 1 分 30 回、1 日 1,000 回（UTC の 0 時に戻る）で、他のツールと共用です。この収集の初期上限は **1 日 360 回**、1 時間の実行は **40 回** です。水位より新しい投稿を、2 時間の線に当たるまでその 1 回で取り切ります。アカウントの「今日の残り」が 200 を切る呼び出しは出しません。1 ラウンドは最大 20 回（1 分 30 回の共用枠に収めるため。設定で 20 を超えても 20 に切ります）。40 回必要なときは、同じ実行の中で計画を繰り返します。

各回の終わりに、標準エラーへ次の 1 行が出ます。数字はその回で使った X の呼び出し回数です。

```text
calls this run: 3
```

やることがなければ呼び出しは 0 件で、その時刻のフィードだけ書き直して終わります。

ツールの動きは、公開されている `search_posts_all` / `get_posts_by_ids` のスキーマと、同じ X コネクタで動いている [fanclip-feed](https://github.com/zeichi126-dot/fanclip-feed) の実装で確認しています。

| 確認したこと | この収集での扱い |
| --- | --- |
| `search_posts_all` は `query`, `since_id`, `next_token`, `max_results`, `sort_order`, `start_time`, `post.fields`, `expansions`, `user.fields` を取る。`pagination_token` もある。全期間検索のクエリは 1,024 文字まで。`from:username` が使える | 毎時の検索は `since_id` だけ。`sort_order` は `recency`（新しい順）。次ページは `next_token`。応答に `pagination_token` しか無いときはそれを次ページとして使う。アカウント履歴は `from:` を複数並べ、`start_time` を 2006-03-21 にする |
| スキーマ上 `max_results` は整数で上限の記載が無い。このコネクタは fanclip-feed と同じく 1 回 25 件で運用している | 25 を超える値は送らない |
| スキーマ上 `ids` と field 一覧はカンマ区切り文字列。fanclip-feed は JSON の配列で渡して取得できている | 配列で渡す。`get_posts_by_ids` は 25 件ちょうどを基本にする |
| fanclip-feed は検索結果の `public_metrics` でいいね数・表示回数を更新している。一方で「検索結果にはリンクの entities が付かないことが多い」と書いている | `post.fields` に `public_metrics` と `entities` を付ける。両方そろっていれば追加の呼び出しはしない。リンクか表示回数のどちらかが欠けている投稿だけ `get_posts_by_ids` に回す。本文に `gofile.io` の URL がそのまま書いてあり、表示回数もある場合も追加しない |
| `author_id` を `post.fields` に入れると拒否される（fanclip-feed のコメント） | `expansions` で取る |

節約の中身は次のとおりです。

1. **検索は `since_id` だけ。** 初回の `since_id` は、添付の表で既に集めてある投稿のうち一番新しい id です。それより古い履歴は取りにいきません。`search_posts_all` は名前のとおり全期間を辿れるので、`since_id` が無いと gofile リンクの過去分をページ単位で読み切ってしまいます。`since_id` が一つも無いときだけ、設定の `bootstrap_lookback_hours`（初期 6 時間）で始めます。
2. **1 回の実行で、遅れて索引された分まで取り切る。** 検索は新しい順です。since の床（最新 id の 2 時間前）か、4 時間より古いページで止めます。既読の id だけでは止めません。ページ数の初期上限は 30 で、これは暴走止めです。
3. **毎時、必ず検索する。** 直前が 0 件でも、前回から 45 分しか経っていなくても、次の実行は `since_id` を遡って検索します。検索を休むと、遅れて索引された投稿を取りこぼします。
4. **`since_id` は見た中の最新 id だが、検索はその 2 時間前から。** X が新しい投稿より遅れて索引することがある。最新 id だけを since にすると、その投稿は二度と戻りません。既読の id が混ざっても、since の床か 4 時間より古いページに当たるまでページを続けます。
5. **表示回数では落とさない。数え直しもしない。** リンクと表示回数がそろった投稿は、見つけた時点でフィードへ入れます。欠けている投稿だけ `get_posts_by_ids` で足します。フィードに入った投稿は、数字を更新するためだけに取り直しません。`recount_qualified` は初期では false です。
6. **追加取得は 25 件ずつ。** リンクか表示回数が欠けている投稿は、すぐ集めるので 25 件未満でもその回に出します。
7. **アカウント履歴は `from:` をまとめる。** 1 アカウント 1 回や `get_users_posts` だと、gofile.io 以外の投稿まで読み、ユーザー id の照会も要ります。`(from:u1 OR from:u2 OR ...) (url:gofile.io OR "gofile.io/d") -is:retweet` なら、一致した投稿だけが 25 件ずつ返ります。全期間検索の上限 1,024 文字に収まるだけ詰めます。既存の約 395 アカウントなら、初回ページは 10 回前後です。続きのページと、1 回 12 回・1 日の残り枠で、数時間から数日かけて取り切ります。

1 時間の実行は、その日の残りを細かく割らず、その回の上限（初期 40）まで使います。毎時の検索を先に終え、残りでアカウント履歴を最大 12 回進めます。用の無い呼び出しでは埋めません。言語で絞らないので、2 時間分の再検索は 1 時間あたり数ページです。平常の毎時検索は 3〜6 回で、**1 日およそ 80〜150 回**です。履歴の取り切り期間だけ、1 時間あたり最大 12 回が上乗せされます。1 時間 40 回、1 日 360 回を超えない。アカウントの残りが 200 を切る呼び出しは出しません。

## 設定

条件はすべて [`config.json`](config.json) です。ここを編集して増やせます。毎時の更新スクリプトは `data` と `state` だけをコミットするので、設定を変えたら自分でコミットしてください。

| キー | 初期値 | 意味 |
| --- | --- | --- |
| `search_query` | `(url:gofile.io OR "gofile.io/d") -is:retweet` | 検索文。gofile.io の URL だけ。語句だけの gofile は拾わない。通常のリポストは除く |
| `require_japanese` | `true` | リンク・ハッシュタグ・メンションを除いた本文に日本語が無い投稿を除く。X の `lang` では落とさない |
| `index_lag_hours` | `2` | 検索の `since_id` を水位よりこの時間だけ古くする。遅れて索引された投稿を拾う |
| `search_max_age_hours` | `4` | 毎時検索のページ送りを止める古さ。履歴検索には使わない |
| `exclude_phrases` | `[]` | 本文・表示名・ハンドルに含まれたら除外する語句。空 |
| `recount_qualified` | `false` | フィード入りを数え直すか。初期はしない |
| `qualified_recount_interval_seconds` | `604800` | 上を true にしたときの間隔（7 日） |
| `gone_keep_days` | `7` | 削除済みをフィードに残す日数 |
| `batch_size` | `25` | 1 回の id 指定。25 を超える値は 25 に切る |
| `max_pages_per_run` | `30` | 1 回の実行で辿る検索ページの暴走止め。普段は 2 時間の線で止まる |
| `partial_batch_max_wait_hours` | `0` | 25 件未満の欠け取得を出すまでの待ち。0 ならすぐ出す |
| `bootstrap_lookback_hours` | `6` | `since_id` が無いときだけの初回幅 |
| `account_crawl.enabled` | `true` | フィードに出たアカウントの過去投稿を集める |
| `account_crawl.query_max_chars` | `1024` | `from:` をまとめたクエリの上限。全期間検索の 1,024 文字 |
| `account_crawl.max_calls_per_run` | `12` | 1 回の実行で履歴に使う上限 |
| `account_crawl.max_pages_per_batch` | `40` | 1 バッチのページ暴走止め |
| `account_crawl.start_time` | `2006-03-21T00:00:00Z` | 履歴検索の開始。省略すると直近 30 日だけになる |
| `budget.daily_calls` | `360` | この収集が 1 日に使う上限 |
| `budget.max_calls_per_round` | `20` | 同時に出す呼び出し数。20 が上限 |
| `budget.max_calls_per_run` | `40` | 1 回の実行（1 時間）の上限。2 時間分の掃引が収まる |
| `budget.account_reserve` | `200` | アカウントの今日の残りがこれを下回る呼び出しはしない |

`exclude_phrases` に後から入れる候補（**今は無効**）: 配布、再掲、見逃した方はこちら、詰め合わせ。

次の語はコードに固定してあり、設定では外せません。該当する投稿はフィードに出さず、本文も state に残しません。件数だけ `state/state.json` の `excluded_counts` に数えます。id は再取得しないよう `seen` に理由だけ残します。

- 未成年を示すもの: 炉、ロリ、制服、学校、JK、JC、中学、小学、未成年、loli、underage、child
- 盗撮を示すもの: 逆さ、逆さ鳥、逆さ撮り、盗撮、upskirt、hidden cam

半角・全角は揃えてから見ます。URL の中の文字列では反応しません。`JK` や `child` は英字の途中（`JCB` や `folklore` や `grandchild`）には反応しません。

## 既に集めた 923 件

`uploads` の表（シート「通し版」、列「ポストURL」、923 件、id の重複なし）は **フィードには入れていません**。表には展開済みの gofile URL や表示名が無く、本文は整形後のものなので、フィードの形に作り直せないためです。id だけを `state/seen.json` に `"seed"` として入れてあり、同じ投稿を新しいものとして出しません。本文はコピーしていません。

最初の `since_id` は、その 923 件で一番新しい id です。毎時の検索は、その水位より新しい投稿だけを見ます。表に無くても、フィードに出たアカウントの過去投稿は、履歴検索で後から入ります。

入れ直すときは `python3 bin/seed.py <xlsx>` です。すでに別の理由で記録してある id は上書きしません。`since_id` は空のときだけセットします。

## ファイル

- `config.json`: 上の設定
- `bin/plan.py`: 次に出す X の呼び出しを JSON で 1 行出す。X は呼ばない
- `bin/ingest.py`: 結果ファイルを取り込んでフィードを書き、次の計画を出す
- `bin/publish.sh`: フィードを書き直し、検証し、変わっていれば commit して push する
- `bin/validate.py`: フィードが仕様どおりか調べる
- `bin/seed.py`: 表から id だけを取り込む
- `data/gofile-feed.json`: 公開するフィード
- `state/state.json`: 検索の `since_id`、予算、実行中の回、保留中の id、アカウント履歴（`accounts.handles` と進行中の `accounts.active`）
- `state/posts.json`: フィードの投稿
- `state/seen.json`: 一度でも見た id（seed を含む）。消さない
- `state/plan.json`: 今のラウンドの呼び出し

同じ id は二度と新規としては出しません。除外や統合のあとも `seen` に残ります。以前の表示回数不足で `dropped` になった id は、履歴検索などで再び見つかれば入れ直します。

手順は [RUNBOOK.md](RUNBOOK.md) にあります。テストは `python3 -m unittest discover -s tests -v` です。
