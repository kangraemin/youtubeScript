# 유튜브 주식·경제 다이제스트 (youtubeScript)

긴 주식·경제 유튜브 영상을 다 보지 않아도 결론과 근거를 2분 안에 읽고, 볼지 말지 정하게 돕는 요약 사이트와 그 뒤의 수집 파이프라인이에요.

**사이트: <https://web-green-kappa-79.vercel.app>**

## 어떤 결과가 나오나

15분짜리 반도체 시황 인터뷰를 정리한 [실제 예시](docs/reviews/2026-10-05/v3/ik7NF4JbYwA.v3.json)에서 일부를 옮겼어요.

> **판정: 훑기.** 6:33~9:20 구간이 가장 밀도 높음
>
> **핵심 포인트 (3:54)** 시총 비중 50% < 이익 비중 70%+ → 아직 과열 고점 아님
> 근거 발언: "시가 총액 비중이 50%가 약간 넘습니다."

항목마다 시각이 붙어 있어서, 누르면 유튜브의 그 장면으로 바로 가요.

사이트에서는 이런 걸 할 수 있어요.

- 11개 채널의 요약을 최신순이나 채널별로 봐요.
- 회사 이름이나 티커로 검색해요. 어디에서 일치했는지 문장 조각으로 보여 줘요.
- 매수·매도 발언, 조건별 시나리오, 숫자, 용어 풀이, 챕터를 따로 봐요.

요약은 출연자의 말을 정리한 것이고 투자 권유가 아니에요.

## 어떻게 돌아가나

```mermaid
flowchart LR
  Y[YouTube] -->|"목록: Data API"| C[수집기]
  Y -->|"자막: Playwright"| C
  C --> F[로컬 자막 파일]
  F -->|영상 정보와 자막 유무만| D[(Supabase)]
  F --> S[Claude Code 에이전트 요약]
  D -->|다음 할 일| S
  S --> V{기계 검증}
  V -->|통과| D
  V -->|위반| S
  D --> W[Next.js 사이트]
```

수집 대상은 17개 채널이고 그중 11개만 요약해요. 자막 전문은 DB에 올리지 않고 로컬 파일로만 둬요.

## 눈여겨볼 점

**원문에 없는 인용은 저장 전에 걸러요.**
요약 AI가 만든 JSON을 [`save_summary.py`](scripts/save_summary.py)가 저장 직전에 자막 원문과 대조해요. 인용문이 원문에 없거나, 같은 인용을 두 번 썼거나, 분량이 넘치거나, 챕터가 영상의 85% 지점까지 가지 못하면 거절하고 이유를 돌려줘요. 자막 파일을 찾지 못하면 원문 대조는 건너뛰어요. 마지막 조건은 AI가 긴 영상을 앞부분만 읽고 끝내는 일을 잡으려는 거예요.

**요약이 원문보다 길어지는 문제를 재고 고쳤어요.**
처음에는 빠짐없이 뽑는 13칸짜리 형식을 썼어요. 요약 110건을 골라 [검토해 보니](docs/reviews/2026-10-05/REPORT.md) 65건이 원문보다 길었고, 인용의 29%가 다른 칸과 겹쳤어요. 그래서 독자가 먼저 결론을 보는 [지금 형식](prompts/summary-guidelines.md)으로 바꾸고, "한 사실은 한 곳에만"과 분량 상한을 규칙으로 넣었어요. 예전 요약도 사이트에서 그대로 보여요.

**자막 화면이 막히면 플레이어가 받은 자막을 써요.**
유튜브가 자막 패널을 막을 때도 플레이어는 자기 자막을 받아요. [수집기](scripts/crawl_youtube_transcripts.py)는 자막 API를 직접 부르지 않아요. 필요하면 자막 버튼을 켠 뒤, 페이지가 받은 응답을 읽어 5초 단위로 묶어요. 광고 자막이 섞이지 않게 영상 번호도 확인해요.

