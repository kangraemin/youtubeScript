-- 공개 키로 누구나 고치고 지울 수 있던 표를 잠근다. 수집기와 서버는 service_role 이라 영향이 없다.
ALTER TABLE transcripts ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Public read transcripts" ON transcripts;
CREATE POLICY "Public read transcripts" ON transcripts FOR SELECT TO anon, authenticated USING (true);
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON transcripts FROM anon, authenticated;
ALTER TABLE usage_cumulative ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON usage_cumulative FROM anon, authenticated;
ALTER TABLE _audit_backup_1103 ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON _audit_backup_1103 FROM anon, authenticated;
ALTER TABLE _audit_vbackup_1103 ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON _audit_vbackup_1103 FROM anon, authenticated;
