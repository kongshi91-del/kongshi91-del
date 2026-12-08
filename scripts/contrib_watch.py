"""开源贡献监视器。

拉取三类数据：
  1. 我在别人仓库提的 PR（是否合并）；
  2. 我在别人仓库提的 issue；
  3. 目标仓库里适合新手的开放 issue（good first issue / help wanted / documentation，且无人认领）。

输出：
  --readme PATH   把 README 里 <!--CONTRIB:START--> 与 <!--CONTRIB:END--> 之间替换成最新表格
  --svg DIR       生成 contrib-light.svg / contrib-dark.svg 两张进度卡
  --state PATH    与上次快照对比，打印"有什么变化"的日报，并写回新快照
  --fixture PATH  离线模式：从 JSON 读数据，不联网（测试用）

只用标准库。环境变量 GITHUB_TOKEN 可选（有则额度更高）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html import escape
from pathlib import Path

API = "https://api.github.com"
START = "<!--CONTRIB:START-->"
END = "<!--CONTRIB:END-->"


# ---------------------------------------------------------------- fetch

def _get(path: str) -> dict:
    # 只用匿名请求：Actions 自带的 GITHUB_TOKEN 搜不到别人的仓库（403，且会漏数据）。
    # 想要更高额度可设 CONTRIB_WATCH_TOKEN（个人令牌），它对公开仓库的搜索是完整的。
    headers = {"User-Agent": "contrib-watch", "Accept": "application/vnd.github+json"}
    token = os.environ.get("CONTRIB_WATCH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(API + path, headers=headers)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=30) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as err:
            # 403/429 = 限流：搜索接口匿名额度是每分钟 10 次，等到窗口重置再试
            if err.code not in (403, 429) or attempt == 3:
                raise
            reset = err.headers.get("X-RateLimit-Reset")
            wait = int(err.headers.get("Retry-After") or 0) or (
                max(1, int(reset) - int(time.time()) + 1) if reset else 20)
            time.sleep(min(wait, 65))
        except (urllib.error.URLError, TimeoutError):
            if attempt == 3:
                raise
            time.sleep(3 * (attempt + 1))
    raise AssertionError("unreachable")


def _search(query: str, per_page: int = 50, sort: str = "updated") -> list[dict]:
    q = urllib.parse.quote(query)
    return _get(f"/search/issues?q={q}&per_page={per_page}&sort={sort}&order=desc")["items"]


def _repo_of(item: dict) -> str:
    return item["repository_url"].split("/repos/", 1)[1]


def _slim(item: dict) -> dict:
    pr = item.get("pull_request") or {}
    return {
        "url": item["html_url"],
        "repo": _repo_of(item),
        "number": item["number"],
        "title": item["title"],
        "state": item["state"],
        "merged": bool(pr.get("merged_at")),
        "is_pr": "pull_request" in item,
        "comments": item.get("comments", 0),
        "updated_at": item.get("updated_at", ""),
    }


def fetch(cfg: dict) -> dict:
    user = cfg["user"]
    prs = [_slim(i) for i in _search(f"author:{user} is:pr -user:{user}")]
    issues = [_slim(i) for i in _search(f"author:{user} is:issue -user:{user}")]
    labels = ",".join(f'"{name}"' for name in cfg.get("labels", []))
    candidates = []
    for repo in cfg.get("targets", []):
        limit = cfg.get("max_candidates", 5)
        # -linked:pr + 评论少：排除已经有人提 PR 或排队认领的（crewAI #8071 就是 5 人认领、8 个 PR）
        found = _search(f"repo:{repo} is:issue is:open no:assignee -linked:pr comments:<3 label:{labels}",
                        per_page=limit, sort="created")
        labeled = bool(found)
        if not found:
            # 仓库没有带新手标签的开放 issue 时：退而求其次，找没人认领、也没有关联 PR 的
            found = _search(f"repo:{repo} is:issue is:open no:assignee -linked:pr", per_page=limit, sort="created")
        candidates.extend({**_slim(i), "labeled": labeled} for i in found)
    return {"prs": prs, "issues": issues, "candidates": candidates}


# ---------------------------------------------------------------- stats

def stats(data: dict) -> dict:
    merged = [p for p in data["prs"] if p["merged"]]
    return {
        "merged": len(merged),
        "open_prs": sum(1 for p in data["prs"] if p["state"] == "open"),
        "issues": len(data["issues"]),
        "repos": len({p["repo"] for p in merged}),
        "candidates": len(data["candidates"]),
    }


def stage(s: dict) -> tuple[int, str]:
    """返回 (已完成的台阶数 0-3, 下一步建议)。"""
    if s["merged"]:
        return 3, "已经是贡献者了，继续挑下一条 issue"
    if s["open_prs"]:
        return 2, "PR 在审，留意 review 意见并及时回复"
    if s["issues"]:
        return 1, "从下面的候选 issue 里挑一条，提第一个 PR"
    return 0, "从下面的候选 issue 里挑一条，先在 issue 下留言认领，再提第一个 PR"


# ---------------------------------------------------------------- render

def _status(item: dict) -> str:
    if item["is_pr"]:
        if item["merged"]:
            return "✅ 已合并"
        return "🟢 审核中" if item["state"] == "open" else "⚪ 已关闭"
    return "🟢 开放" if item["state"] == "open" else "⚪ 已关闭"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _short(title: str, limit: int = 48) -> str:
    return title if len(title) <= limit else title[: limit - 1] + "…"


def render_section(data: dict) -> str:
    s = stats(data)
    done, hint = stage(s)
    lines = [
        START,
        "<picture>",
        '  <source media="(prefers-color-scheme: dark)" srcset="assets/contrib-dark.svg">',
        '  <img alt="开源贡献进度" src="assets/contrib-light.svg" width="560">',
        "</picture>",
        "",
        f"**下一步**：{hint}",
        "",
    ]
    mine = sorted(data["prs"] + data["issues"], key=lambda i: i["updated_at"], reverse=True)
    if mine:
        lines += ["| 状态 | 类型 | 仓库 | 标题 |", "| --- | --- | --- | --- |"]
        for item in mine[:10]:
            kind = "PR" if item["is_pr"] else "Issue"
            title = _cell(_short(item["title"]))
            lines.append(f"| {_status(item)} | {kind} | `{item['repo']}` | [{title}]({item['url']}) |")
    else:
        lines.append("_还没有对外部仓库的 PR 或 issue。_")
    lines.append(END)
    return "\n".join(lines)


def update_readme(text: str, section: str) -> str:
    pattern = re.compile(re.escape(START) + r".*?" + re.escape(END), re.S)
    if not pattern.search(text):
        raise ValueError("README 里缺少 CONTRIB 标记")
    return pattern.sub(lambda _: section, text, count=1)


THEMES = {
    "light": {"bg": "#ffffff", "border": "#d0d7de", "fg": "#1f2328", "muted": "#59636e",
              "accent": "#1a7f37", "track": "#eaeef2"},
    "dark": {"bg": "#0d1117", "border": "#30363d", "fg": "#e6edf3", "muted": "#9198a1",
             "accent": "#3fb950", "track": "#21262d"},
}


def render_svg(data: dict, theme: str) -> str:
    c = THEMES[theme]
    s = stats(data)
    done, _ = stage(s)
    steps = ["提 issue", "提 PR", "PR 被合并"]
    numbers = [("已合并 PR", s["merged"]), ("审核中 PR", s["open_prs"]),
               ("提过 issue", s["issues"]), ("候选 issue", s["candidates"])]
    font = "font-family=\"-apple-system,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif\""
    out = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="560" height="170" viewBox="0 0 560 170">',
        f'<rect x="0.5" y="0.5" width="559" height="169" rx="10" fill="{c["bg"]}" stroke="{c["border"]}"/>',
        f'<text x="24" y="36" {font} font-size="16" font-weight="600" fill="{c["fg"]}">开源贡献进度</text>',
    ]
    # 三级台阶
    x0, width, y = 24, 512, 62
    out.append(f'<rect x="{x0}" y="{y}" width="{width}" height="6" rx="3" fill="{c["track"]}"/>')
    filled = width * done / len(steps)
    if filled:
        out.append(f'<rect x="{x0}" y="{y}" width="{filled:.0f}" height="6" rx="3" fill="{c["accent"]}"/>')
    for i, label in enumerate(steps):
        cx = x0 + width * (i + 1) / len(steps)
        reached = i < done
        out.append(f'<circle cx="{cx:.0f}" cy="{y + 3}" r="7" fill="{c["accent"] if reached else c["track"]}" '
                   f'stroke="{c["bg"]}" stroke-width="2"/>')
        anchor = "end" if i == len(steps) - 1 else "middle"
        out.append(f'<text x="{cx:.0f}" y="{y + 26}" text-anchor="{anchor}" {font} font-size="12" '
                   f'fill="{c["fg"] if reached else c["muted"]}">{escape(label)}</text>')
    # 四个数字
    for i, (label, value) in enumerate(numbers):
        x = 24 + i * 132
        out.append(f'<text x="{x}" y="132" {font} font-size="26" font-weight="600" fill="{c["fg"]}">{value}</text>')
        out.append(f'<text x="{x}" y="152" {font} font-size="12" fill="{c["muted"]}">{escape(label)}</text>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- diff

def snapshot(data: dict) -> dict:
    snap = {}
    for group in ("prs", "issues", "candidates"):
        for item in data[group]:
            snap[item["url"]] = {"group": group, "state": item["state"], "merged": item["merged"],
                                 "comments": item["comments"], "title": item["title"]}
    return snap


def diff(old: dict, new: dict) -> list[str]:
    events = []
    for url, now in new.items():
        before = old.get(url)
        title = _short(now["title"], 60)
        if before is None:
            if now["group"] == "candidates":
                events.append(f"🆕 新候选 issue：{title} {url}")
            else:
                events.append(f"🆕 新记录：{title} {url}")
            continue
        if now["merged"] and not before["merged"]:
            events.append(f"🎉 PR 已合并：{title} {url}")
        elif now["state"] != before["state"]:
            events.append(f"🔄 状态 {before['state']} → {now['state']}：{title} {url}")
        if now["group"] != "candidates" and now["comments"] > before["comments"]:
            events.append(f"💬 新评论 +{now['comments'] - before['comments']}：{title} {url}")
    return events


def digest(data: dict, events: list[str]) -> str:
    s = stats(data)
    done, hint = stage(s)
    lines = [f"# 贡献日报", "",
             f"台阶 {done}/3 · 已合并 PR {s['merged']} · 审核中 PR {s['open_prs']} · "
             f"提过 issue {s['issues']} · 候选 issue {s['candidates']}",
             f"下一步：{hint}", "", "## 变化"]
    lines += [f"- {e}" for e in events] or ["- 无变化"]
    if data["candidates"]:
        lines += ["", "## 可以认领的 issue"]
        lines += ["（标 ⚠ 的不是维护者标记的新手 issue，动手前先在 issue 下问一句是否欢迎 PR）"]
        lines += [f"- {'' if c.get('labeled', True) else '⚠ '}`{c['repo']}` #{c['number']} "
                  f"{_short(c['title'], 70)} {c['url']}" for c in data["candidates"]]
    return "\n".join(lines)


# ---------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="开源贡献监视器")
    ap.add_argument("--config", default=str(Path(__file__).resolve().parent.parent / "watch.json"))
    ap.add_argument("--fixture")
    ap.add_argument("--readme")
    ap.add_argument("--svg")
    ap.add_argument("--state")
    args = ap.parse_args(argv)

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    if args.fixture:
        data = json.loads(Path(args.fixture).read_text(encoding="utf-8"))
    else:
        data = fetch(cfg)

    if args.readme:
        path = Path(args.readme)
        path.write_text(update_readme(path.read_text(encoding="utf-8"), render_section(data)),
                        encoding="utf-8", newline="\n")
    if args.svg:
        out = Path(args.svg)
        out.mkdir(parents=True, exist_ok=True)
        for theme in THEMES:
            (out / f"contrib-{theme}.svg").write_text(render_svg(data, theme), encoding="utf-8", newline="\n")

    events: list[str] = []
    new_snap = snapshot(data)
    if args.state:
        state_path = Path(args.state)
        old_snap = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
        events = diff(old_snap, new_snap) if old_snap else []
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(new_snap, ensure_ascii=False, indent=1), encoding="utf-8")
    print(digest(data, events))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
