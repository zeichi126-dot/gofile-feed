# RUNBOOK — 1 時間に 1 回の収集（事前の知識が無いエージェント向け）

目的: `data/gofile-feed.json`（gofile.io へリンクした日本語の X の投稿）を更新し、GitHub へ push する。少なくとも 1 時間に 1 回。表示回数や投稿の古さでは落とさない。フィードに出たアカウントの過去の gofile.io 投稿も、同じ手順の中で少しずつ集める。

X のデータは **`x` MCP の `CallDynamicTool` だけ** から取る。スクリプトは X を呼ばない。スクリプトが呼び出し計画を出し、あなたが実行し、スクリプトが結果をマージする。キー、トークン、パスワード、Cookie をリポジトリに置かない。gofile.io の URL を開かない。ページもファイルも取得しない。

予算はスクリプトに入っている（UTC の 1 日あたり最大 360 回、アカウントの「今日の残り」が 200 を切る呼び出しはしない、1 ラウンド最大 20 回、1 回の実行は最大 40 回、そのうちアカウント履歴は最大 12 回）。上書きしない。計画に従う。計画に無い id やハンドルを、気を利かせて追加で取得しない。

標準エラーの次の行が、その回で使った X の呼び出し回数である。

```text
calls this run: N
```

回の途中にも同じ行が出る。その時点までの累計なので、終わりに出た行をその回の消費とする。

## Step 0: リポジトリが無いときだけ（`/workspace/gofile-feed` が無い場合）

```bash
gh repo clone zeichi126-dot/gofile-feed /workspace/gofile-feed && cd /workspace/gofile-feed \
 && git config user.name zeichi126-dot \
 && git config user.email 367127768+zeichi126-dot@users.noreply.github.com
```

（この環境の `gh` は `zeichi126-dot` でログインしている。状態はすべてリポジトリの中にあるので、取り直しても続きからになる。）

## Step 1: 回を始める（Shell を 1 回）

```bash
cd /workspace/gofile-feed && git pull -q --rebase --autostash origin main; python3 bin/plan.py --new-run --publish-if-done
```

JSON が 1 行出る。`{"run_id", "round", "done", "next_step", "calls": [{"call_id","tool","arguments"}, ...]}`。`calls_this_run` は、その時点まで使った回数。

- `"done": true` なら、スクリプトがすでに publish している。この回は終わり。
- `"calls"` が空で `"wait_seconds"` があるときは、分の上限で止まっている。**60 秒待って** `python3 bin/plan.py` を実行する。`--new-run` は付けない。

## Step 2: 並んだ X の呼び出しを、1 回の並列バッチで実行する

`calls` の **すべて** について、次を呼ぶ。

```text
CallDynamicTool(namespace="x", toolName=<tool>, arguments=<印字された arguments をそのまま>, write_to_file=true)
```

同じ並列バッチで全部出す。`arguments` は写すだけ（フィールド、id、トークン、クエリを編集しない）。`ids` は配列のまま渡す。25 件を超えて足さない。アカウント履歴のクエリにハンドルを足さない。

各呼び出しは `Result written to file: <path>` を返す。どの path がどの `call_id` かは覚えておく。結果が途中で切れて `Full text:` と書かれていても、スクリプトがたどる。あなたは返ってきた path を渡すだけでよい。

呼び出しがエラーやタイムアウトなら、Step 3 に入れなくてよい。次の計画で出る。

## Step 3: 取り込み（Shell を 1 回）。次のラウンドの計画も出る

```bash
cd /workspace/gofile-feed && python3 bin/ingest.py --publish-if-done C1=<path> C2=<path> ...
```

- 標準エラーに要約が 1 行出る（フィードの件数、今日使った回数、今日の残り、アカウント履歴の残り）。その中の `calls this run: N` が、この回の消費。
- 標準出力は Step 1 と同じ形の、次の計画。
  - `"done": false` で `calls` がある: **Step 2** に戻る。call id はラウンドごとに C1 から振り直す。必ず最新の計画の id を使う。
  - `"done": false` で `calls` が空、`wait_seconds` がある: 60 秒待って `python3 bin/plan.py`（`--new-run` なし）。
  - `"done": true`: スクリプトがすでに `bin/publish.sh` を実行している（`generated_at` を更新し、検証し、commit し、push する）。**この回は終わり。**

`"done": true` まで Step 2 に戻る。呼び出しの形は変わらない。毎時必ず検索する。前回から 45 分しか経っていなくても、今日の回数が上限に達していても、この手順を省略しない。止めるのは `plan.py` が `"done": true` を出したときだけ（その日の上限は `config.json` の 360、アカウントの残りが 200 を切ったとき）。水位より新しい投稿が複数ページあるときは、since の床か 4 時間より古いページまで同じ実行の中で続ける。毎時の検索が終わったあと、残りの枠でアカウント履歴を最大 12 回まで進める。履歴の続きは次の時間に回る。

