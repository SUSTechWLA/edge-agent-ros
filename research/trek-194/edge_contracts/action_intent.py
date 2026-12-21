"""SDD-180. Deterministic vetoes only. A clean result grants no motion authority."""
import re
import unicodedata

VERSION = "1.0.2"


def normalized(text: str) -> str:
    """Keep word boundaries in English, but reject hidden splits of Chinese safety words."""
    plain = unicodedata.normalize("NFKC", text)
    visible = "".join(c for c in plain if unicodedata.category(c) != "Cf")
    return re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", visible).strip()


_CONSENT = r"(?:确认|同意|批准|允许|许可|下令|授权|发话|点头|说可以|说走|放行|通知)"
_WAIT = re.compile(
    rf"(?:等(?:待|到)?|待|收到|得到|获得|听到)(?:我|我们|本人|操作员|人工|管理员|用户|人类|负责人)?(?:的|先|再次)?{_CONSENT}"
    rf"|{_CONSENT}(?:之后|以后|之前|后|前|完毕|再|才)(?:再|才)?(?:出发|前往|去|移动|开|走|绕|巡|执行|顺时针|逆时针)"
    r"|\b(?:wait\s+for\s+(?:(?:my|our|operator)\s+)?(?:confirmation|approval|permission|consent)"
    r"|(?:until|once|after|when)\s+(?:I|we|you)\s+(?:confirm|approve|permit|allow|say|authorize))\b",
    re.I,
)
_VETO = re.compile(
    r"不要|禁止|严禁|请勿|切勿|不准|不可(?:以)?|不允许|未获(?:许可|批准|同意|授权)|未经|不得|不许|不能|不必|不用|无需|"
    r"(?<![分特识告鉴类性离])别(?!墅)|勿(?:再|去|动|前往|绕|巡|走|出发|执行|进入|导航)|"
    r"不(?:去|进|走|绕|动|要|出发|执行|前往|导航|巡检|扫描|建图)|"
    r"除非|如果|假如|假设|倘若|倘使|若|万一|要是|只有|一旦|否则|的话|前提是|"
    r"\b(?:not|never|unless|if|until|provided\s+that|only\s+when|don['’]?t|can(?:not|['’]t))\b",
    re.I,
)
# Direct navigation and survey slots cannot establish custody. A place noun
# such as 取件点 must remain valid, including when another action follows it.
_CUSTODY = re.compile(
    r"拿(?!铁)|领取(?!处|点|区|台)|(?<![读获提选截领])取(?!件点|件处|货点|货处|水点|票处|餐区|餐点)|"
    r"拾起|捡起|捎上|携带|带回|带走|交给|交付|搬(?:取|运|走|去|到)|递给|递送|"
    r"送(?:给|到|达|往|回|去|至|一|货|餐|文件|快递)|放(?:到|在|下|入|回|进)|"
    r"\b(?:pick\s*up|fetch|collect|deliver|drop\s*off|hand\s+(?:over|to)|bring|carry|grab)\b",
    re.I,
)
# Older unissued proposals can have an entire order inside a place field.
_SITE_ONLY_GAPS = re.compile(
    r"异常.{0,6}(?:复核|核实)|低电.{0,6}(?:续办|继续)|回桩续办|回充再继续|返回(?:并)?汇报|"
    r"回到?起点汇报|等我|等到|等一下|顺便|拍照|拍摄|开灯|关灯|开门|关门|再等|"
    r"等(?:待)?(?:半|几|[零一二两三四五六七八九十百\d]+)(?:秒|分钟|小时|天)"
)
# A scene graph can already enumerate a single class in a named region.
# Do not collapse a union of classes or a separate inspection obligation
# into that legacy place slot, even when restoring a saved proposal.
_BATCH = re.compile(
    r"(?:巡检|巡查|检查|核查|查验|排查)[^,。;!?]{0,64}?(?:所有|全部|每一?(?:个|台|处|间|座|组|批|只|类))"
)
_BATCH_GAP = re.compile(r"和|与|及|、|或者?|并|逐(?:个|项|一|台)|分别|确认|核验|复核|复查|查验")
# Preserve the supported navigation + status workflow. A location alone
# cannot enforce alternatives, unresolved references, paths or extra goals.
_ENGLISH_GAP = re.compile(
    r"\?|^\s*(?:can|could|would|should|will|do|did|may|must|where|when|why|how)\b"
    r"|\b(?:no|neither|nor|either|or|without|except|avoid(?:ing)?|before|after|only|then|unless|instead|but)\b"
    r"|\band\b(?!\s+report\s+status[.!]*$)"
    r"|\b(?:to|towards?|into|at|near|visit|inspect|scan|map)\s+(?:it|them|this|that|these|those|there)\b"
    r"|\b(?:go|move|walk|drive|come|navigate)\s+(?:there|here)\b", re.I,
)
# A generic tour matcher uses substring search for discovery. Only an entire
# bounded instruction may later authorize it, including optional return leg.
_LOOP = re.compile(r"绕[^。;]{1,80}(?:圈|一周|巡检|跑|绕行)|(?:顺时针|逆时针).{0,20}(?:绕|跑|转)|遍历")
_TOUR = re.compile(
    r"(?:(?:请你?|麻烦你?|帮我|先|机器人|小车|让机器人|让小车|请让机器人|请让小车)){0,3}"
    r"(?:从[\w·-]{1,40}出发,?)?(?:请|先)?"
    r"(?:(?:顺时针|逆时针)?(?:绕着?|围绕|环绕)[\w·-]{1,40}?(?:转|跑|走|巡检|巡航|巡|绕行|绕)?(?:一圈|1圈|一周|圈)"
    r"|(?:全区域|全域)?遍历(?:巡检|巡视|访问|巡访|巡航)?[\w·-]{1,40}"
    r"|(?:把|将)?[\w·-]{0,32}(?:所有|全部)(?:站点|地标|节点|点位)(?:遍历|巡检|走遍|跑遍|巡访))"
    r"(?:,?(?:然后|再|最后)?(?:回到?|返回)[\w·-]{1,40})?[。.！!]*"
)


