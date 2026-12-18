"""
铁路行业专属术语词典、岗位标签体系与结构化清洗规则。
"""
import re
from typing import Dict, List, Tuple

# 18 个国铁集团铁路局集团公司标准简称与所属片区映射
RAILWAY_BUREAUS: Dict[str, Dict[str, str]] = {
    "哈尔滨局": {"full": "中国铁路哈尔滨局集团有限公司", "region": "东北", "province": "黑龙江"},
    "沈阳局": {"full": "中国铁路沈阳局集团有限公司", "region": "东北", "province": "辽宁/吉林"},
    "北京局": {"full": "中国铁路北京局集团有限公司", "region": "华北", "province": "北京/天津/河北"},
    "太原局": {"full": "中国铁路太原局集团有限公司", "region": "华北", "province": "山西"},
    "呼和浩特局": {"full": "中国铁路呼和浩特局集团有限公司", "region": "华北", "province": "内蒙古"},
    "郑州局": {"full": "中国铁路郑州局集团有限公司", "region": "华中", "province": "河南"},
    "武汉局": {"full": "中国铁路武汉局集团有限公司", "region": "华中", "province": "湖北"},
    "西安局": {"full": "中国铁路西安局集团有限公司", "region": "西北", "province": "陕西"},
    "济南局": {"full": "中国铁路济南局集团有限公司", "region": "华东", "province": "山东"},
    "上海局": {"full": "中国铁路上海局集团有限公司", "region": "华东", "province": "上海/江苏/浙江/安徽"},
    "南昌局": {"full": "中国铁路南昌局集团有限公司", "region": "华东", "province": "江西/福建"},
    "广州局": {"full": "中国铁路广州局集团有限公司", "region": "华南", "province": "广东/湖南/海南"},
    "南宁局": {"full": "中国铁路南宁局集团有限公司", "region": "华南", "province": "广西"},
    "成都局": {"full": "中国铁路成都局集团有限公司", "region": "西南", "province": "四川/重庆/贵州"},
    "昆明局": {"full": "中国铁路昆明局集团有限公司", "region": "西南", "province": "云南"},
    "兰州局": {"full": "中国铁路兰州局集团有限公司", "region": "西北", "province": "甘肃/宁夏"},
    "乌鲁木齐局": {"full": "中国铁路乌鲁木齐局集团有限公司", "region": "西北", "province": "新疆"},
    "青藏集团": {"full": "中国铁路青藏集团有限公司", "region": "西北", "province": "青海/西藏"},
}

# 铁路行业专属术语词典（用于检索同义扩展 + 问答解释 + 岗位理解）
RAILWAY_GLOSSARY: Dict[str, Dict[str, str]] = {
    "动车组机械师": {
        "category": "车辆与动车组运维",
        "meaning": "负责动车组列车的一二级检修（地勤机械师）或随车应急故障处理（随车机械师），是车辆工程专业进铁路局最核心的对口岗位之一。",
        "aliases": "动车运维,地勤机械师,随车机械师,动车段检修"
    },
    "机务段": {
        "category": "机务系统",
        "meaning": "铁路局负责机车（火车头）运用、乘务驾驶与检修整备的基层站段，主要分为机务乘务（副司机→司机）和机务检修两个方向。",
        "aliases": "机务乘务,机务检修,机车司机,值乘"
    },
    "车辆段": {
        "category": "车辆系统",
        "meaning": "负责铁路客车、货车及动车组检查、维修、保养与列检作业的站段，车辆工程、机械类本科生需求量极大。",
        "aliases": "客车运维,货车运维,列检,检车员,动车段"
    },
    "车务段": {
        "category": "车务运输",
        "meaning": "负责管内中小车站的行车组织、调车作业、客货运业务管理的站段，岗位多为连结员、调车长、车站值班员等。",
        "aliases": "车务调车,行车组织,车站值班员,调车"
    },
    "工务段": {
        "category": "工务线桥",
        "meaning": "负责铁路钢轨、道岔、桥梁、隧道等线路基础设施巡检与养护维修的站段，主要招收土木工程、铁道工程、测绘、机械等专业。",
        "aliases": "工务运维,线路工,桥隧工,工务机械段,探伤"
    },
    "供电段": {
        "category": "供电系统",
        "meaning": "负责电气化铁路牵引变电所与接触网供电设备运行维护的站段，主要招收电气工程、自动化、轨道交通电气与控制等专业。",
        "aliases": "供电运维,接触网工,牵引供电,变电运维"
    },
    "电务段": {
        "category": "电务信号",
        "meaning": "负责铁路通信、信号、联锁、列控系统维护的站段，技术含量较高，主要招收通信工程、轨道交通信号与控制、自动化、计算机等专业。",
        "aliases": "电务运维,信号工,通信工,列控"
    },
    "客运段": {
        "category": "客运服务",
        "meaning": "负责旅客列车上的乘务服务、安全管理与车厢秩序维护，主要岗位为列车员、列车长。",
        "aliases": "客运乘务,列车员,高铁乘务"
    },
    "值乘": {
        "category": "工作性质",
        "meaning": "随列车运行担当驾驶、随车机械保障或乘务任务，通常实行跑车轮班制（如走一休一或四班倒），含夜班与异地驻班。",
        "aliases": "乘务,跑车,随车,倒班"
    },
    "中国中车": {
        "category": "轨道交通装备制造",
        "meaning": "全球规模领先的轨道交通装备供应商，旗下有长客、四方、唐山、株洲、戚墅堰等主机厂与研究所，适合希望从事车辆研发、工艺、转向架/牵引设计或制造的车辆/机械毕业生。",
        "aliases": "中车,CRRC,主机厂,转向架,机车车辆制造"
    },
    "中国中铁/中国铁建": {
        "category": "铁路工程建设",
        "meaning": "我国铁路基建主力央企（如中铁各工程局、中铁建各局及设计院），覆盖铁路施工、盾构装备、桥梁隧道设计与工程管理。",
        "aliases": "中铁,铁建,工程局,设计院"
    },
}

