# 위키 원문 입력 규칙

원문 → 위키 편입은 `scripts/run_public_wiki_rollout.py`(systemd 타이머)가 맡고, 단계별 동작은
[wiki-source-compilation.md](wiki-source-compilation.md)에 있다. 옛 `reports/wiki_distillation.py`
증류기는 은퇴 후 삭제됐다. 이 문서는 수집 단계에서 지키는 원문 입력 규칙만 남긴다.

## 원문 게이트 (`reports/wiki_source_revision.py`)

- 원문은 보관된 raw/text/manifest 경로가 서로 일치하고, 제공자·URL·추출 범위가 manifest와 같으며,
  manifest가 완전한 본문이라고 밝힌 경우에만 쓴다. 미리보기·부분 본문은 `body_incomplete`로 거부한다.
- 본문당 20,000자(`MAX_SOURCE_ARTICLE_CHARS`)를 넘으면 자르지 않고 분할 경로로만 처리한다.
- `article_is_eligible`·`full_body_source_class`가 출처 유형을 판정한다.
  Telegram/Arca 전문은 제공자·HTTPS 출처·추출 범위·완전성이 맞아야 커뮤니티 출처로 쓴다.
  제공자별 URL 검증은 일반 뉴스 분류로 우회할 수 없다.
- FRED 시리즈 설명은 `series_notes`로 분류해 정의 자료로 쓴다. 숫자 스냅샷은 수집 기록을
  유지하되 기사 입력에서는 제외한다.

## 출처 식별자

- 출처 URL과 원본·추출 본문 경로는 4,096자 이내에서 식별자를 그대로 유지한다.
  긴 참조를 잘라 다른 주소로 만들지 않고 상한 초과는 제외한다.
  보관 경로 보존은 reports의 raw/text 하위로 제한하며 민감값과 다른 개인 경로의 마스킹은 유지한다.
  과거에 이미 잘리거나 마스킹된 참조는 복원되지 않는다.
- 출처 중복·위키 연결 검사는 잘린 URL 접두사가 아닌 전체 식별자로 비교한다.

## 공개 Telegram 메시지

- 전체 추출 본문은 `body_raw`와 보관 텍스트에 저장한다. 3,000자 제한은 표시·분류용 텍스트에만 적용한다.
- 같은 채널의 정확한 메시지 URL과 공개 메시지 카드가 확인된 경우에만 `public_message` 완전성을 남긴다.
  제목 대체 경로는 미리보기로 표시하고 위키 입력에 쓰지 않는다.
- 이 완전성은 메시지의 텍스트 범위이며, 첨부 이미지·연결된 외부 기사까지 읽었다는 뜻은 아니다.
  원본 HTML은 직렬화된 메시지 DOM 조각이다.
- 기존 미리보기는 이력에 남기고 새 전문을 추가하며, 같은 전문 재수집은 중복 제거한다.

## 검증

`.venv/bin/python -m pytest -q tests/test_wiki_full_body_source_types.py tests/test_telegram_fulltext_pipeline.py tests/test_wiki_source_reference_identity.py tests/test_wiki_fred_note_pipeline.py`
