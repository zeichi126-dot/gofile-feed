/* Viewing page for data/gofile-feed.json. gofile.io links are shown only as buttons; the page never fetches them. */
(function () {
  var SORTS = [
    { key: "posted_at", label: "投稿日時" },
    { key: "impressions", label: "インプ" },
    { key: "likes", label: "いいね" }
  ];
  var state = { posts: [], generatedAt: "", count: 0, sort: "posted_at", dir: "desc", q: "" };

  function el(tag, cls) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    return node;
  }

  function fmtNum(n) {
    var v = Number(n);
    return Number.isFinite(v) ? v.toLocaleString("ja-JP") : "—";
  }

  function fmtWhen(iso) {
    var m = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/.exec(iso || "");
    return m ? m[1] + " " + m[2] : (iso || "—");
  }

  function xHref(url) {
    return /^https:\/\/x\.com\/[A-Za-z0-9_]{1,15}\/status\/\d+$/.test(url || "") ? url : "";
  }

  function matches(post) {
    var q = state.q.trim().toLowerCase();
    if (!q) return true;
    return ((post.handle || "") + "\n" + (post.name || "") + "\n" + (post.text || "") + "\n" + (post.id || "")
      + "\n" + titleLines(post).join("\n"))
      .toLowerCase().indexOf(q) !== -1;
  }

  function compare(a, b) {
    var dir = state.dir === "asc" ? 1 : -1;
    var av, bv, c;
    if (state.sort === "posted_at") {
      av = a.posted_at || "";
      bv = b.posted_at || "";
      c = av < bv ? -1 : av > bv ? 1 : 0;
    } else {
      av = Number(a[state.sort]);
      bv = Number(b[state.sort]);
      if (!Number.isFinite(av)) av = -1;
      if (!Number.isFinite(bv)) bv = -1;
      c = av === bv ? 0 : av < bv ? -1 : 1;
    }
    if (c) return c * dir;
    return (a.id || "") < (b.id || "") ? 1 : -1;
  }

  function setSort(key) {
    if (state.sort === key) state.dir = state.dir === "desc" ? "asc" : "desc";
    else {
      state.sort = key;
      state.dir = "desc";
    }
    render();
  }

  function arrow(key) {
    if (state.sort !== key) return "";
    return state.dir === "desc" ? " ▼" : " ▲";
  }

  function copyText(text, button) {
    var done = function () {
      var prev = button.textContent;
      button.textContent = "コピーしました";
      setTimeout(function () { button.textContent = prev; }, 1400);
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, function () { fallbackCopy(text); done(); });
    } else {
      fallbackCopy(text);
      done();
    }
  }

  function fallbackCopy(text) {
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.left = "-9999px";
    document.body.appendChild(area);
    area.select();
    try { document.execCommand("copy"); } catch (e) { /* ignore */ }
    document.body.removeChild(area);
  }

  function meta() {
    var box = document.getElementById("meta");
    box.textContent = "";
    var when = el("span");
    when.append("更新 ");
    var b = el("b");
    b.textContent = state.generatedAt || "—";
    when.appendChild(b);
    var count = el("span");
    count.append("件数 ");
    var n = el("b");
    n.textContent = fmtNum(state.count);
    count.appendChild(n);
    box.append(when, count);
    var extras = 0;
    state.posts.forEach(function (post) { extras += (post.merged_ids || []).length; });
    if (extras) {
      var merged = el("span");
      merged.append("まとめた投稿 ");
      var mb = el("b");
      mb.textContent = fmtNum(extras);
      merged.appendChild(mb);
      box.appendChild(merged);
    }
  }

  function sortbar() {
    var bar = document.getElementById("sortbar");
    bar.textContent = "";
    SORTS.forEach(function (item) {
      var button = el("button");
      button.type = "button";
      button.textContent = item.label + arrow(item.key);
      button.className = state.sort === item.key ? "on" : "";
      button.setAttribute("aria-pressed", state.sort === item.key ? "true" : "false");
      button.addEventListener("click", function () { setSort(item.key); });
      bar.appendChild(button);
    });
  }

  function cell(label, cls) {
    var td = el("td", cls || "");
    td.setAttribute("data-l", label);
    return td;
  }

  function userCell(post) {
    var td = cell("ユーザー", "span");
    var handle = el("div", "handle");
    handle.textContent = post.handle ? "@" + post.handle : "—";
    td.appendChild(handle);
    if (post.name) {
      var name = el("div", "disp mut");
      name.textContent = post.name;
      td.appendChild(name);
    }
    if (post.gone) {
      var pill = el("span", "pill");
      pill.textContent = "削除";
      td.appendChild(pill);
    }
    if (post.merged_ids && post.merged_ids.length) {
      var note = el("div", "disp mut");
      note.textContent = "同一本文 " + (post.merged_ids.length + 1) + "件";
      td.appendChild(note);
    }
    return td;
  }

  var GOFILE_RE = /^https:\/\/(www\.)?gofile\.io\//i;

  function gofileLinks(post) {
    return (post.gofile_links || []).filter(function (url) {
      return typeof url === "string" && GOFILE_RE.test(url);
    });
  }

  // OGP card titles from the feed (taken from X data). One per gofile.io link, in link order.
  function titleLines(post) {
    var titles = post.gofile_titles;
    var out = [];
    if (!titles || typeof titles !== "object") return out;
    if (Array.isArray(titles)) {
      titles.forEach(function (t) { if (typeof t === "string" && t.trim()) out.push(t.trim()); });
      return out;
    }
    gofileLinks(post).forEach(function (url) {
      var t = titles[url];
      if (typeof t === "string" && t.trim() && out.indexOf(t.trim()) === -1) out.push(t.trim());
    });
    return out;
  }

  function textCell(post) {
    var td = cell("本文", "w span bodycell");
    var body = el("div", "body");
    body.textContent = post.text || "";
    var button = el("button", "copy");
    button.type = "button";
    button.textContent = "本文をコピー";
    button.addEventListener("click", function () { copyText(post.text || "", button); });
    td.append(body, button);
    return td;
  }

  function titleCell(post) {
    var td = cell("タイトル", "t span titlecell");
    var lines = titleLines(post);
    var box = el("div", "ogtitle");
    if (!lines.length) {
      box.textContent = "—";
      box.classList.add("mut");
      td.appendChild(box);
      return td;
    }
    lines.forEach(function (t) {
      var line = el("div", "ogline");
      line.textContent = t;
      box.appendChild(line);
    });
    var button = el("button", "copy");
    button.type = "button";
    button.textContent = "タイトルをコピー";
    button.addEventListener("click", function () { copyText(lines.join("\n"), button); });
    td.append(box, button);
    return td;
  }

  function linkCell(post) {
    var td = cell("投稿", "span");
    var href = xHref(post.url);
    if (href) {
      var a = document.createElement("a");
      a.className = "xbtn";
      a.href = href;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = "Xで開く";
      td.appendChild(a);
    }
    var links = gofileLinks(post);
    var titles = (post.gofile_titles && typeof post.gofile_titles === "object" && !Array.isArray(post.gofile_titles))
      ? post.gofile_titles : {};
    links.forEach(function (url, i) {
      var g = document.createElement("a");
      g.className = "xbtn gbtn";
      g.href = url;
      g.target = "_blank";
      g.rel = "noopener noreferrer nofollow";
      g.textContent = "gofileを開く" + (links.length > 1 ? (i + 1) : "");
      if (typeof titles[url] === "string" && titles[url]) g.title = titles[url];
      td.appendChild(g);
    });
    if (!href && !links.length) td.append("—");
    return td;
  }

  function table(rows) {
    var wrap = el("div", "tw");
    var tableEl = document.createElement("table");
    tableEl.className = "cz";
    var thead = document.createElement("thead");
    var hr = document.createElement("tr");
    var headers = [
      { key: "posted_at", label: "投稿日時", num: false },
      { key: null, label: "ユーザー" },
      { key: "impressions", label: "インプ", num: true },
      { key: "likes", label: "いいね", num: true },
      { key: null, label: "リポスト" },
      { key: null, label: "ブックマーク" },
      { key: null, label: "本文" },
      { key: null, label: "タイトル" },
      { key: null, label: "投稿" }
    ];
    headers.forEach(function (col) {
      var th = document.createElement("th");
      if (col.num) th.classList.add("n");
      if (col.key) {
        th.classList.add("sort");
        if (state.sort === col.key) th.classList.add("sorted");
        th.textContent = col.label + arrow(col.key);
        th.tabIndex = 0;
        th.addEventListener("click", function () { setSort(col.key); });
        th.addEventListener("keydown", function (event) {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            setSort(col.key);
          }
        });
      } else {
        th.textContent = col.label;
      }
      hr.appendChild(th);
    });
    thead.appendChild(hr);
    var tbody = document.createElement("tbody");
    rows.forEach(function (post) {
      var tr = document.createElement("tr");
      var when = cell("投稿日時", "when span");
      when.textContent = fmtWhen(post.posted_at);
      when.title = post.posted_at || "";
      tr.appendChild(when);
      tr.appendChild(userCell(post));
      ["impressions", "likes", "reposts", "bookmarks"].forEach(function (key, i) {
        var labels = ["インプ", "いいね", "リポスト", "ブックマーク"];
        var td = cell(labels[i], "n");
        td.textContent = fmtNum(post[key]);
        tr.appendChild(td);
      });
      tr.appendChild(textCell(post));
      tr.appendChild(titleCell(post));
      tr.appendChild(linkCell(post));
      tbody.appendChild(tr);
    });
    tableEl.append(thead, tbody);
    wrap.appendChild(tableEl);
    return wrap;
  }

  function emptyNote() {
    var box = el("div", "empty");
    var title = document.createElement("h2");
    if (!state.posts.length) {
      title.textContent = "まだ投稿はありません";
      var p = document.createElement("p");
      p.textContent = "1時間ごとに探しにいきます。gofile.io へのリンクがある日本語の投稿が、新しい順でここに並びます。見つけたアカウントの過去の投稿も集めます。";
      box.append(title, p);
    } else {
      title.textContent = "一致する投稿がありません";
      var q = document.createElement("p");
      q.textContent = "検索語を短くするか、消してみてください。";
      box.append(title, q);
    }
    return box;
  }

  function render() {
    meta();
    sortbar();
    var rows = state.posts.filter(matches).sort(compare);
    // Every matching entry is drawn. There is no page size.
    var shown = document.getElementById("shown");
    shown.textContent = state.q.trim()
      ? "全 " + fmtNum(state.posts.length) + " 件中 " + fmtNum(rows.length) + " 件"
      : "";
    var out = document.getElementById("out");
    out.textContent = "";
    out.appendChild(rows.length ? table(rows) : emptyNote());
  }

  document.getElementById("q").addEventListener("input", function (event) {
    state.q = event.target.value;
    render();
  });
  document.getElementById("top").addEventListener("click", function () {
    window.scrollTo({ top: 0, behavior: "smooth" });
  });

  fetch("data/gofile-feed.json", { cache: "no-store" })
    .then(function (res) {
      if (!res.ok) throw new Error(String(res.status));
      return res.json();
    })
    .then(function (data) {
      state.generatedAt = data && data.generated_at || "";
      state.posts = Array.isArray(data && data.posts) ? data.posts : [];
      state.count = Number.isFinite(Number(data && data.count)) ? Number(data.count) : state.posts.length;
      render();
    })
    .catch(function () {
      var out = document.getElementById("out");
      out.textContent = "";
      var box = el("div", "error");
      var title = document.createElement("h2");
      title.textContent = "フィードを読めませんでした";
      var p = document.createElement("p");
      p.textContent = "しばらくしてから開き直してください。";
      box.append(title, p);
      out.appendChild(box);
      document.getElementById("meta").textContent = "更新 —";
    });
})();