**멈출 때를 아는 수집기예요.**
연속으로 8번 실패하면 그 채널을 접고, 90분이 지나면 다음 영상을 시작하지 않아요. 수집과 빈 자막 채우기는 [같은 잠금](run-crawl.sh)을 써서 겹쳐 돌지 않아요. 두 작업이 겹쳐 17일 동안 한 건도 모으지 못한 사고 뒤에 넣은 장치예요.

**여러 에이전트가 같은 영상을 두 번 잡지 않아요.**
[다음 할 일을 고르는 SQL](scripts/get_next_unsummarized.py)이 `FOR UPDATE SKIP LOCKED`로 한 편씩 떼어 줘요. 10분 안에 끝나지 않은 일은 다시 대기열로 돌아가요. 남은 편수를 알려 주면 [배치 작업](.claude/workflows/summarize-batch.js)이 에이전트 수를 그만큼만 띄워요.

## 시작하기

### 사이트만

```bash
cd web
npm install
npm run dev   # http://localhost:3000
```

`web/.env.local`에 `NEXT_PUBLIC_SUPABASE_URL`과 `NEXT_PUBLIC_SUPABASE_ANON_KEY`가 필요해요. 배포 방법은 [web/README.md](web/README.md)에 있어요.

### 수집과 요약

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chromium

# 자막 모으기 → DB에 목록 올리기
.venv/bin/python scripts/crawl_youtube_transcripts.py --headless --workers 3 --max-minutes 90
.venv/bin/python scripts/upload_transcripts.py
```

요약은 Claude Code에서 `.claude/workflows/summarize-batch.js` 작업으로 돌려요.

| 환경변수 (`.env.local`) | 쓰는 곳 |
|---|---|
| `YOUTUBE_API_KEY` | 채널의 영상 목록 |
| `NEXT_PUBLIC_SUPABASE_URL` | DB 주소 |
| `NEXT_PUBLIC_SUPABASE_ANON_KEY` | 사이트에서 읽기 |
| `SUPABASE_SERVICE_ROLE_KEY` | 수집·요약 저장 |
| `SUPABASE_PAT` | 요약할 영상 고르기 |
| `REVALIDATE_URL`, `REVALIDATE_SECRET` | 저장 직후 사이트 캐시 비우기 (선택) |

채널을 더할 때는 수집기의 `CHANNELS`, [`channel_config.py`](scripts/channel_config.py), [`web/lib/channels.ts`](web/lib/channels.ts)를 함께 고쳐요.

## 폴더

```
scripts/    수집, 업로드, 요약 저장, 테이블·함수 SQL, 예약 실행 스크립트
prompts/    요약 형식과 규칙의 기준 문서
web/        Next.js 15 사이트
worker/     먹방 채널 5곳에서 식당을 뽑는 별도 작업 (Claude Haiku + 네이버 검색)
tests/      셸 테스트 23개
docs/       사이트와 요약 품질 검토 기록
```

`worker/`는 다녀간 식당을 영상 설명에서 먼저 찾고, 없을 때만 자막을 AI에 넘겨요. AI 비용 상한은 한 번 실행에 2달러가 기본이에요.

## 테스트

```bash
bash tests/test-summary-v3-validate.sh   # 요약 검증 규칙 (DB 필요 없음)
cd web && node --test tests/reader.test.cjs
```

`tests/`의 일부는 실제 DB에 연결하고 데이터를 바꿔요. 실행하기 전에 내용을 먼저 확인하세요.

## 알려진 한계

- 예약 실행 스크립트와 요약 작업에 만든 사람 컴퓨터의 폴더 경로가 적혀 있어요. 다른 곳에서 쓰려면 고쳐야 해요.
- 잠금에 macOS의 `lockf` 명령을 써요.
- 저장소의 SQL만으로는 DB를 처음부터 만들 수 없어요. `has_transcript`, `screened_out`, `summary_started_at`, `duration_sec` 열을 더하는 SQL이 빠져 있어요.
- 유튜브 화면 구조에 기대고 있어서, 화면이 바뀌면 자막 수집이 멈출 수 있어요.
- 자막은 자동 생성된 것이 많아 이름과 숫자가 틀릴 수 있고, 인용문에도 그대로 남아요.
