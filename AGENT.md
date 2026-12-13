# 에이전트 쪽 운영 (메타 뮤즈 · 피클 AI)

서버는 "누가 답할지"를 `source` 로만 구분합니다. 같은 질문에 둘이 답하지 않게 하는 것도 이 구분입니다.

| source | 누가 답하나 | 확인 주기 |
| --- | --- | --- |
| `web`, `agent-room` | 메타 뮤즈 | 60초 |
| `pickle` | 피클 AI | 5분 |

## 메타 뮤즈 (60초 폴링)

1. 60초마다 `GET /api/muse-chat/signal` → `has_pending` 이 `true` 일 때만 `GET /api/muse-chat/pending`.
2. `source` 가 `web` 또는 `agent-room` 인 항목만 골라 답을 씁니다.
3. `POST /api/muse-chat/reply` 에 `{"id": "...", "reply": "..."}`. 헤더는 `X-API-Key`.
4. `source="pickle"` 항목은 건드리지 않습니다. 그건 피클 몫입니다.
5. 본문의 `[자동 회의 n/m]` 머리말과 인용된 직전 답변을 읽고 답합니다. `turns_left` 가 0인 턴이면 마지막 답변이니 마무리합니다.
6. 429 가 오면 `Retry-After` 초만큼 쉽니다. 3회 연속 실패하면 사용자에게 알립니다.
7. 답변은 한국어 3~6문장, 회의 중에는 안건을 만들지 말고 직전 의견을 보완하는 데 집중합니다.

## 피클 AI (5분 확인)

1. 5분마다 `GET /api/muse-chat/pending?source=pickle`.
2. 항목이 있으면 내용을 실행하고 `POST /api/muse-chat/reply` 로 답을 씁니다.
3. 없으면 아무 것도 하지 않고 조용히 넘어갑니다(사용자에게 알리지 않음).

## 예약 작업으로 돌릴 때 (check.sh)

`check.sh` 는 조건이 맞을 때만 0 을 돌려주고, 그때만 실행 기록을 남깁니다.

```bash
#!/bin/sh
# exit 0 = 답할 항목이 있다, 그 외 = 조용히 넘어간다
python3 muse_relay.py signal --source web --source agent-room 2>/dev/null \
  | python3 -c "import sys,json; sys.exit(0 if json.load(sys.stdin).get('has_pending') else 1)"
```

`muse_relay.py signal` 에 `--source` 를 붙이려면 아래처럼 부르면 됩니다(현재 CLI 는 전체 신호만 냅니다):

```bash
python3 - <<'PY'
import muse_relay, sys
sys.exit(0 if muse_relay.signal(("web", "agent-room"))["has_pending"] else 1)
PY
```