# 岗位类别归一化规则
CATEGORY_RULES: List[Tuple[str, List[str]]] = [
    ("车辆与动车组运维", ["动车", "车辆段", "客车运维", "货车运维", "车辆运维", "车辆检修", "检车", "列检", "机械师"]),
    ("机务乘务与检修", ["机务", "乘务", "司机", "值乘", "机车"]),
    ("车务运输与调度", ["车务", "调车", "行车", "货运", "物流", "站务", "客运"]),
    ("工务线桥与养护", ["工务", "线路", "桥隧", "钢轨", "路基", "道岔", "土木", "工程施工"]),
    ("供电与电务信号", ["供电", "电务", "信号", "通信", "接触网", "变电", "电气", "自动化", "信息"]),
    ("轨道与制造研发", ["中车", "研发", "工艺", "设计", "制造", "工业", "测试", "铸造", "焊接", "机械工程师", "电气工程师"]),
    ("综合与工程管理", ["管理", "财务", "法务", "人力", "安全", "咨询", "运营", "行政"]),
]

# 隐私合规黑名单关键词：严格过滤任何涉及个人隐私的公示名单公告
PRIVACY_BLOCK_KEYWORDS = [
    "拟录用", "录用公示", "人员公示", "名单公示", "公示名单", "拟聘用人员", "体检名单", "面试名单"
]

# 石家庄铁道大学未开设的纯医学/护理/幼教/农兽医/游戏美术专项过滤词
UNRELATED_DISCIPLINE_KEYWORDS = [
    "临床医学", "全科医师", "中医", "儿科", "妇产", "护理", "护士", "药用植物",
    "药剂", "口腔医学", "影像医学", "医院临床", "医疗卫生", "卫生健康系统",
    "卫生健康局下属", "宠物医", "兽医", "幼儿教师", "幼儿园", "3D武器", "角色原画"
]

# 非在招岗位的通知/外校专属定向过滤词
NON_JOB_FILTER_EXTRA = [
    "笔试成绩", "成绩公布", "资格复审", "研究生招生", "面向北京交通大学"
]

# 常见高校专业标准化关键词（覆盖石家庄铁道大学全部主力学院专业）
COMMON_MAJORS = [
    "车辆工程", "机械工程", "机械设计制造及其自动化", "机械电子工程", "智能制造工程",
    "能源与动力工程", "过程装备与控制工程", "工业设计", "建筑环境与能源应用工程",
    "材料科学与工程", "材料成型及控制工程", "金属材料工程", "无机非金属材料工程", "功能材料", "测控技术与仪器",
    "电气工程及其自动化", "自动化", "轨道交通信号与控制", "轨道交通电气与控制",
    "电子信息工程", "通信工程", "电子科学与技术", "微电子科学与工程",
    "计算机科学与技术", "软件工程", "人工智能", "数据科学与大数据技术", "网络工程", "信息安全",
    "土木工程", "道路桥梁与渡河工程", "铁道工程", "城市地下空间工程", "建筑学", "城乡规划",
    "测绘工程", "勘查技术与工程", "地质工程", "工程力学", "水利水电工程",
    "工程管理", "工程造价", "安全工程", "应急技术与管理",
    "交通运输", "交通工程", "物流工程", "物流管理", "供应链管理",
    "法学", "会计学", "财务管理", "金融学", "经济学", "国际经济与贸易", "工商管理", "信息管理与信息系统",
    "英语", "汉语言文学", "数学与应用数学", "信息与计算科学", "应用物理学", "视觉传达设计", "环境设计"
]

