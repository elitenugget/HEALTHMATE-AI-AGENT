import hmac
import json
import re
import secrets
from collections import OrderedDict, deque
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Annotated

import anyio
from fastapi import Cookie, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.agent import classify_intent, select_tool
from app import healthmate_api
from app.knowledge import search_knowledge
from app.ollama_client import generate_answer, stream_answer


# AI 질문 처리 API와 채팅 화면을 제공하는 FastAPI 앱입니다.
app = FastAPI(title="HEALTHMATE AI AGENT")

# 채팅 HTML, CSS, JavaScript 파일을 제공할 경로입니다.
static_directory = Path(__file__).resolve().parent.parent / "static"
app.mount("/static", StaticFiles(directory=static_directory), name="static")


@app.get("/chat-ui", include_in_schema=False)
def chat_ui():
    return FileResponse(static_directory / "chat.html", media_type="text/html")

# 대화 기록의 보존 시간, 최대 개수 및 쿠키 이름을 관리합니다.
CONVERSATION_COOKIE = "HEALTHMATE_AI_CONVERSATION"
HISTORY_LIMIT = 10
CONVERSATION_LIMIT = 256
CONVERSATION_TTL = 30 * 60
session_secret = secrets.token_bytes(32)
conversations = OrderedDict()
conversations_lock = Lock()


@contextmanager
def conversation_history(conversation_id, binding, response):
    """서버가 발급한 대화 ID와 인증 범위가 모두 일치할 때만 기록을 사용합니다."""
    # 공유 대화 저장소를 수정할 때 동시 접근을 제어합니다.
    with conversations_lock:
        now = monotonic()
        for key, entry in list(conversations.items()):
            if not entry["active"] and now - entry["last_used"] >= CONVERSATION_TTL:
                del conversations[key]

        # 대화 식별 쿠키 역시 원문 대신 HMAC 값으로 조회합니다.
        key = hmac.digest(session_secret, ("conversation:" + conversation_id).encode(), "sha256") if conversation_id else None
        entry = conversations.get(key)
        # 인증 범위가 다르거나 기존 대화가 없으면 새 대화를 시작합니다.
        if entry is None or entry["binding"] != binding:
            conversation_id = secrets.token_urlsafe(32)
            key = hmac.digest(session_secret, ("conversation:" + conversation_id).encode(), "sha256")
            entry = {
                "binding": binding,
                "history": deque(maxlen=HISTORY_LIMIT),
                "lock": Lock(),
                "active": 0,
                "last_used": now,
            }
            if len(conversations) >= CONVERSATION_LIMIT:
                for old_key, old_entry in conversations.items():
                    if not old_entry["active"]:
                        del conversations[old_key]
                        break
            # 모든 대화가 처리 중이면 이번 요청만 독립적으로 처리합니다.
            if response is not None and len(conversations) < CONVERSATION_LIMIT:
                conversations[key] = entry
                response.set_cookie(CONVERSATION_COOKIE, conversation_id, httponly=True, samesite="strict")

        entry["active"] += 1
        if key in conversations:
            conversations.move_to_end(key)

    try:
        # 같은 대화의 동시 요청은 순서대로 처리합니다.
        with entry["lock"]:
            yield entry["history"]
    finally:
        with conversations_lock:
            entry["active"] -= 1
            entry["last_used"] = monotonic()


# AI 질문 요청에서 받을 JSON 데이터의 형식입니다.
class ChatRequest(BaseModel):
    question: str = Field(description="AI에게 질문할 내용")


# 일반 채팅 API가 반환할 JSON 데이터의 형식입니다.
class ChatResponse(BaseModel):
    answer: str


