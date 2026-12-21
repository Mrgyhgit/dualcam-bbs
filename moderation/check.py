# -*- coding: utf-8 -*-
"""
车友社区服务端审核（GitHub Actions 版）

触发：新 issue / issue 被编辑 / 新评论。
动作：
  - 命中辱骂词      → 打 blocked 标签 + 评论告知 + 关闭 issue（评论则直接删除）
  - 命中广告/引流   → 打 review 标签 + 评论提醒，保留待人工处理
  - 留手机号/微信   → 打 review 标签
词库：moderation/words.txt（和你 App 内置的那份同源，改这里即刻生效，不用发版）
App 端会把带 blocked 标签的帖子直接过滤掉，所以被拦的帖子用户看不到。
"""
import json
import os
import re
import sys
import urllib.request

TOKEN = os.environ.get("GH_TOKEN", "")
REPO = os.environ.get("REPO", "")
EVENT = os.environ.get("EVENT", "")
NUMBER = os.environ.get("ISSUE_NUMBER", "")
TITLE = os.environ.get("ISSUE_TITLE", "") or ""
BODY = os.environ.get("ISSUE_BODY", "") or ""
COMMENT = os.environ.get("COMMENT_BODY", "") or ""
COMMENT_ID = os.environ.get("COMMENT_ID", "") or ""
IS_PR = (os.environ.get("IS_PR", "") or "").lower() == "true"
API = "https://api.github.com"


def api(path, method="GET", payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Authorization", "Bearer " + TOKEN)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    req.add_header("User-Agent", "DualCamModeration/1.0")
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            raw = r.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else {}
    except Exception as e:
        print("API %s %s 失败: %s" % (method, path, e))
        return None


def load_words():
    abuse, ad = [], []
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "words.txt")
    if not os.path.exists(path):
        return abuse, ad
    with open(path, encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith("#") or "|" not in s:
                continue
            kind, word = s.split("|", 1)
            word = norm(word)
            if len(word) < 2:
                continue
            (abuse if kind.strip().lower() == "abuse" else ad).append(word)
    return abuse, ad


def load_blocked():
    """封禁名单：被封的人发什么都被关掉（应用层封号，不动他的 GitHub 账号）"""
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "blocked_users.txt")
    users = set()
    if not os.path.exists(path):
        return users
    with open(path, encoding="utf-8") as f:
        for line in f:
            s = line.strip().lower()
            if s and not s.startswith("#"):
                users.add(s)
    return users


def norm(s):
    """小写、全角转半角、只留中英文数字，防「傻*逼」「傻 逼」绕过"""
    out = []
    for ch in s:
        o = ord(ch)
        if 0xFF01 <= o <= 0xFF5E:
            ch = chr(o - 0xFEE0)
        elif o in (0x3000, 0x200B, 0x200C, 0x200D, 0xFEFF):
            continue
        if ch.isalnum() or ("\u4e00" <= ch <= "\u9fff"):
            out.append(ch.lower())
    return "".join(out)


def ensure_label(name, color, desc):
    api("/repos/%s/labels" % REPO, "POST",
        {"name": name, "color": color, "description": desc})


def add_label(name):
    api("/repos/%s/issues/%s/labels" % (REPO, NUMBER), "POST", {"labels": [name]})


def main():
    if IS_PR:
        print("PR，跳过")
        return
    abuse, ad = load_words()
    blocked = load_blocked()
    # 评论事件里 AUTHOR 是楼主，真正发言的是 COMMENT_AUTHOR，必须分开判
    if EVENT == "issue_comment":
        author = (os.environ.get("COMMENT_AUTHOR", "") or "").strip().lower()
    else:
        author = (os.environ.get("AUTHOR", "") or "").strip().lower()
    banned = author in blocked
    if banned:
        print("作者 %s 在封禁名单里" % author)

    if EVENT == "issue_comment":
        text = COMMENT
        target = "comment"
    else:
        text = (TITLE + " " + BODY)
        target = "issue"

    n = norm(text)
    if not n:
        print("空内容，跳过")
        return

    hit_abuse = next((w for w in abuse if w in n), None)
    hit_ad = next((w for w in ad if w in n), None)
    has_phone = re.search(r"1[3-9]\d{9}", n) is not None
    has_wx = any(k in text for k in ("微信", "加vx", "加VX", "vx:", "wx:", "QQ群", "扣扣"))

    print("abuse=%s ad=%s phone=%s wx=%s target=%s" % (hit_abuse, hit_ad, has_phone, has_wx, target))

    if target == "comment":
        if banned:
            if COMMENT_ID:
                api("/repos/%s/issues/comments/%s" % (REPO, COMMENT_ID), "DELETE")
            api("/repos/%s/issues/%s/comments" % (REPO, NUMBER), "POST",
                {"body": "该账号已被限制在社区发言，评论已删除。"})
            print("封禁账号的评论已删除")
        elif hit_abuse:
            if COMMENT_ID:
                api("/repos/%s/issues/comments/%s" % (REPO, COMMENT_ID), "DELETE")
            api("/repos/%s/issues/%s/comments" % (REPO, NUMBER), "POST",
                {"body": "该评论含辱骂/人身攻击，已被自动删除。请友善交流。"})
            print("辱骂评论已删除")
        elif hit_ad or has_wx:
            api("/repos/%s/issues/%s/comments" % (REPO, NUMBER), "POST",
                {"body": "该评论疑似广告/引流，已标记待人工审核。"})
            add_label("review")
            print("广告评论已标记 review")
        return

    # 新帖 / 编辑帖子
    if banned:
        add_label("blocked")
        api("/repos/%s/issues/%s/comments" % (REPO, NUMBER), "POST",
            {"body": "该账号已被限制在社区发言，本帖已关闭。\n\n这只影响 App 内的社区交流，不影响你的 GitHub 账号。"})
        api("/repos/%s/issues/%s" % (REPO, NUMBER), "PATCH", {"state": "closed"})
        print("封禁账号的帖子已关闭")
        return

    if hit_abuse:
        add_label("blocked")
        api("/repos/%s/issues/%s/comments" % (REPO, NUMBER), "POST",
            {"body": "本帖含辱骂/人身攻击内容（命中：%s），已自动关闭，别人看不到。\n\n如有误判，请联系社区管理员。" % hit_abuse})
        api("/repos/%s/issues/%s" % (REPO, NUMBER), "PATCH", {"state": "closed"})
        print("辱骂帖已关闭并打 blocked")
        return

    if hit_ad or has_phone or has_wx:
        add_label("review")
        api("/repos/%s/issues/%s/comments" % (REPO, NUMBER), "POST",
            {"body": "本帖疑似广告/引流（命中：%s），已标记待人工审核。" % (hit_ad or ("手机号" if has_phone else "联系方式"))})
        print("广告帖已标记 review")


if __name__ == "__main__":
    try:
        ensure_label("blocked", "b60205", "自动审核拦截，App 端不展示")
        ensure_label("review", "fbca04", "疑似广告/引流，待人工审核")
    except Exception as e:
        print("建标签失败: %s" % e)
    main()
