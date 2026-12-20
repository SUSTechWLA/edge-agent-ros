"""SDD-174. Explicit open-category orders. No authority to dispatch or accept a report."""
import re

SERVICE = "mission.live"
PLUGIN = "trek.live-mission"
VERSION = "1.0.1"
STATE_VERSION = f"{PLUGIN}/{VERSION}"
_WORD = r"[\w\-]{1,32}"
_ORDER = re.compile(rf"(?:请)?检查所有「{_WORD}」(?:和「{_WORD}」){{0,7}}，异常时复核，低电回桩续办，最后返回汇报。?")
_EDIT = re.compile(rf"(追加检查|后续跳过区域)「({_WORD})」。?")


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def name(value):
    return type(value) is str and 0 < len(value) <= 72 and value.strip() == value and value.isprintable()


def parse(text):
    require(type(text) is str and _ORDER.fullmatch(text), "clarify_scope")
    labels = re.findall(r"「([^」]+)」", text)
    require(len(labels) == len(set(labels)), "duplicate_scope")
    return labels


def amendment(text):
    match = _EDIT.fullmatch(text) if type(text) is str else None
    require(match, "clarify_revision")
    return ("labels" if match[1] == "追加检查" else "exclude", match[2])