def requested_period(question: str) -> tuple[date, date] | None:
    """질문에 명시된 날짜 또는 현재 날짜를 기준으로 한 표현을 해석합니다."""
    explicit_dates = re.findall(r"(?<!\d)(\d{4})\s*(?:-|년)\s*(\d{1,2})\s*(?:-|월)\s*(\d{1,2})일?(?!\d)", question)
    if explicit_dates:
        try:
            dates = [date(int(year), int(month), int(day)) for year, month, day in explicit_dates]
        except ValueError:
            return None
        if len(dates) == 1:
            return dates[0], dates[0]
        if len(dates) == 2 and dates[0] <= dates[1] and any(marker in question for marker in ("~", "∼", "부터", "까지", "기간", "사이")):
            return dates[0], dates[1]
        return None

    compact = "".join(question.split())
    today = date.today()
    week_start = today - timedelta(days=today.weekday())
    month_start = today.replace(day=1)
    last_month_end = month_start - timedelta(days=1)
    periods = [
        (("오늘",), (today, today)),
        (("어제",), (today - timedelta(days=1), today - timedelta(days=1))),
        (("그제",), (today - timedelta(days=2), today - timedelta(days=2))),
        (("이번주",), (week_start, today)),
        (("지난주",), (week_start - timedelta(days=7), week_start - timedelta(days=1))),
        (("이번달",), (month_start, today)),
        (("지난달",), (last_month_end.replace(day=1), last_month_end)),
        (("최근7일", "최근일주일", "지난7일", "지난일주일"), (today - timedelta(days=6), today)),
    ]
    matched = [period for markers, period in periods if any(marker in compact for marker in markers)]
    return matched[0] if len(matched) == 1 else None


def recipe_keyword(question: str) -> str | None:
    """명시된 레시피 검색어나 목록 조회 요청을 확인합니다."""
    quoted = re.search(r'["“「]([^"”」]+)["”」]', question)
    if quoted:
        return quoted.group(1).strip() or None
    explicit = re.search(r"(?:검색어|키워드)\s*[:：]\s*([^?\n]+)", question)
    if explicit:
        return explicit.group(1).strip() or None

    compact = "".join(question.split())
    if "전체레시피" in compact or "레시피전체" in compact:
        return ""
    within = re.search(r"레시피(?:에서|중에서)\s+(.+?)\s*(?:검색|찾아)", question)
    if within:
        keyword = within.group(1).strip()
        return re.sub(r"(?:을|를)$", "", keyword) or None
    search = re.search(r"(.+?)\s+레시피(?:를|을|는|가)?\s*(?:검색|조회|알려|보여|찾아)", question)
    if search:
        keyword = re.sub(r"^(?:(?:내|나의|제|저장한|등록한)\s+)+", "", search.group(1)).strip()
        if keyword and keyword not in ("내", "나의", "제", "저장한", "등록한", "공개", "비공개"):
            return keyword
    if "검색" not in compact and "찾아" not in compact and any(
        marker in compact for marker in ("레시피목록", "저장한레시피", "등록한레시피", "내레시피")
    ):
        return ""
    return None