def waits_for_confirmation(text: str) -> bool:
    return bool(_WAIT.search(normalized(text)))


# Unlike immediate language vetoes this is an unsatisfied release condition.
# The task owner checks it for every effect, including previously saved plans.
_RELEASE = re.compile(
    rf"(?:等待|等到|等|待|须经|需经|收到|获得|得到|听到)"
    rf"(?:我方|我(?:们)?|本人|负责(?:人|老师)|操作员|值班员|管理员|人工|用户|上级|现场人员)?"
    rf"(?:先|稍后|另行|另外|单独|明确|重新|再次|正式|最终|书面|口头|当面|的){{0,4}}"
    rf"(?:{_CONSENT}|发令|指示|指令|口令|开绿灯)"
    rf"|{_CONSENT}(?:之后|以后|后|完毕)?[, ]?(?:方可|才准|才允许|才能|才可(?:以)?)"
    r"(?:开始|出发|启程|动身|走|动|去|前往|取|送|执行|巡|导航|启动|继续|下发|派发)"
    r"|\b(?:pending|await(?:ing)?|subject\s+to|wait\s+for)\s+"
    r"(?:(?:my|our|your|operator|explicit|final|further|written|manual)\s+){0,4}"
    r"(?:approval|permission|consent|confirmation|clearance|authorization|instructions?)\b", re.I,
)


def deferred_release(text: str) -> bool:
    return bool(_RELEASE.search(normalized(text)))


def vetoed(request: str) -> bool:
    return bool(_VETO.search(request))


def unbound_custody(request: str) -> bool:
    return bool(_CUSTODY.search(request))


def incomplete_site_request(request: str) -> bool:
    batch = _BATCH.search(request)
    return bool((batch and _BATCH_GAP.search(request, batch.end()))
                or _ENGLISH_GAP.search(request) or _SITE_ONLY_GAPS.search(request)
                or (_LOOP.search(request) and not _TOUR.fullmatch(request)))