# 五大标准单位性质分类（覆盖石铁大全部就业去向）
ORG_TYPES = [
    "国铁铁路局",
    "央国企",
    "事业单位/科研院所",
    "公务员/选调生",
    "私企/民企",
]


def is_privacy_sensitive_notice(title: str) -> bool:
    """检查公告标题是否属于个人拟录用/面试公示，若是则按合规原则拒绝采集。"""
    t = (title or "").strip()
    return any(kw in t for kw in PRIVACY_BLOCK_KEYWORDS)


def is_unrelated_discipline(text: str) -> bool:
    """过滤与石家庄铁道大学学科体系完全无关的纯临床医护/幼教等岗位。"""
    t = (text or "").strip()
    return any(kw in t for kw in UNRELATED_DISCIPLINE_KEYWORDS)


def detect_bureau_and_region(text: str) -> Tuple[str, str]:
    """识别所属铁路局或央企集团及所在区域。"""
    t = text or ""
    for short, info in RAILWAY_BUREAUS.items():
        if short in t or info["full"] in t:
            return info["full"], info["region"]
    if "中车" in t:
        return "中国中车集团", "全国"
    if "中国铁建" in t or "中铁十一" in t or "中铁十二" in t or "中铁十四" in t or "中铁十六" in t or "中铁十八" in t or "铁建" in t:
        return "中国铁建集团", "全国"
    if "中国中铁" in t or "中铁" in t:
        return "中国中铁集团", "全国"
    if "铁科院" in t or "铁道科学研究院" in t:
        return "中国铁道科学研究院集团有限公司", "华北"
    return "铁路行业单位", "全国"


def classify_job_category(title: str, description: str = "") -> str:
    t = title or ""
    if any(k in t for k in ["选调", "公务员", "税务局", "海关", "铁路公安", "海事局", "行政执法"]):
        return "公务员与选调招考"
    if any(k in t for k in ["科研", "研究助理", "博士后", "教师", "讲师", "实验员", "勘察设计", "规划设计"]):
        return "科研院所与事业单位"
    if any(k in t for k in ["法务", "财务", "会计", "人力", "行政", "合规", "审计", "运营管理", "安全管理", "商务", "造价"]):
        return "综合与工程管理"
    if any(k in t for k in ["软件", "算法", "前端", "后端", "Java", "C++", "Python", "人工智能", "大模型", "数据", "测试开发", "网络安全", "IT"]):
        return "软件/AI与信息化"
    if any(k in t for k in ["研发", "工艺", "设计师", "工程师", "硬件", "嵌入式", "测试", "铸造", "焊接", "制造", "总装"]):
        if not any(k in t for k in ["工务", "线路", "桥隧", "信号", "接触网", "土木", "施工"]):
            return "轨道与制造研发"
    for cat, kws in CATEGORY_RULES:
        if any(k in t for k in kws):
            return cat
    combined = f"{t} {description}"
    for cat, kws in CATEGORY_RULES:
        if any(k in combined for k in kws):
            return cat
    return "行业综合岗位"


