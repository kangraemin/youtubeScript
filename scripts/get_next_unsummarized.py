#!/usr/bin/env python3
"""미요약 transcript 1편을 원자적으로 claim 후 fetch.

여러 세션이 동시에 실행돼도 같은 vid를 두 번 잡지 않도록
`FOR UPDATE SKIP LOCKED` + `summary_started_at` 타임아웃(10분) 사용.
Management API + Personal Access Token으로 raw SQL 실행
(PostgREST는 FOR UPDATE SKIP LOCKED 미지원).

메타데이터는 stdout JSON, transcript 본문은 /tmp/summarize_target.txt로 dump.
"""
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scripts.channel_config import SUMMARY_SLUGS, summary_window_sql

TARGET_PATH = "/tmp/summarize_target.txt"
CHUNK_SIZE = 320
CLAIM_TIMEOUT_MIN = 10
# 요약 범위는 채널 카테고리별 정책(channel_config.summary_days)이 정한다.
#   경제(시황·뉴스·투자미디어) 30일 / 교양 제한 없음.
# SUMMARY_CUTOFF_DAYS를 주면 그 값으로 전 채널을 일괄 덮어쓴다(일회성 소급 작업용).
# 정렬은 항상 published_at DESC — 범위와 무관하게 최근 영상부터 처리된다.
CUTOFF_OVERRIDE = os.environ.get("SUMMARY_CUTOFF_DAYS")


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _env(name: str) -> str:
    v = os.environ.get(name)
    if v:
        return v
    # .env.local 우선, 그다음 EXTRA_ENV_FILE(환경변수나 .env.local 에 적은 다른 env 파일), ~/.claude/.env
    local = os.path.join(PROJECT_ROOT, ".env.local")
    extra = os.environ.get("EXTRA_ENV_FILE") or _read_env(local, "EXTRA_ENV_FILE")
    for p in (local, extra, "~/.claude/.env"):
        v = _read_env(p, name)
        if v:
            return v
    return ""


def _read_env(path: str, name: str) -> str:
    p = os.path.expanduser(path)
    if not os.path.isfile(p):
        return ""
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line.startswith(f"{name}="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def _project_ref() -> str:
    # youtubeScript는 NEXT_PUBLIC_SUPABASE_URL이 정본 (.env.local)
    url = _env("NEXT_PUBLIC_SUPABASE_URL") or _env("SUPABASE_URL")
    # https://<ref>.supabase.co
    return url.replace("https://", "").split(".", 1)[0]


def run_sql(query: str) -> list:
    pat = _env("SUPABASE_PAT")
    ref = _project_ref()
    if not pat or not ref:
        raise SystemExit("SUPABASE_PAT / project ref 미설정")
    req = urllib.request.Request(
        f"https://api.supabase.com/v1/projects/{ref}/database/query",
        data=json.dumps({"query": query}).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {pat}",
            "Content-Type": "application/json",
            # Cloudflare 1010 차단 우회 — urllib 기본 UA는 블록됨
            "User-Agent": "curl/8.7.1",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


RAWDATA_DIR = os.path.join(PROJECT_ROOT, "rawdata", "transcripts")


def main() -> int:
    slugs_sql = ",".join(f"'{s}'" for s in SUMMARY_SLUGS)
    if CUTOFF_OVERRIDE:
        window = f"published_at >= NOW() - INTERVAL '{int(CUTOFF_OVERRIDE)} days'"
    else:
        window = summary_window_sql()
    # transcript 본문은 DB에 없다(로컬 rawdata가 단일 소스). has_transcript로 큐 판정.
    query = f"""
    UPDATE public.transcripts
    SET summary_started_at = NOW()
    WHERE vid = (
      SELECT vid FROM public.transcripts
      WHERE summary IS NULL
        AND has_transcript = true
        AND screened_out = false
        AND channel_slug IN ({slugs_sql})
        AND {window}
        AND (summary_started_at IS NULL
             OR summary_started_at < NOW() - INTERVAL '{CLAIM_TIMEOUT_MIN} minutes')
      ORDER BY published_at DESC
      LIMIT 1
      FOR UPDATE SKIP LOCKED
    )
    RETURNING vid, channel, channel_slug, title, published_at, url;
    """

    # claim → 로컬 transcript 파일 읽기. 로컬 파일이 없으면 park(재claim 방지) 후 다음 후보.
    while True:
        rows = run_sql(query)
        if not rows:
            try:
                os.remove(TARGET_PATH)
            except FileNotFoundError:
                pass
            print(json.dumps({"empty": True}))
            return 0

        row = rows[0]
        src = os.path.join(RAWDATA_DIR, row["channel_slug"], row["vid"] + ".txt")
        if os.path.isfile(src) and os.path.getsize(src) > 0:
            with open(src, encoding="utf-8") as f:
                t = f.read()
            break

        # 로컬 본문 없음 → far-future로 park(다시 claim되지 않게) 후 다음 후보로.
        run_sql(
            "UPDATE public.transcripts SET summary_started_at = '2099-01-01' "
            f"WHERE vid = '{row['vid']}'"
        )
        print(f"  [skip] {row['vid']}: 로컬 transcript 없음 → park", file=sys.stderr)

    # 병렬 sub-agent들이 동시에 호출하면 /tmp/summarize_target.txt가 서로 덮어씀.
    # vid 기반 고유 경로 사용해 race 방지.
    target_path = f"/tmp/summarize_target_{row['vid']}.txt"
    with open(target_path, "w", encoding="utf-8") as f:
        f.write(t)
    # 하위 호환: 기존 경로도 갱신 (단일 세션용)
    with open(TARGET_PATH, "w", encoding="utf-8") as f:
        f.write(t)

    lines = t.count("\n") + (1 if t and not t.endswith("\n") else 0)
    row["transcript_path"] = target_path
    row["transcript_chars"] = len(t)
    row["transcript_lines"] = lines
    row["chunk_size"] = CHUNK_SIZE
    row["read_chunks"] = -(-lines // CHUNK_SIZE) if lines else 0

    print(json.dumps(row, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
