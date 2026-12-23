"""사용자 질문의 의도를 분류하고 조회 도구를 선택하는 모듈."""

import re


# 공백을 제거한 질문에서 각 건강 기록의 종류를 찾는 키워드입니다.
# 건강 목표 관련 표현을 다른 기록 종류와 구분합니다.
GOAL_KEYWORDS = (
    "건강목표", "운동목표", "식단목표", "수분목표", "체중목표", "목표체중",
    "목표몸무게", "체중감량목표", "목표운동량", "목표칼로리", "칼로리목표",
    "수분섭취목표", "물섭취목표",
)

# 기록 종류별 키워드를 조회 도구와 연결합니다.
TOOL_KEYWORDS = {
    "get_meal_records": ("식단", "식사", "음식", "간식", "먹은", "먹었", "영양", "탄단지", "섭취한단백질", "단백질섭취", "섭취칼로리", "칼로리섭취", "섭취열량", "열량섭취"),
    "get_exercise_records": ("운동", "헬스", "걷기", "걸음", "걸었", "걸은", "달리기", "달렸", "러닝", "자전거", "수영", "루틴", "스트레칭", "스쿼트", "근력", "유산소"),
    "get_water_records": ("수분", "물섭취", "물기록", "마신물", "물마", "물을마", "물은얼마", "물얼마", "물을얼마", "물은몇", "물몇", "물을몇"),
    "get_body_measurements": ("체중", "몸무게", "신체측정", "체지방", "근육량", "골격근", "허리둘레", "신장", "키측정", "키기록"),
    "get_health_goals": GOAL_KEYWORDS,
    "get_recipes": ("레시피", "조리법", "요리법"),
}

HEALTH_KEYWORDS = (
    "건강", "단백질", "탄수화물", "지방", "칼슘", "비타민", "나트륨", "당류",
    "식이섬유", "통곡물", "채소", "과일", "수면", "식습관", "심박수",
    "영양소", "체력", "다이어트", "탈수", "체온", "준비운동", "칼로리", "열량",
)

ADVICE_KEYWORDS = (
    "해야", "먹어야", "마셔야", "추천", "권장", "필요량", "적정량", "효과", "왜", "이유",
    "이란", "차이", "좋아", "좋나요", "좋은가", "좋을", "좋겠",
    "좋지", "좋으면", "하는법", "방법", "어떻게하", "어떻게먹", "어떻게마셔", "어떻게작성",
    "어떻게기록", "작성법", "목표설정", "건강에도움",
)

RECORD_KEYWORDS = ("기록", "내역", "로그", "저장한", "저장된", "등록한", "등록된", "입력한", "입력된", "조회")
LOOKUP_KEYWORDS = ("보여", "조회", "알려", "확인", "분석", "비교", "요약", "집계", "합계", "총량", "평균", "변화", "추이", "통계", "얼마", "몇", "목록", "검색", "뭐지", "뭐야", "뭐였", "무엇", "뭔지", "어떻게됐")
PAST_KEYWORDS = ("했어", "했니", "했나요", "했는지", "했나", "한운동", "먹었", "먹은", "섭취했", "섭취한", "마셨", "마신", "쟀", "측정했", "걸었", "걸은", "달렸", "수행했", "기록됐")
TIME_KEYWORDS = ("오늘", "어제", "그제", "이번주", "지난주", "이번달", "지난달", "최근", "올해", "지난해", "일주일", "지난일주일")
MEASUREMENT_KEYWORDS = ("식단", "식사", "운동량", "운동시간", "운동횟수", "걸음수", "수분량", "물섭취량", "섭취량", "칼로리", "열량", "체중", "몸무게", "체지방", "근육량", "건강목표", "레시피")


# 질문을 개인 기록 조회, 건강 지식, 일반 대화로 분류합니다.
def classify_intent(question: str) -> str:
    """질문의 내용과 조회 표현을 비교해서 세 가지 의도로 분류합니다."""
    question = " ".join(question.strip().casefold().split())
    compact = question.replace(" ", "")

    # '내일'이나 '내용'처럼 개인을 뜻하지 않는 단어를 구분합니다.
    has_person = bool(re.search(r"(?:^|\s)(내|나의|제|저의|내가|제가|나는|저는)(?:\s|$)", question))
    has_member_reference = bool(re.search(r"(?:다른|타인(?:의)?|타)\s*회원|회원\s*(?:번호\s*)?[:=]?\s*\d+|member_id", question))
    has_time = any(keyword in compact for keyword in TIME_KEYWORDS) or bool(
        re.search(r"\d{4}\s*(?:-|년)\s*\d{1,2}\s*(?:-|월)\s*\d{1,2}", question)
    )
    has_record = any(keyword in compact for keyword in RECORD_KEYWORDS)
    has_lookup = any(keyword in compact for keyword in LOOKUP_KEYWORDS)
    has_past = any(keyword in compact for keyword in PAST_KEYWORDS)
    has_advice = any(keyword in compact for keyword in ADVICE_KEYWORDS)
    has_measurement = any(keyword in compact for keyword in MEASUREMENT_KEYWORDS)

    has_health = any(keyword in compact for keyword in HEALTH_KEYWORDS)
    for keywords in TOOL_KEYWORDS.values():
        if any(keyword in compact for keyword in keywords):
            has_health = True
    if re.search(r"(?<![가-힣])(물|키)(을|를|은|는|이|가|도|만|과|와)?(?![가-힣])", question):
        has_health = True

    # 기록의 종류를 알 수 없는 개인 기록 요청도 도구 선택 단계로 전달합니다.
    if not has_advice and has_record and (has_lookup or has_person or has_time) and (has_health or has_person or compact.startswith("기록")):
        return "personal_record"

    if has_health and not has_advice:
        if has_member_reference and has_lookup:
            return "personal_record"
        if "레시피" in compact and any(keyword in compact for keyword in ("검색", "목록", "조회")):
            return "personal_record"
        if has_past and (has_person or has_time or has_lookup or "?" in question):
            return "personal_record"
        if has_person and has_lookup:
            return "personal_record"
        if has_time and has_measurement and has_lookup:
            return "personal_record"

    if has_health:
        return "health_knowledge"

    return "general_chat"


# 개인 기록 질문에 사용할 HEALTHMATE 조회 API를 결정합니다.
def select_tool(intent: str, question: str) -> str | None:
    """개인 기록의 종류가 하나로 확인될 때 조회 도구 이름을 반환합니다."""
    if intent != "personal_record":
        return None

    question = " ".join(question.strip().casefold().split())
    compact = question.replace(" ", "")
    matched_tools = []

    # '운동 목표', '목표 체중'은 하나의 건강 목표 기록입니다.
    for keyword in GOAL_KEYWORDS:
        compact = compact.replace(keyword, "건강목표")

    for tool, keywords in TOOL_KEYWORDS.items():
        if any(keyword in compact for keyword in keywords):
            matched_tools.append(tool)

    # 짧은 건강 관련 단어는 다른 단어의 일부와 혼동되지 않도록 검사합니다.
    if "물" in compact and re.search(r"(?<![가-힣])물(을|은|이|가|도|만|과|와)?(?![가-힣])", question):
        if "get_water_records" not in matched_tools:
            matched_tools.append("get_water_records")
    if re.search(r"(?<![가-힣])키(를|는|가|도|만|와)?(?![가-힣])", question):
        if "get_body_measurements" not in matched_tools:
            matched_tools.append("get_body_measurements")

    # 조회 대상이 한 가지로 명확한 경우에만 도구를 선택합니다.
    if len(matched_tools) == 1:
        return matched_tools[0]

    return None
