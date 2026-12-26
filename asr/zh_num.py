# -*- coding: utf-8 -*-
"""中文数字读法：把 198 变成「一百九十八」，仅用于匹配键，不改变输出文字。"""

_D = "零一二三四五六七八九"
_U = ["", "十", "百", "千"]
_B = ["", "万", "亿"]
_CN = set(_D) | set("点十百千万亿")


def _four(n: int) -> str:
    out = ""
    zero = False
    for i in range(3, -1, -1):
        d = (n // (10 ** i)) % 10
        if d == 0:
            if out:
                zero = True
            continue
        if zero:
            out += "零"
            zero = False
        out += _D[d] + _U[i]
    return out


def cn_number(num: str) -> str:
    num = num.replace(",", "").replace("，", "")
    if not num:
        return ""
    if "." in num:
        a, _, b = num.partition(".")
        head = cn_number(a) if a else "零"
        tail = "".join(_D[int(c)] for c in b if c.isdigit())
        return head + "点" + tail
    if not num.isdigit():
        return num
    n = int(num)
    if n == 0:
        return "零"
    if len(num) <= 4:
        s = _four(n)
        if s.startswith("一十"):
            s = "十" + s[2:]
        return s
    groups = []
    while n > 0:
        groups.append(n % 10000)
        n //= 10000
    parts = []
    for idx in range(len(groups) - 1, -1, -1):
        g = groups[idx]
        if g == 0:
            if parts and not parts[-1].endswith("零"):
                parts.append("零")
            continue
        seg = _four(g)
        if parts and g < 1000 and not seg.startswith("零"):
            seg = "零" + seg
        parts.append(seg + (_B[idx] if idx < len(_B) else _B[-1]))
    return "".join(parts).rstrip("零")


def expand_key(chars):
    """字符序列 → (匹配键, 每个键字对应的原始字符下标)。数字按中文读法展开。"""
    out = []
    owner = []
    i = 0
    n = len(chars)
    while i < n:
        c = chars[i]
        if c.isdigit():
            j = i
            while j < n and (chars[j].isdigit() or
                             (chars[j] in ".,，" and j + 1 < n and chars[j + 1].isdigit())):
                j += 1
            run = "".join(chars[i:j])
            cn = cn_number(run)
            if cn and all(k in _CN for k in cn):
                for k in cn:
                    out.append(k)
                    owner.append(i)
            else:
                for k in range(i, j):
                    out.append(chars[k].lower())
                    owner.append(k)
            i = j
        else:
            out.append(c.lower())
            owner.append(i)
            i += 1
    return "".join(out), owner