## うまくいかないとき

- 途中で止まった回の終わりには `bash bin/publish.sh` を単体で実行する。フィードの `generated_at` を更新し、検証し、`data` と `state` だけを push する。`index.html` などの閲覧ページは触らない。X は呼ばない。
- `python3 bin/validate.py` が仕様を調べる（問題があると終了コード 1）。
- 結果ファイルに「X reads left」の行が無いときは、ingest に `--reads-left=<分の残り>/<今日の残り>` を足してよい（任意）。
- `reads_left_minute` が少ない（10 未満）なら、次のバッチの前に 1 分待つ。計画側も、直近の観測が 1 分以内なら、その残りを超える呼び出しは出さない。
- 直近の警告は `state/state.json` の `errors`。
- push が拒否された: `git pull --rebase origin main && git push origin HEAD:main`。

## スクリプトがすること（参照）

- `bin/plan.py`: 1 ラウンドにつき、優先順に次だけを出す。(1) `search_posts_all`。クエリは `(url:gofile.io OR "gofile.io/d") -is:retweet`。`config.json` の `search_query` をそのまま使う。言語では絞らない。本文・ノート・引用・展開 URL に gofile.io の URL が無い投稿は捨てる。毎時必ず出す。`since_id` は保存してある最新 id より 2 時間古い id、`sort_order=recency`、`max_results=25`。`next_token` は、ページが since の床に達するか 4 時間より古くなるまで続ける（ページの暴走止めは 30）。既読の id が混ざっていても、そこでは止めない。直前が 0 件でも、前回から 45 分でも、検索は出す。(2) リンクの entities か `public_metrics.impression_count` が欠けている投稿だけ `get_posts_by_ids`。25 件ずつ。欠けている投稿はすぐ集めるので、25 件未満でもその回に出す。表示回数の数え直しはしない。(3) 毎時の検索と欠けた分の取得が終わったあと、フィードに出たアカウントの過去投稿を `search_posts_all` で集める。クエリは `(from:u1 OR from:u2 OR ...) (url:gofile.io OR "gofile.io/d") -is:retweet`。`search_posts_all` は全期間検索で、クエリは 1,024 文字まで。`from:` はユーザー id の照会が要らず、gofile.io の条件があるので一致した投稿だけが返る。`start_time` は 2006-03-21（全期間。省略すると直近 30 日だけになる）。`since_id` は付けない。1 回の実行で履歴は最大 12 回。続きの `next_token` は `state/state.json` の `accounts.active` に残す。投稿数の多いアカウントから取る。1 時間の上限は 40 回、1 日は 360 回。今日の残りが 200 を切る呼び出しは出さない。
- `bin/ingest.py`: 結果ファイルを読む（切れているときは `Full text:` の先を読む。ファイル内の JSON が複数でも、X の応答らしいものだけマージする）。予算と「X reads left」の行を数える。本文・ノート・引用・展開 URL に gofile.io の URL があるものだけ残す。語句だけの gofile は捨てる。リンク・ハッシュタグ・メンションを除いた本文に日本語（ひらがな・カタカナ・漢字）が無い投稿は捨て、本文は残さない。X の `lang` が ja 以外でも、日本語があれば残す。条件を満たした投稿は、表示回数や投稿時刻に関係なくすぐフィードへ入れる。以前、表示回数不足で `seen.json` に `dropped` と書いた id は、履歴検索などで再び見つかれば入れ直す。同じ本文（リンクとハッシュタグを除き、空白を畳んだもの）は 1 件にまとめ、表示回数が多い方を残し、他の id は `merged_ids` に入れる。未成年・盗撮の固定語句と `exclude_phrases` に当たった投稿は本文を残さず、件数だけ増やす。普通のリポストは捨て、引用は残す。削除は `gone: true` で 7 日残す。`data/gofile-feed.json` を全体書き直す。各投稿には、X の応答の `entities.urls[].title` から取った gofile.io リンクの OGP タイトルを `gofile_titles`（URL→タイトル）として保存する。追加の X 呼び出しはしない。タイトルが無いリンクは省く。フィードに出たハンドルは `accounts.handles` に積み、一度取り切ったハンドルは `done` のままにする。
- 状態: `state/state.json`（クエリと `since_id`、予算、実行、保留、アカウント履歴）、`state/posts.json`（フィードの投稿）、`state/seen.json`（見た id 全部。表の 923 件は `seed`）、`state/plan.json`（このラウンドの call_id）。

閲覧ページはリポジトリ直下の `index.html` です。`bin/publish.sh` は `git add data state` だけなので、このファイルは毎時の更新で上書きされません。

設定の意味と、読み取りを削っている理由は [README.md](README.md) にある。