# 인증된 회원의 건강 기록을 조회하고 모델 답변에 필요한 정보를 구성합니다.
def personal_record_answer(
    question: str, tool: str | None, jsessionid: str | None,
    member_id: int | None = None, history: list | None = None, stream: bool = False,
):
    """인증된 회원의 조회 조건을 확인하고 필요한 기록만 모델에 전달합니다."""
    if member_id is None:
        member_id = healthmate_api.get_authenticated_member_id(jsessionid)
    if jsessionid:
        question = question.replace(jsessionid, "[세션 정보 생략]")
    if tool is None:
        return "어떤 건강 기록을 조회할까요? 식단, 운동, 수분, 신체 측정, 건강 목표, 레시피 중 한 가지를 선택해 주세요."

    # 개인 기록의 회원번호는 질문에서 가져오지 않습니다.
    if tool != "get_recipes" and re.search(r"(?:다른|타인(?:의)?|타)\s*회원|회원\s*(?:번호\s*)?[:=]?\s*\d+|member_id", question, re.IGNORECASE):
        raise HTTPException(status_code=403, detail="현재 로그인한 회원의 건강 기록만 조회할 수 있습니다.")

    tool_names = {
        "get_meal_records": "식단 기록",
        "get_exercise_records": "운동 기록",
        "get_water_records": "수분 기록",
        "get_body_measurements": "신체 측정 기록",
        "get_health_goals": "건강 목표",
        "get_recipes": "레시피",
    }
    # AI에게 전달할 수 있는 기록별 필드를 지정합니다.
    allowed_fields = {
        "get_meal_records": ("meal_date", "meal_type", "meal_time"),
        "get_exercise_records": ("exercise_date", "start_time", "duration_min", "burned_calories_kcal", "intensity"),
        "get_water_records": ("intake_at", "intake_ml"),
        "get_body_measurements": ("measured_date", "weight_kg", "body_fat_percent", "muscle_mass_kg"),
        "get_health_goals": ("goal_type", "target_value", "target_unit", "start_value", "start_date", "end_date", "goal_status"),
        "get_recipes": ("recipe_name", "description", "total_serving_count", "is_public"),
    }
    # 날짜별 기록 조회 함수와 도구 이름을 연결합니다.
    daily_tools = {
        "get_meal_records": healthmate_api.get_meal_records,
        "get_exercise_records": healthmate_api.get_exercise_records,
        "get_water_records": healthmate_api.get_water_records,
    }
    context = {"record_type": tool_names[tool]}

    # 조회 유형에 맞춰 날짜 또는 기간을 지정합니다.
    if tool in daily_tools or tool == "get_body_measurements":
        period = requested_period(question)
        if period is None:
            return "조회할 날짜 또는 기간을 알려주세요. 예를 들어 오늘, 어제, 2026-12-20 또는 2026-12-01~2026-12-20처럼 입력해 주세요."
        start, end = period
        context["query_period"] = {"start_date": start.isoformat(), "end_date": end.isoformat()}
        if tool == "get_body_measurements":
            records = healthmate_api.get_body_measurements(jsessionid, start.isoformat(), end.isoformat())
        else:
            # 날짜별 API이므로 명시된 기간의 날짜를 하나씩 조회합니다.
            days = (end - start).days + 1
            if days > 31:
                return "날짜별 조회는 한 번에 최대 31일까지 가능합니다. 조금 더 짧은 기간을 지정해 주세요."
            records = []
            for offset in range(days):
                records.extend(daily_tools[tool](jsessionid, (start + timedelta(days=offset)).isoformat()))
    # 목표 상태 표현을 기존 API의 상태값으로 변환합니다.
    elif tool == "get_health_goals":
        compact = "".join(question.casefold().split())
        statuses = [
            status for status, markers in (
                ("ACTIVE", ("진행중", "활성목표", "active")),
                ("ACHIEVED", ("달성한", "달성된", "완료된", "achieved")),
                ("STOPPED", ("중단한", "중단된", "stopped")),
            ) if any(marker in compact for marker in markers)
        ]
        if len(statuses) > 1:
            return "조회할 목표 상태를 한 가지 선택하거나 전체 건강 목표를 요청해 주세요."
        goal_status = statuses[0] if statuses else None
        records = healthmate_api.get_health_goals(jsessionid, goal_status)
        context["goal_status"] = goal_status
    else:
        keyword = recipe_keyword(question)
        if keyword is None:
            return '조회할 레시피 검색어를 알려주세요. 예: "샐러드" 레시피 검색 또는 전체 레시피 목록.'
        page = healthmate_api.get_recipes(jsessionid, keyword)
        records = page["content"]
        context["keyword"] = keyword
        context["page"] = {key: page[key] for key in ("number", "totalPages", "totalElements") if type(page.get(key)) is int}

    # 조회 결과가 없으면 안내 문구를 반환합니다.
    if not records:
        return f"해당 조회 조건에 맞는 {tool_names[tool]} 결과가 없습니다."

    # 인증 정보, 회원번호, 기록 번호 등 답변에 불필요한 정보는 제외합니다.
    safe_records = []
    for record in records:
        if record["member_id"] != member_id and (tool != "get_recipes" or record.get("is_public") is not True):
            raise HTTPException(status_code=502, detail="조회 권한을 벗어난 기록이 응답에 포함되어 있습니다.")
        safe_record = {field: record[field] for field in allowed_fields[tool] if field in record}
        if not safe_record or any(value is not None and type(value) not in (str, int, float, bool) for value in safe_record.values()):
            raise HTTPException(status_code=502, detail="조회 기록에 올바른 데이터가 없습니다.")
        if jsessionid:
            for field, value in safe_record.items():
                if isinstance(value, str) and jsessionid in value:
                    safe_record[field] = value.replace(jsessionid, "[세션 정보 생략]")
        if tool == "get_recipes":
            safe_record["owner_scope"] = "본인" if record["member_id"] == member_id else "다른 회원의 공개 레시피"
        safe_records.append(safe_record)

    context["records"] = safe_records
    # 조회 건수와 필요한 합계 정보를 모델 문맥에 전달합니다.
    context["record_count"] = len(safe_records)
    if tool == "get_water_records" and all(type(row.get("intake_ml")) is int for row in safe_records):
        context["total_intake_ml"] = sum(row["intake_ml"] for row in safe_records)
    if tool == "get_exercise_records" and all(type(row.get("duration_min")) is int for row in safe_records):
        context["total_duration_min"] = sum(row["duration_min"] for row in safe_records)

    answer_function = stream_answer if stream else generate_answer
    return answer_function(question, personal_records=context, history=history)


