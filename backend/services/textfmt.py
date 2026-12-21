"""文本处理：Markdown 子集转 HTML、平台格式规则适配、字数与差异计算。"""
from __future__ import annotations

import html as html_lib
import re
from typing import Any

# ---------------------------------------------------------------- markdown

_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_IMG = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_BOLD = re.compile(r"\*\*([^*\n]+)\*\*")
_ITALIC = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")


def _inline(text: str) -> str:
    text = html_lib.escape(text, quote=False)
    text = _INLINE_CODE.sub(r"<code>\1</code>", text)
    text = _IMG.sub(lambda m: f'<img src="{m.group(2)}" alt="{m.group(1)}">', text)
    text = _LINK.sub(lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>', text)
    text = _BOLD.sub(r"<strong>\1</strong>", text)
    text = _ITALIC.sub(r"<em>\1</em>", text)
    return text


def md_to_html(md: str) -> str:
    """将 Markdown 子集转换为语义化 HTML（不引入第三方依赖）。"""
    if not md:
        return ""
    lines = md.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    buf: list[str] = []
    list_type: str | None = None
    in_code = False
    code_buf: list[str] = []

    def flush_para() -> None:
        nonlocal buf
        if buf:
            joined = "<br>".join(_inline(x) for x in buf)
            out.append(f"<p>{joined}</p>")
            buf = []

    def close_list() -> None:
        nonlocal list_type
        if list_type:
            out.append(f"</{list_type}>")
            list_type = None

    for raw in lines:
        line = raw.rstrip()
        stripped = line.strip()

        if stripped.startswith("```"):
            if in_code:
                out.append("<pre><code>" + html_lib.escape("\n".join(code_buf)) + "</code></pre>")
                code_buf, in_code = [], False
            else:
                flush_para(); close_list()
                in_code = True
            continue
        if in_code:
            code_buf.append(raw)
            continue

        if not stripped:
            flush_para(); close_list()
            continue

        m = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if m:
            flush_para(); close_list()
            level = len(m.group(1))
            out.append(f"<h{level}>{_inline(m.group(2).strip())}</h{level}>")
            continue

        if re.match(r"^(-{3,}|\*{3,}|_{3,})$", stripped):
            flush_para(); close_list()
            out.append("<hr>")
            continue

        if stripped.startswith(">"):
            flush_para(); close_list()
            out.append(f"<blockquote><p>{_inline(stripped.lstrip('> ').strip())}</p></blockquote>")
            continue

        m = re.match(r"^[-*+]\s+(.*)$", stripped)
        if m:
            flush_para()
            if list_type != "ul":
                close_list(); out.append("<ul>"); list_type = "ul"
            out.append(f"<li>{_inline(m.group(1).strip())}</li>")
            continue

        m = re.match(r"^\d+[.、]\s+(.*)$", stripped)
        if m:
            flush_para()
            if list_type != "ol":
                close_list(); out.append("<ol>"); list_type = "ol"
            out.append(f"<li>{_inline(m.group(1).strip())}</li>")
            continue

        # 独立图片行
        if re.match(r"^!\[[^\]]*\]\([^)]+\)$", stripped):
            flush_para(); close_list()
            out.append(_inline(stripped))
            continue

        close_list()
        buf.append(stripped)

    flush_para(); close_list()
    if in_code and code_buf:
        out.append("<pre><code>" + html_lib.escape("\n".join(code_buf)) + "</code></pre>")
    return "\n".join(out)


def html_to_text(html: str) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", html, flags=re.S | re.I)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</(p|div|h[1-6]|li|blockquote)>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html_lib.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def char_count(text: str) -> int:
    return len(re.sub(r"\s", "", text or ""))


def strip_tags_fragment(fragment: str) -> str:
    return html_lib.unescape(re.sub(r"<[^>]+>", "", fragment or ""))


# ---------------------------------------------------------------- 平台规则

def _truncate_at_punct(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for punct in ("。", "！", "？", "；", "，", "、", ".", "!", "?", ";", ",", " "):
        idx = cut.rfind(punct)
        if idx >= limit * 0.6:
            return cut[: idx + (0 if punct in "，、, " else 1)].strip()
    return cut.rstrip()


def apply_rules(
    title: str,
    body_md: str,
    summary: str,
    tags: list[str],
    rules: dict[str, Any],
) -> dict[str, Any]:
    """按平台规则调整标题/摘要/正文，并返回结构化告警。"""
    warnings: list[dict[str, str]] = []
    body_html = md_to_html(body_md)

    # 标题
    title = (title or "").strip().replace("\n", " ")
    t_max = int(rules.get("title_max") or 0)
    t_min = int(rules.get("title_min") or 0)
    if t_max and len(title) > t_max:
        new_title = _truncate_at_punct(title, t_max)
        warnings.append({
            "level": "warn",
            "field": "title",
            "message": f"标题超出平台上限 {t_max} 字，已截断（原 {len(title)} 字）",
        })
        title = new_title
    if t_min and len(title) < t_min:
        warnings.append({
            "level": "warn",
            "field": "title",
            "message": f"标题仅 {len(title)} 字，低于平台建议下限 {t_min} 字",
        })

    # 正文长度
    body_chars = char_count(html_to_text(body_html))
    b_max = int(rules.get("body_max_chars") or 0)
    if b_max and body_chars > b_max:
        warnings.append({
            "level": "error",
            "field": "body",
            "message": f"正文 {body_chars} 字，超出平台上限 {b_max} 字，需精简",
        })

    # 外链处理
    if rules.get("strip_external_links"):
        def _unlink(m: re.Match) -> str:
            href, inner = m.group(1), m.group(2)
            if re.match(r"^(https?:)?//", href):
                return inner
            return m.group(0)

        before = body_html
        body_html = re.sub(r'<a\s+href="([^"]*)"[^>]*>(.*?)</a>', _unlink, body_html, flags=re.S)
        if before != body_html:
            warnings.append({
                "level": "info",
                "field": "body",
                "message": "平台不支持外部链接，已转为纯文本",
            })

    # 标题层级映射
    for src, dst in (rules.get("heading_map") or {}).items():
        body_html = re.sub(rf"<{src}(\s[^>]*)?>", f"<{dst}\\1>", body_html)
        body_html = body_html.replace(f"</{src}>", f"</{dst}>")

    # 图片数量
    imgs = re.findall(r"<img\s", body_html)
    max_img = int(rules.get("max_images") or 0)
    if max_img and len(imgs) > max_img:
        warnings.append({
            "level": "warn",
            "field": "images",
            "message": f"正文含 {len(imgs)} 张图片，超出平台上限 {max_img} 张，发布时仅插入前 {max_img} 张",
        })
    min_img = int(rules.get("min_images") or 0)
    if min_img and len(imgs) < min_img:
        warnings.append({
            "level": "warn",
            "field": "images",
            "message": f"平台建议至少 {min_img} 张配图，当前 {len(imgs)} 张",
        })

    # 摘要
    summary = (summary or "").strip()
    s_max = int(rules.get("summary_max") or 0)
    if s_max and not summary:
        plain = html_to_text(body_html)
        summary = _truncate_at_punct(plain[: s_max * 2], s_max)
    if s_max and len(summary) > s_max:
        summary = _truncate_at_punct(summary, s_max)
        warnings.append({
            "level": "info",
            "field": "summary",
            "message": f"摘要已按平台上限截断至 {s_max} 字",
        })

    # 标签
    tags = [t.strip().lstrip("#") for t in (tags or []) if t and t.strip()]
    tmin, tmax = int(rules.get("tags_min") or 0), int(rules.get("tags_max") or 0)
    if tmax and len(tags) > tmax:
        tags = tags[:tmax]
    if tmin and len(tags) < tmin:
        warnings.append({
            "level": "warn",
            "field": "tags",
            "message": f"建议添加 {tmin}-{tmax or tmin} 个标签，当前 {len(tags)} 个",
        })

    return {
        "title": title,
        "summary": summary,
        "tags": tags,
        "body_html": body_html,
        "body_chars": body_chars,
        "image_count": min(len(imgs), max_img) if max_img else len(imgs),
        "warnings": warnings,
    }


def compliance_scan(text: str) -> list[dict[str, str]]:
    """轻量合规预检（本地规则，不替代平台审核）。"""
    issues: list[dict[str, str]] = []
    patterns = [
        (r"(全国第一|行业第一|销量第一|排名第一|全网第一|第一品牌|最先进|最高端|最便宜|最好用|顶级|唯一|绝对|100%|永久)", "绝对化用语，易触发广告法风险"),
        (r"(包治|根治|药到病除|无副作用|治愈率)", "医疗功效断言风险"),
        (r"(稳赚|保本|稳赚不赔|年化收益\s*\d+%|内部消息|必涨)", "金融承诺/荐股风险"),
        (r"(加微信|私信我|扫码领|免费领取)", "站外引流表述，部分平台限制"),
        (r"(国家级|世界级|最高级|首个|独家首发)", "极限用语风险"),
    ]
    for pat, reason in patterns:
        for m in re.finditer(pat, text or ""):
            issues.append({"word": m.group(1), "reason": reason})
            if len(issues) >= 8:
                return issues
    return issues
