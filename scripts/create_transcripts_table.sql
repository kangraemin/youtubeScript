CREATE TABLE IF NOT EXISTS public.transcripts (
    vid        TEXT PRIMARY KEY,
    channel    TEXT NOT NULL,
    channel_slug TEXT NOT NULL,
    title      TEXT NOT NULL,
    published_at DATE,
    collected_at TIMESTAMPTZ,
    transcript TEXT,
    url        TEXT,
    created_at TIMESTAMPTZ DEFAULT now(),
    updated_at TIMESTAMPTZ DEFAULT now()
);

CREATE INDEX IF NOT EXISTS transcripts_channel_slug_idx ON public.transcripts (channel_slug);
CREATE INDEX IF NOT EXISTS transcripts_published_at_idx ON public.transcripts (published_at);

-- 수집·요약 코드가 쓰는 컬럼(멱등). 이미 있는 DB에서는 아무것도 바꾸지 않는다.
ALTER TABLE public.transcripts
  ADD COLUMN IF NOT EXISTS has_transcript BOOLEAN NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS screened_out BOOLEAN NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS summary_started_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS duration_sec INTEGER;
