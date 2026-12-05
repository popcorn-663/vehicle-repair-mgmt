"""OA 单据链接与字段规范化工具."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def normalize_oa_doc_url(url: str | None) -> str:
    """将编辑态 OA 单据链接统一规范化为只读查看态."""
    if not url:
        return ""
    s = url.strip()
    parts = urlsplit(s)
    if not parts.scheme or not parts.netloc:
        return s
    query_pairs = parse_qsl(parts.query, keep_blank_values=True)
    changed = False
    new_pairs: list[tuple[str, str]] = []
    for k, v in query_pairs:
        kl, vl = k.lower(), v.lower()
        if (kl in ("mode", "action") and vl == "edit") or (kl == "edit" and vl in ("1", "true", "")):
            new_pairs.append(("mode", "view"))
            changed = True
        else:
            new_pairs.append((k, v))
    if not changed:
        return s
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(new_pairs), parts.fragment))


def strip_oa_domain_suffix(name: str | None) -> str:
    """清理 OA 用户名末尾的组织域后缀（如 `/org`）."""
    if not name:
        return ""
    return re.sub(r"/[A-Za-z0-9_-]+$", "", name.strip())