CREDENTIAL_PATTERN = re.compile(
    r"비밀번호|암호|패스워드|password|passwd|jsessionid|세션\s*쿠키|인증\s*토큰|authorization|api\s*key|\[인증 정보 생략\]",
    re.IGNORECASE,
)


# 질문 및 인증 정보 검증 후 질문 유형과 대화 범위를 결정합니다.
def prepare_question(question, jsessionid, conversation_id):
    """공통 질문 검증, 의도 분류 및 인증 범위를 결정합니다."""
    question = question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="질문을 입력해주세요.")

    for token in (jsessionid, conversation_id):
        if token:
            question = question.replace(token, "[인증 정보 생략]")
    intent = classify_intent(question)

    member_id = None
    binding = ("anonymous",)
    if jsessionid or intent == "personal_record":
        try:
            member_id = healthmate_api.get_authenticated_member_id(jsessionid)
        except HTTPException:
            if intent == "personal_record":
                raise
        else:
            # 원본 세션 대신 서버 비밀키로 계산한 인증 범위를 사용합니다.
            session_digest = hmac.digest(session_secret, jsessionid.encode(), "sha256")
            binding = ("authenticated", member_id, session_digest)
    return question, intent, member_id, binding


# 질문 유형에 맞는 지식 검색 또는 개인 기록 조회를 실행합니다.
def answer_for_chat(question, intent, member_id, jsessionid, previous, stream=False):
    """두 API에서 동일한 검색, 도구 선택 및 문맥 정책을 사용합니다."""
    answer_function = stream_answer if stream else generate_answer
    if intent == "health_knowledge":
        return answer_function(question, search_knowledge(question), history=previous)
    if intent == "personal_record":
        tool = select_tool(intent, question)
        return personal_record_answer(question, tool, jsessionid, member_id, previous, stream=stream)
    if previous and previous[-1]["intent"] == "personal_record" and re.fullmatch(
        r"(?:그럼|그러면|그렇다면)?(?:오늘|어제|그제|이번주|지난주|이번달|지난달|최근일주일)(?:은|는|도|요)?[?!.]*",
        "".join(question.split()),
    ):
        return "조회하려는 건강 기록 종류와 날짜 또는 기간을 함께 알려주세요."
    return answer_function(question, history=previous)


