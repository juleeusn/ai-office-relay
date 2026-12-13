# AI 비서실 릴레이 (Private)

대시보드 · 메타 뮤즈 · 피클 AI 사이에서 말을 나르는 얇은 서버입니다.
FastAPI + Uvicorn, 상태는 `/tmp` JSON, 무료 Render 플랜($0/month) 기준입니다.

```
app/
  main.py       # 엔드포인트, 인증 의존성, CORS
  auth.py       # Google ID 토큰 검증 + 24시간 HMAC 세션 토큰
  store.py      # /tmp JSON 원자적 저장, 최대 100건 유지(pending·미확인 보존)
  meeting.py    # 자동 회의 턴 생성 규칙(1~10턴, 번갈아 생성, 종료 조건)
  ratelimit.py  # 분당 요청 제한(슬라이딩 윈도)
  config.py     # 환경변수만 읽는다
muse_relay.py   # 뮤즈·피클이 쓰는 헬퍼 (표준 라이브러리만)
tests/          # pytest 43개
render.yaml     # plan: free, $0/month
.env.example    # 환경변수 목록(값 없음)
```

## 인증 두 갈래

| 누가 | 어떻게 | 쓰는 곳 |
| --- | --- | --- |
| 대시보드(브라우저) | `POST /api/auth/google` → 세션 토큰 24시간, `Authorization: Bearer` | 웹 |
| 메타 뮤즈 · 피클 | `X-API-Key: <RELAY_SHARED_KEY>` | 서버·에이전트 |

`POST /api/auth/google` 은 Google 이 서명한 ID 토큰을 검증하고 `ALLOWED_EMAILS` 목록과 대조합니다.
세션 토큰은 `SESSION_SECRET`(없으면 `RELAY_SHARED_KEY`에서 파생)으로 서명한 HMAC 이라 서버가 상태를 들고 있지 않아도 됩니다.

## 엔드포인트

| 메서드 | 경로 | 설명 |
| --- | --- | --- |
| POST | `/api/auth/google` | `{id_token}` → `{token, expires_at, email}` |
| POST | `/api/muse-chat/send` | 지시 넣기 `{message, target: muse\|pickle, meeting_turns: 1~10, topic?}` |
| GET | `/api/muse-chat/signal` | `{has_pending}` — 60초 폴링에서 먼저 부르는 값 |
| GET | `/api/muse-chat/pending` | 답할 항목 목록 (`?source=web&source=agent-room`, `?source=pickle`) |
| POST | `/api/muse-chat/reply` | `{id, reply}` — pending → done, 회의면 다음 턴 생성 |
| GET | `/api/muse-chat/replies` | 완료된 답변 (`?since=`, `?limit=`) |
| POST | `/api/muse-chat/ack` | `{id}` 또는 `{ids:[...]}` — 대시보드가 화면에 띄운 뒤 호출 |
| GET | `/api/agent-chat/feed` | 대기+완료 시간순 읽기 전용 (`?limit=`) |
| GET | `/healthz` | 인증 없이 상태 확인 |

항목 필드: `id, message, source(web|agent-room|pickle), status(pending|done), reply, created_at, replied_at, acked, meeting_id, topic, turn_index, max_turns, turns_left`
표시용으로 `origin(user|muse)` 과 `created_by`(이메일 또는 `agent`)가 하나씩 더 붙습니다.

## 자동 회의 규칙

- `meeting_turns` 1~10 (기본 1). 1이면 1회 질문, 2 이상이면 회의. 범위를 벗어나면 **422**.
- 첫 턴은 `source="agent-room"`(메타 뮤즈).
- `/reply` 로 `pending → done` 이 될 때만 다음 턴을 큐에 넣습니다.
  뮤즈(`web`·`agent-room`) 다음은 `pickle`, `pickle` 다음은 `agent-room` 으로 번갈아 생성.
- 본문에 `[자동 회의 n/max] 주제: …` 머리말과 상대 직전 답변 인용(`> 피클 AI의 직전 답변: …`)을 넣어 맥락을 넘깁니다.
- `turns_left = max_turns - turn_index`, 0이면 종료(다음 턴 없음).
- 무한루프 방지 3종
  1. 턴 상한 1~10 (범위 밖 422)
  2. 같은 `/reply` 를 다시 보내도 다음 턴을 만들지 않음(200 + `idempotent: true`)
  3. 같은 회의에 `pending` 턴이 있으면 추가 생성 금지

## 로컬 실행

```bash
cd work/ai-office-relay
python3 -m pip install -r requirements.txt -r requirements-dev.txt
export RELAY_SHARED_KEY="$(...)"; export GOOGLE_CLIENT_ID="..."; export ALLOWED_EMAILS="you@example.com"
export STATE_PATH=/tmp/ai-office-relay/state.json
uvicorn app.main:app --reload --port 8080
python3 -m pytest            # 43 passed
```

## Render 배포

1. 이 저장소를 Render 에 연결하면 `render.yaml` 이 그대로 읽힙니다. 플랜은 `free`($0/month).
2. Environment 에 값을 넣습니다: `RELAY_SHARED_KEY`(금고 값), `GOOGLE_CLIENT_ID`, `ALLOWED_EMAILS`, `ALLOWED_ORIGINS`.
   `SESSION_SECRET` 은 `generateValue: true` 로 자동 생성됩니다.
3. 배포 후 `GET /healthz` 가 `{"ok":true,...}` 를 돌려주면 준비 완료. 그 주소를 대시보드 `config.js` 의 `RELAY_URL` 에 넣습니다.

무료 플랜은 15분 미사용 시 잠들고, 재시작하면 `/tmp` 가 비워집니다. 기록을 남기려면 `render.yaml` 에 디스크를 붙이거나 Gist 백업(`SNAPSHOT_GIST_ID` + `GITHUB_TOKEN`)을 쓰세요.

## 뮤즈·피클 쪽 사용

```bash
export RELAY_URL="https://ai-office-relay.onrender.com"
export RELAY_SHARED_KEY="(금고 값, 화면에 출력하지 않는다)"

python3 muse_relay.py signal                  # has_pending
python3 muse_relay.py pending                 # source=web·agent-room
python3 muse_relay.py reply --id <id> --text "답변"
python3 muse_relay.py feed --limit 30
```

에이전트 쪽 운영 방법은 [AGENT.md](AGENT.md) 를 보세요.
