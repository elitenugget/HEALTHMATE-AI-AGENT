"""인증된 HEALTHMATE 세션으로 개인 건강 기록을 조회합니다."""

from datetime import date

import httpx
from fastapi import HTTPException


BASE_URL = "http://localhost:8088"
MEMBER_PATH = "/api/members/me"
MEAL_PATH = "/api/meal-diaries/by-member"
EXERCISE_PATH = "/api/exercise-diaries/by-member"
WATER_PATH = "/api/water-intakes/by-date"
MEASUREMENT_PATH = "/api/body-measurements/by-period"
GOAL_PATH = "/api/health-goals/by-member"
RECIPE_PATH = "/api/recipes/search"
# AI가 호출할 수 있는 조회 API 경로를 제한합니다.
ALLOWED_PATHS = {MEMBER_PATH, MEAL_PATH, EXERCISE_PATH, WATER_PATH, MEASUREMENT_PATH, GOAL_PATH, RECIPE_PATH}
# 응답의 기록 번호가 올바른지 확인할 때 사용하는 필드 목록입니다.
RECORD_ID_FIELDS = {
    MEAL_PATH: "meal_diary_id",
    EXERCISE_PATH: "exercise_diary_id",
    WATER_PATH: "water_intake_id",
    MEASUREMENT_PATH: "measurement_id",
    GOAL_PATH: "goal_id",
    RECIPE_PATH: "recipe_id",
}


def _create_client(jsessionid: str | None) -> httpx.Client:
    """한 번의 조회에 사용할 전용 HTTP 클라이언트를 생성합니다."""
    if not isinstance(jsessionid, str) or not jsessionid or not jsessionid.isascii():
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    if any(not char.isprintable() or char.isspace() or char in '\";,\\' for char in jsessionid):
        raise HTTPException(status_code=401, detail="유효한 세션 쿠키가 필요합니다.")

    # 로그인 세션을 HEALTHMATE 서버에 전달하는 HTTP 클라이언트를 생성합니다.
    return httpx.Client(
        base_url=BASE_URL,
        headers={"Cookie": f"JSESSIONID={jsessionid}"},
        timeout=10.0,
        follow_redirects=False,
        trust_env=False,
    )


def _get_json(client: httpx.Client, path: str, params: dict | None = None):
    """허용된 HEALTHMATE GET 요청만 실행하고 오류를 HTTP 상태 코드로 구분합니다."""
    # 허용된 서버 주소와 조회 경로인지 검증합니다.
    if path not in ALLOWED_PATHS or client.base_url != httpx.URL(BASE_URL):
        raise HTTPException(status_code=502, detail="허용되지 않은 HEALTHMATE API 호출입니다.")

    try:
        response = client.get(path, params=params, follow_redirects=False)
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="HEALTHMATE API 응답 시간이 초과되었습니다.") from None
    except httpx.NetworkError:
        raise HTTPException(status_code=503, detail="HEALTHMATE 서버에 연결할 수 없습니다.") from None
    except httpx.RequestError:
        raise HTTPException(status_code=502, detail="HEALTHMATE API 통신 오류가 발생했습니다.") from None

    if response.status_code == 401:
        raise HTTPException(status_code=401, detail="로그인이 필요하거나 세션이 만료되었습니다.")
    if response.status_code == 403:
        raise HTTPException(status_code=403, detail="조회 권한이 없습니다.")
    if response.status_code != 200:
        raise HTTPException(status_code=502, detail="HEALTHMATE API가 비정상 응답을 반환했습니다.")

    try:
        return response.json()
    except ValueError:
        raise HTTPException(status_code=502, detail="HEALTHMATE API 응답의 JSON 형식이 올바르지 않습니다.") from None


def _member_id(client: httpx.Client) -> int:
    """Spring Security가 확인한 현재 회원의 번호를 가져옵니다."""
    member = _get_json(client, MEMBER_PATH)
    if not isinstance(member, dict):
        raise HTTPException(status_code=502, detail="회원 확인 응답 형식이 올바르지 않습니다.")

    member_id = member.get("member_id")
    member_status = member.get("member_status")
    if type(member_id) is not int or member_id <= 0 or not isinstance(member_status, str):
        raise HTTPException(status_code=502, detail="회원 확인 응답에 필요한 정보가 없습니다.")
    # 활성 상태인 회원만 개인 기록을 조회할 수 있습니다.
    if member_status != "ACTIVE":
        raise HTTPException(status_code=401, detail="유효한 회원 세션이 필요합니다.")

    return member_id


def get_authenticated_member_id(jsessionid: str | None) -> int:
    """세션 인증에 성공한 회원번호만 반환합니다."""
    with _create_client(jsessionid) as client:
        return _member_id(client)


def _validate_date(value: str | None, name: str) -> str:
    """호출자가 지정한 날짜가 YYYY-MM-DD 형식인지 확인합니다."""
    if not isinstance(value, str) or not value:
        raise HTTPException(status_code=400, detail=f"{name} 조회 날짜가 필요합니다.")
    try:
        parsed_date = date.fromisoformat(value)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"{name}은 YYYY-MM-DD 형식이어야 합니다.") from None
    # 날짜는 API가 요구하는 YYYY-MM-DD 형식인지 확인합니다.
    if parsed_date.isoformat() != value:
        raise HTTPException(status_code=400, detail=f"{name}은 YYYY-MM-DD 형식이어야 합니다.")
    return value