# 인증 정보가 포함되지 않은 질문과 답변을 대화 기록에 저장합니다.
def save_turn(history, question, answer, intent):
    if not CREDENTIAL_PATTERN.search(question + "\n" + answer):
        history.append({"question": question, "answer": answer, "intent": intent})


@app.post("/chat", response_model=ChatResponse)
def chat(
    request: ChatRequest,
    jsessionid: Annotated[str | None, Cookie(alias="JSESSIONID")] = None,
    conversation_id: Annotated[str | None, Cookie(alias=CONVERSATION_COOKIE)] = None,
    response: Response = None,
) -> ChatResponse:
    try:
        question, intent, member_id, binding = prepare_question(request.question, jsessionid, conversation_id)
        with conversation_history(conversation_id, binding, response) as history:
            answer = answer_for_chat(question, intent, member_id, jsessionid, list(history))
            for token in (jsessionid, conversation_id):
                if token:
                    answer = answer.replace(token, "[인증 정보 생략]")
            save_turn(history, question, answer, intent)
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except ConnectionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return ChatResponse(answer=answer)


# 이벤트 이름과 JSON 데이터를 SSE 전송 형식으로 변환합니다.
def sse_event(event, data):
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# 스트리밍 응답에 인증 정보가 노출되지 않도록 조각을 검사합니다.
def redact_chunks(chunks, tokens):
    """조각 사이에 걸친 세션 값도 노출되기 전에 제거합니다."""
    tokens = sorted((token for token in tokens if token), key=len, reverse=True)
    if not tokens:
        yield from chunks
        return

    pattern = re.compile("|".join(re.escape(token) for token in tokens))
    pending = ""
    for chunk in chunks:
        pending += chunk
        # 인증 정보의 앞부분과 일치하는 끝 문자열만 다음 조각까지 보류합니다.
        safe_end = len(pending)
        for token in tokens:
            for length in range(min(len(token) - 1, len(pending)), 0, -1):
                if pending.endswith(token[:length]):
                    safe_end = min(safe_end, len(pending) - length)
                    break
        for match in pattern.finditer(pending):
            if match.start() < safe_end < match.end():
                safe_end = match.start()
        safe_text = pattern.sub("[인증 정보 생략]", pending[:safe_end])
        pending = pending[safe_end:]
        if safe_text:
            yield safe_text
    if pending:
        yield pattern.sub("[인증 정보 생략]", pending)


# 대화 기록을 확보하고 답변을 이벤트로 순차 전달합니다.
def chat_events(question, jsessionid, conversation_id, response):
    """완료된 SSE 응답만 기존 대화 기록에 추가합니다."""
    question, intent, member_id, binding = prepare_question(question, jsessionid, conversation_id)
    with conversation_history(conversation_id, binding, response) as history:
        if CREDENTIAL_PATTERN.search(question):
            result = "인증 정보는 채팅에 입력하지 마세요."
        else:
            result = answer_for_chat(question, intent, member_id, jsessionid, list(history), stream=True)
        chunks = iter([result]) if isinstance(result, str) else result
        complete_answer = []
        try:
            for chunk in redact_chunks(chunks, (jsessionid, conversation_id)):
                complete_answer.append(chunk)
                yield sse_event("chunk", {"text": chunk})
        finally:
            if hasattr(chunks, "close"):
                chunks.close()

        # done 전송이 성공한 뒤에만 generator가 다시 실행되어 기록됩니다.
        yield sse_event("done", {"completed": True})
        save_turn(history, question, "".join(complete_answer), intent)


# 예외를 클라이언트에 알릴 HTTP 상태 코드로 변환합니다.
def stream_error_status(exc):
    if isinstance(exc, HTTPException):
        return exc.status_code
    if isinstance(exc, TimeoutError):
        return 504
    if isinstance(exc, ConnectionError):
        return 503
    return 502


