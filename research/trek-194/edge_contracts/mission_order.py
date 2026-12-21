"""SDD-181. Whole-clause obligations shared by the planner, station and independent consumer."""
import hashlib
import json
import re
import unicodedata
from urllib.parse import urlsplit

from . import live_mission

VERSION = "1.0.0"
PARAMETERS = {"order": "string", "contract": "string"}
OUTCOMES = {"mission_candidate": "report"}
VERIFY = "verify.mission"

# Punctuation and classifier variants never expand the scope of a job.
_SCAN = re.compile(
    r"(?:请|请你|麻烦|帮我)?(?:检查|巡检|排查|核查)(?:所有的?|全部)(.{1,280}?),"
    r"(?:异常时复核|发现异常时复核|如有异常再复核|发现异常再复核|异常就复核),"
    r"(?:低电回桩续办|低电先回充再继续|电量不足先回充再继续|电量不足时回桩续办),"
    r"(?:最后返回汇报|最后回到起点汇报|最后回起点汇报|最后返回并汇报)")
_ROLE = re.compile(r"然后|到达|送到|返回|不要|别|禁止|等待|如果|除了|跳过|只查|除外|之后|仅限|先去|拍照|并且|不查|再去|不含|之外|除去|改去|检查|巡检|复核")
_HINT = re.compile(r"(?:异常.{0,5}复核|回桩续办|回充再继续|返回汇报|回到?起点汇报|"
                   r"(?:巡检|检查|排查|核查|查验)(?:每一?个|(?:所有|全部).{1,64}(?:和|、|以及|与|逐个|分别))|"
                   r"(?:去|从|到).{1,24}(?:取|拿|领取).{1,35}(?:送|交)[至到给])")
_SPLIT = re.compile(r"[;；](?:然后|接着|随后)?|(?<=汇报),(?:然后|接着|随后)")


def compatible(cap):
    """Restrict this particular tool contract to the trusted, local v1 transport."""
    try:
        url = urlsplit(cap["endpoint"])
        return (cap.get("version") == VERSION and cap.get("parameters") == PARAMETERS
                and cap.get("effect") == "idempotent" and cap.get("accepts_trace") is True
                and cap.get("outcomes") == OUTCOMES and not cap.get("draining")
                and cap.get("status") not in ("draining", "offline", "unavailable")
                and "_physical" not in cap and "_soft" not in cap
                and url.scheme == "http" and url.hostname == "127.0.0.1" and bool(url.port)
                and url.username is None and url.password is None and not url.fragment
                and url.path == "/mission" and not url.query)
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def _scan(text):
    m = _SCAN.fullmatch(text)
    if not m:
        return None
    names = []
    raw = m[1]
    # A separator inside a quoted label belongs to the label.
    while raw:
        token = re.fullmatch(r"(「[\w-]{1,32}」|(?:(?!以及|和|与)[\w-]){1,32})"
                             r"(?:(?:和|、|以及|与)(.+))?", raw.strip())
        if not token:
            raise ValueError("invalid_category_list")
        part, raw = token.groups()
        match = re.fullmatch(r"「([\w-]{1,32})」|([\w-]{1,32})", part)
        if not match or _ROLE.search(part):
            raise ValueError("ambiguous_category")
        label = match[1] or match[2]
        if match[2] and re.search(r"或|及|并|再|不|除|只|先|后|的|等|个|各|每|分别|同时", label):
            raise ValueError("clarify_category")
        names.append(label)
    canonical = "检查所有" + "和".join("「"+n+"」" for n in names) + "，异常时复核，低电回桩续办，最后返回汇报。"
    # The underlying engine has a bounded, nonduplicated collection contract.
    return dict(kind="inspect", labels=live_mission.parse(canonical), text=canonical)


def _floor(clause):
    # SDD-168 accepts these whole families, never an embedded phrase.
    canonical = clause.replace(",", "，") + "。"
    if re.fullmatch("先到前台，再为[甲乙]区建图，最后汇报当前位置。", canonical):
        return dict(kind="floor", family="survey", text=canonical)
    if canonical == "找出本层所有标志，逐个确认后返回起点并汇报。":
        return dict(kind="floor", family="search", text=canonical)
    if "门口" in canonical or "门外" in canonical:
        from .open_floor import parse_order
        try:
            category = parse_order(canonical)["category"]
        except ValueError:
            return None
        return dict(kind="floor", family="inspect", text=canonical, category=category)


def compile_order(text, *, skill=None, floor=True):
    """Return an ordered set of complete proposals, None for unrelated requests."""
    if type(text) is not str or not 0 < len(text) <= 4096:
        raise ValueError("order_size")
    parts = _SPLIT.split(unicodedata.normalize("NFKC", text.strip()))
    result = []
    for part in parts:
        clause = part.strip().removesuffix("。").strip()
        item = _scan(clause) or (_floor(clause) if floor else None)
        if not item and re.search(r"(?:取|拿|领取).{1,35}(?:送|交)[至到给]", clause):
            from .courier import parse
            details = parse(clause.replace(",", "，"))
            item = dict(kind="deliver", text=clause.replace(",", "，"), details=details)
        if not item and skill and any(t in clause for t in ("，", ",", "；", ";")):
            from .mission_induction import resolve
            proposal = resolve(part.strip(), *skill)
            if proposal:
                item = _scan(unicodedata.normalize("NFKC", proposal).removesuffix("。"))
                if not item:
                    raise ValueError("unknown_induction")
                item["approved"] = skill[1]
        result.append(item)
    if not any(result) and not _HINT.search(text):
        return None
    if not all(result) or len(result) > 8:
        raise ValueError("incomplete_mission")
    return result


def arguments(text, orders, index):
    return dict(order=text, contract=f"{index}/" + digest([VERSION, text, orders, index]))
