"""CSV 기반 건강 지식 로딩 및 검색 모듈."""

import csv
import logging
import re
from collections import Counter
from pathlib import Path


# 건강 지식 자료 위치와 필수 컬럼을 지정합니다.
CSV_PATH = Path(__file__).resolve().parent.parent / "data" / "health_knowledge.csv"
REQUIRED_COLUMNS = {"category", "question", "answer", "keywords", "source", "updated_at"}
logger = logging.getLogger(__name__)


def load_knowledge() -> list[dict[str, str]]:
    """건강 지식 CSV를 읽고 오류가 발생하면 빈 리스트를 반환합니다."""
    try:
        with CSV_PATH.open(encoding="utf-8", newline="") as file:
            # CSV의 첫 행을 컬럼명으로 사용하여 기록을 딕셔너리로 읽습니다.
            reader = csv.DictReader(file, strict=True)
            columns = reader.fieldnames or []
            missing_columns = REQUIRED_COLUMNS - set(columns)
            if missing_columns:
                logger.warning("CSV 필수 컬럼 누락: %s", ", ".join(sorted(missing_columns)))
                return []

            if len(columns) != len(REQUIRED_COLUMNS):
                logger.warning("CSV 컬럼 수 오류: %s", CSV_PATH)
                return []

            # 모든 행을 읽은 뒤 필수 데이터가 있는지 검사합니다.
            rows = list(reader)
            for row in rows:
                if None in row or any(not row[column] or not row[column].strip()
                                     for column in REQUIRED_COLUMNS):
                    logger.warning("CSV 데이터 형식 또는 필수 값 오류: %s", CSV_PATH)
                    return []

            return rows
    except FileNotFoundError:
        logger.warning("CSV 파일을 찾을 수 없습니다: %s", CSV_PATH)
    except (OSError, UnicodeError, csv.Error) as exc:
        logger.warning("CSV 읽기 오류 (%s): %s", CSV_PATH, exc)

    return []


def search_knowledge(question: str) -> list[dict[str, str]]:
    """질문과 키워드를 비교하여 관련성이 높은 건강 지식 최대 3건을 반환합니다."""
    question = question.strip().casefold()
    if not question:
        return []

    rows = load_knowledge()
    scored_results = []
    for row in rows:
        stored_question = row["question"].strip().casefold()
        score = 0

        # 질문 일치 정도에 따라 점수를 부여합니다.
        if question == stored_question:
            score += 5
        elif question in stored_question or stored_question in question:
            score += 3

        # 키워드가 질문에 포함된 경우 추가 점수를 부여합니다.
        keywords = row["keywords"].split(",")
        for keyword in keywords:
            keyword = keyword.strip().casefold()
            if keyword and keyword in question:
                score += 1

        if score > 0:
            scored_results.append((score, row))

    # 기존 검색이 실패한 경우에만 반복되는 구체적인 주제어를 활용합니다.
    if not scored_results:
        question_words = re.findall(r"\w+", question)
        general_words = {
            "건강", "식단", "영양", "운동", "수분", "정보", "방법", "역할", "기능",
            "효과", "이유", "기준", "종류", "시간", "섭취", "관리", "기록",
        }
        particles = ("은", "는", "이", "가", "을", "를", "의", "에", "에는", "에도", "과", "와", "도", "만", "이란", "란")

        for row in rows:
            topics = Counter()
            keywords = {keyword.strip().casefold() for keyword in row["keywords"].split(",")}
            for keyword in keywords:
                words = keyword.split()
                if len(words) >= 2 and len(words[0]) >= 2:
                    topics[words[0]] += 1

            score = 0
            for topic, count in topics.items():
                if count < 2 or topic in general_words:
                    continue
                if topic in question_words or any(topic + particle in question_words for particle in particles):
                    score += 1

            if score > 0:
                scored_results.append((score, row))

    # 점수가 높은 순서로 정렬하고 상위 세 건을 반환합니다.
    scored_results.sort(key=lambda result: result[0], reverse=True)
    return [row for score, row in scored_results[:3]]
