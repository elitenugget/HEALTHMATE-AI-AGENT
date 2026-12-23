# HEALTHMATE AI AGENT

HEALTHMATE의 독립적인 건강 상담 AI 서비스입니다. FastAPI와 로컬 Ollama 모델을 이용해 건강 지식 질문, 일반 대화, 인증된 회원의 건강 기록 조회를 처리합니다.

## 주요 기능

- 한국어 답변 생성 및 SSE 실시간 스트리밍
- CSV 건강 지식 40건 검색(식단·영양·운동·수분)
- 규칙 기반 질문 의도 분류 및 조회 도구 선택
- Spring Security 세션을 이용한 본인 건강 기록 조회
- 사용자별 최근 대화 10쌍 유지(메모리 기반)
- HEALTHMATE React의 로그인 후 표시되는 플로팅 채팅 위젯

## 사용 기술

| 기술 | 버전 / 역할 |
|---|---|
| Python | 3.13 |
| FastAPI | 0.168.3 / 채팅 API 및 화면 제공 |
| Uvicorn | 0.58.0 / ASGI 서버 실행 |
| httpx | 0.29.0 / Spring Boot API 호출 |
| Pydantic | 2.14.4 / 요청·응답 검증 |
| ollama | 0.6.5 / 로컬 모델 호출 |
| Ollama 모델 | gemma3:4b |
| CSV | Python 내장 csv 모듈 |

## 프로젝트 구조

```text
HEALTHMATE_AI_AGENT/
├── app/
│   ├── main.py           # FastAPI, 대화 기록, SSE 및 채팅 화면
│   ├── agent.py          # 질문 의도 분류 및 도구 선택
│   ├── knowledge.py      # CSV 건강 지식 로딩 및 검색
│   ├── healthmate_api.py # 인증 세션 확인 및 개인 기록 조회
│   └── ollama_client.py  # 모델 요청, 답변 생성 및 오류 처리
├── data/
│   └── health_knowledge.csv
├── static/
│   ├── chat.html
│   ├── chat.css
│   └── chat.js
└── README.md
```

## 질문 처리 흐름

```mermaid
flowchart TD
    Q["사용자 질문"] --> I["의도 분류"]
    I -->|일반 건강 지식| K["CSV 검색"]
    I -->|개인 건강 기록| S["Spring Security 세션 확인"]
    S --> A["HEALTHMATE GET API"]
    I -->|일반 대화| O["Ollama 답변 생성"]
    K --> O
    A --> O
    O --> R["JSON 또는 SSE 응답"]
```

## 채팅 API

| 메서드 | 경로 | 설명 |
|---|---|---|
| POST | /chat | JSON 답변 반환 |
| POST | /chat/stream | SSE 스트리밍 답변 |
| GET | /chat-ui | React 위젯에서 표시할 채팅 화면 |
| GET | /docs | Swagger UI |

요청 예시:

```json
{"question": "단백질은 왜 필요한가요?"}
```

JSON 응답 형식:

```json
{"answer": "..."}
```

SSE 이벤트는 chunk, done, error 형식으로 전달됩니다.

## 개인 기록 조회 도구

개인 기록 요청 시 기존 Spring Boot의 /api/members/me를 통해 인증된 회원을 확인합니다.

| 도구 | 기존 GET API |
|---|---|
| get_meal_records | /api/meal-diaries/by-member |
| get_exercise_records | /api/exercise-diaries/by-member |
| get_water_records | /api/water-intakes/by-date |
| get_body_measurements | /api/body-measurements/by-period |
| get_health_goals | /api/health-goals/by-member |
| get_recipes | /api/recipes/search |

사용자 질문에 입력된 임의 회원번호로 인증을 대신하지 않습니다. AI AGENT는 Oracle에 직접 연결하지 않고 Spring Boot의 기존 조회 API를 이용합니다.

## 실행 방법

### 1. Ollama

Ollama가 실행 중이고 gemma3:4b 모델이 로컬에 설치되어 있는지 확인합니다.

```powershell
ollama list
```

### 2. FastAPI

기존 Python 가상환경을 활성화한 뒤 HEALTHMATE_AI_AGENT 프로젝트 루트에서 실행합니다.

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

- FastAPI: http://localhost:8000
- Swagger UI: http://localhost:8000/docs
- HEALTHMATE Spring Boot: http://localhost:8088
- HEALTHMATE React: http://localhost:5173

Spring Boot 및 React를 실행하고, React에서 로그인한 후 표시되는 AI 건강 상담 위젯을 이용합니다.

## 데이터 및 보안

- CSV는 일반 건강 지식과 출처를 제공하며 모델 학습용 데이터로 사용하지 않습니다.
- 개인 기록은 기존 API를 통해 인증된 회원의 조회 권한 범위에서 가져옵니다.
- 조회 결과가 없거나 API 오류가 발생한 경우 이를 구분하여 응답합니다.
- 세션 쿠키 또는 비밀번호를 모델에 전달하지 않습니다.
- 대화 기록은 서버 메모리에서 관리하며 최대 256개 대화, 유휴 만료 30분, 최근 질문·답변 10쌍 제한을 적용합니다.
- 서버 재시작 시 메모리 대화 기록이 초기화됩니다.
- 건강 답변은 일반적인 참고 정보이며 의료 진단이나 약물 처방 기능은 제공하지 않습니다.