def infer_org_type(company: str, title: str = "", raw_nature: str = "", source: str = "") -> str:
    """
    精准判定五大单位性质：
    国铁铁路局 | 央国企 | 事业单位/科研院所 | 公务员/选调生 | 私企/民企
    内置反标题党逻辑：带“公司/股份/企业”后缀的私企绝不误归为公务员或事业单位。
    """
    comp = (company or "").strip()
    tit = (title or "").strip()
    nat = (raw_nature or "").strip()
    combined = f"{comp} {tit}"
    is_corp = any(k in comp for k in ["有限公司", "有限责任公司", "股份有限公司", "股份公司", "集团公司", "集团", "企业"])

    # 1. 国铁 18 局及国铁集团直属
    if source == "中国铁路人才招聘网" or any(short in comp or info["full"] in comp for short, info in RAILWAY_BUREAUS.items()):
        if "铁道科学研究院" in comp or "铁科院" in comp:
            return "央国企"
        return "国铁铁路局"
    if ("中国铁路" in comp and "局" in comp) or "中国国家铁路集团" in combined or "国铁集团" in combined:
        return "国铁铁路局"

    # 2. 事业单位 / 科研院所 / 高校（优先于普通“局”字匹配，防止“教育局招聘事业单位教师”被误归为公务员）
    if not is_corp and not any(k in tit for k in ["选调生", "选调优秀", "招录选调", "录用公务员"]):
        if "事业单位" in combined or "事业" in nat:
            return "事业单位/科研院所"
        if any(k in comp for k in ["中国科学院", "社科院", "科学院", "研究所", "研究院", "大学", "学院", "医院", "博物院", "检验检测", "中心", "学校"]):
            return "事业单位/科研院所"

    # 3. 公务员 / 选调生（严格校验主体，防止教培/私企标题党混入）
    if not is_corp:
        if any(k in combined for k in ["选调生", "选调优秀高校毕业生", "招录选调", "考试录用公务员", "录用公务员", "公务员招录", "税务局", "海关", "海事局", "铁路公安局", "委员会", "人民政府", "组织部", "人社局", "人力资源和社会保障"]):
            return "公务员/选调生"
        if "机关" in nat and any(k in combined for k in ["公务员", "选调", "机关", "厅", "局", "委"]):
            return "公务员/选调生"

    # 4. 央国企
    if any(k in nat for k in ["国企", "国有", "央企"]):
        return "央国企"
    soe_prefixes = [
        "中国中车", "中车", "中国中铁", "中铁", "中国铁建", "铁建", "中国建筑", "中建",
        "中国交建", "中交", "中国电建", "电建", "中国能建", "能建", "中国通号", "中国中冶", "中冶",
        "国家电网", "南方电网", "国家能源", "国电", "华能", "华电", "大唐", "国家电投", "中广核", "国核",
        "中国石油", "中石油", "中国石化", "中石化", "中国海油", "中海油", "中国移动", "中国联通", "中国电信",
        "中国电科", "中电", "中国电子", "中国航发", "航空工业", "中国航天", "中船", "中国船舶", "中国兵器",
        "中国一汽", "东风汽车", "长安汽车", "北汽", "上汽", "广汽", "重汽", "陕汽",
        "河钢", "首钢", "鞍钢", "宝武", "华润", "招商局", "保利", "中信", "中粮", "邮政",
        "地铁集团", "地铁运营", "轨道交通", "交通集团", "交通投资", "交投", "高速集团", "港航",
        "城投", "城建集团", "建工集团", "水务集团", "能源集团"
    ]
    if any(k in comp for k in soe_prefixes) or any(k in tit for k in ["航空工业", "中国中车", "中国中铁", "中国铁建", "国家电网"]):
        return "央国企"
    if any(k in comp for k in ["设计院", "勘察设计", "规划院"]) and ("中国" in comp or "省" in comp or "市" in comp or "中" in comp[:2]):
        return "央国企"

    # 5. 机关/事业兜底
    if not is_corp and ("机关" in nat or "非营利" in nat):
        if "选调" in tit or "公务员" in tit:
            return "公务员/选调生"
        return "事业单位/科研院所"

    # 6. 私企 / 民企（含民营上市公司、外资、合资科技与制造名企）
    return "私企/民企"


def infer_work_nature(title: str, description: str = "", company: str = "") -> List[str]:
    """推断工作性质标签（倒班/外勤/室内/研发/驻段/校招等）。"""
    combined = f"{title} {description} {company}"
    tags: List[str] = []
    if any(k in combined for k in ["乘务", "值乘", "调车", "客运", "站务", "动车", "列检", "运维"]):
        tags.append("可能倒班")
    if any(k in combined for k in ["工务", "供电", "接触网", "线路", "施工", "工程局", "外勤", "巡检"]):
        tags.append("含外勤作业")
    if any(k in combined for k in ["机务段", "车辆段", "车务段", "工务段", "供电段", "电务段", "客运段"]):
        tags.append("基层站段")
    if any(k in combined for k in ["研发", "设计", "工艺", "软件", "算法", "研究院", "研究所"]):
        tags.append("室内研发/技术")
    if any(k in combined for k in ["制造", "中车", "工业", "生产"]):
        tags.append("装备制造")
    if any(k in combined for k in ["本科及以上", "硕士", "研究生"]):
        tags.append("本科及以上")
    elif "大专" in combined or "专科" in combined:
        tags.append("专科/高职")
    if not tags:
        tags.append("常规班制")
    return tags


def extract_majors(text: str) -> List[str]:
    found = []
    t = text or ""
    for m in COMMON_MAJORS:
        if m in t:
            found.append(m)
    return found


def expand_query_with_glossary(query: str) -> List[str]:
    """利用铁路行业术语词典做查询词扩展，提升召回率。"""
    q = (query or "").strip()
    extra = []
    for term, info in RAILWAY_GLOSSARY.items():
        aliases = [a.strip() for a in info.get("aliases", "").split(",") if a.strip()]
        if term in q or any(a in q for a in aliases):
            extra.append(term)
            extra.extend(aliases[:3])
    return list(dict.fromkeys(extra))