def _get_records(jsessionid: str | None, path: str, params: dict):
    """회원 인증 후 기록을 조회하고 응답의 회원별 접근 범위를 재확인합니다."""
    with _create_client(jsessionid) as client:
        member_id = _member_id(client)
        data = _get_json(client, path, {**params, "member_id": member_id})

    # 레시피는 페이징 응답, 나머지 기록은 목록 응답으로 처리합니다.
    if path == RECIPE_PATH:
        if not isinstance(data, dict) or not isinstance(data.get("content"), list):
            raise HTTPException(status_code=502, detail="레시피 검색 응답 형식이 올바르지 않습니다.")
        records = data["content"]
    else:
        if not isinstance(data, list):
            raise HTTPException(status_code=502, detail="건강 기록 응답 형식이 올바르지 않습니다.")
        records = data

    # 응답의 기록 번호와 회원 소유권을 다시 확인합니다.
    for record in records:
        if not isinstance(record, dict) or type(record.get("member_id")) is not int or record["member_id"] <= 0:
            raise HTTPException(status_code=502, detail="건강 기록 응답에 유효한 회원번호가 없습니다.")
        record_id = record.get(RECORD_ID_FIELDS[path])
        if type(record_id) is not int or record_id <= 0:
            raise HTTPException(status_code=502, detail="건강 기록 응답에 유효한 기록 번호가 없습니다.")

        if path == RECIPE_PATH:
            if type(record.get("is_public")) is not bool:
                raise HTTPException(status_code=502, detail="레시피의 공개 여부를 확인할 수 없습니다.")
            if record["member_id"] != member_id and not record["is_public"]:
                raise HTTPException(status_code=502, detail="조회 권한이 없는 비공개 레시피가 응답에 포함되어 있습니다.")
        elif record["member_id"] != member_id:
            raise HTTPException(status_code=502, detail="다른 회원의 건강 기록이 응답에 포함되어 있습니다.")

    return data


def get_meal_records(jsessionid: str | None, meal_date: str | None = None) -> list[dict]:
    """지정한 날짜의 본인 식단 기록을 조회합니다."""
    meal_date = _validate_date(meal_date, "meal_date")
    return _get_records(jsessionid, MEAL_PATH, {"meal_date": meal_date})


def get_exercise_records(jsessionid: str | None, exercise_date: str | None = None) -> list[dict]:
    """지정한 날짜의 본인 운동 기록을 조회합니다."""
    exercise_date = _validate_date(exercise_date, "exercise_date")
    return _get_records(jsessionid, EXERCISE_PATH, {"exercise_date": exercise_date})


def get_water_records(jsessionid: str | None, date: str | None = None) -> list[dict]:
    """지정한 날짜의 본인 수분 기록을 조회합니다."""
    date = _validate_date(date, "date")
    return _get_records(jsessionid, WATER_PATH, {"date": date})


def get_body_measurements(
    jsessionid: str | None, start_date: str | None = None, end_date: str | None = None
) -> list[dict]:
    """지정한 기간의 본인 신체 측정 기록을 조회합니다."""
    start_date = _validate_date(start_date, "start_date")
    end_date = _validate_date(end_date, "end_date")
    if start_date > end_date:
        raise HTTPException(status_code=400, detail="시작일은 종료일보다 늦을 수 없습니다.")
    return _get_records(jsessionid, MEASUREMENT_PATH, {"start_date": start_date, "end_date": end_date})


def get_health_goals(jsessionid: str | None, goal_status: str | None = None) -> list[dict]:
    """본인 건강 목표를 조회하며, 상태를 지정하면 해당 상태만 조회합니다."""
    params = {}
    if goal_status is not None:
        if goal_status not in ("ACTIVE", "ACHIEVED", "STOPPED"):
            raise HTTPException(status_code=400, detail="goal_status 값이 올바르지 않습니다.")
        params["goal_status"] = goal_status
    return _get_records(jsessionid, GOAL_PATH, params)


def get_recipes(
    jsessionid: str | None, keyword: str | None = None, sort: str = "asc", page: int = 0, size: int = 10
) -> dict:
    """본인 레시피와 공개 레시피를 기존 페이지 응답 구조로 조회합니다."""
    if not isinstance(keyword, str):
        raise HTTPException(status_code=400, detail="레시피 검색어가 필요합니다. 전체 검색은 빈 문자열을 지정해 주세요.")
    if not isinstance(sort, str) or sort.lower() not in ("asc", "desc"):
        raise HTTPException(status_code=400, detail="sort는 asc 또는 desc여야 합니다.")
    if type(page) is not int or type(size) is not int or page < 0 or not 1 <= size <= 100 or page * size > 2147483647:
        raise HTTPException(status_code=400, detail="page는 0 이상, size는 1~100의 정수여야 합니다.")

    return _get_records(jsessionid, RECIPE_PATH, {"keyword": keyword, "sort": sort.lower(), "page": page, "size": size})