class ChatStreamingResponse(StreamingResponse):
    """첫 조각 전 오류와 연결 종료를 처리하는 SSE 응답입니다."""

    # 클라이언트 연결 종료를 감시하면서 답변을 전송합니다.
    async def __call__(self, scope, receive, send):
        async with anyio.create_task_group() as group:
            async def watch_disconnect():
                await self.listen_for_disconnect(receive)
                group.cancel_scope.cancel()

            group.start_soon(watch_disconnect)
            try:
                await self.stream_response(send)
            except OSError:
                # 연결이 끊긴 클라이언트에게 추가 이벤트를 전송하지 않습니다.
                pass
            finally:
                group.cancel_scope.cancel()

    # 첫 이벤트 확인 후 응답 헤더와 나머지 이벤트를 전송합니다.
    async def stream_response(self, send):
        events = self.events
        iteration_lock = Lock()
        # 대기 중인 다른 대화 요청이 기본 스레드 풀을 채워도 진행과 정리가 가능합니다.
        stream_limiter = anyio.CapacityLimiter(1)

        def next_event():
            with iteration_lock:
                return next(events, None)

        def close_events():
            # 작업 취소 시 이미 실행 중인 next()가 끝난 후에 닫습니다.
            with iteration_lock:
                events.close()

        try:
            # 응답 헤더를 보내기 전에 인증, 조회, 모델의 첫 조각을 확인합니다.
            try:
                event = await anyio.to_thread.run_sync(next_event)
            except Exception as exc:
                status = stream_error_status(exc)
                messages = {
                    400: "조회 조건을 확인해주세요.",
                    401: "로그인이 필요하거나 세션이 만료되었습니다.",
                    403: "접근 권한이 없습니다.",
                    422: "질문을 입력해주세요.",
                    502: "외부 서비스에서 응답을 생성하지 못했습니다.",
                    503: "외부 서비스에 연결할 수 없습니다.",
                    504: "응답 시간이 초과되었습니다.",
                }
                error = JSONResponse({"detail": messages.get(status, "요청 처리 중 오류가 발생했습니다.")}, status_code=status)
                await send({"type": "http.response.start", "status": status, "headers": error.raw_headers})
                await send({"type": "http.response.body", "body": error.body, "more_body": False})
                return

            await send({"type": "http.response.start", "status": self.status_code, "headers": self.raw_headers})
            while event is not None:
                await send({"type": "http.response.body", "body": event.encode("utf-8"), "more_body": True})
                try:
                    event = await anyio.to_thread.run_sync(next_event, limiter=stream_limiter)
                except Exception:
                    error = sse_event("error", {"message": "응답 생성 중 오류가 발생했습니다."})
                    await send({"type": "http.response.body", "body": error.encode("utf-8"), "more_body": True})
                    break
            await send({"type": "http.response.body", "body": b"", "more_body": False})
        finally:
            # 전송 실패나 취소가 발생해도 Ollama 연결과 대화 잠금을 정리합니다.
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(close_events, limiter=stream_limiter)


@app.post(
    "/chat/stream", response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
)
def chat_stream(
    request: ChatRequest,
    http_request: Request,
    jsessionid: Annotated[str | None, Cookie(alias="JSESSIONID")] = None,
    conversation_id: Annotated[str | None, Cookie(alias=CONVERSATION_COOKIE)] = None,
):
    # 현재 개발 환경은 동일 Origin 요청만 허용합니다.
    origin = http_request.headers.get("origin")
    if origin is not None and origin != f"{http_request.url.scheme}://{http_request.url.netloc}":
        raise HTTPException(status_code=403, detail="허용되지 않은 요청 Origin입니다.")

    response = ChatStreamingResponse(
        content=(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-store", "X-Accel-Buffering": "no"},
    )
    response.events = chat_events(request.question, jsessionid, conversation_id, response)
    return response
