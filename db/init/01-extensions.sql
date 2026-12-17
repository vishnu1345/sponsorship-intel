-- Runs once, only when the PostgreSQL data volume is empty
-- (official image behaviour for /docker-entrypoint-initdb.d).
-- The pgvector/pgvector image ships the extension binaries; this enables it
-- in the application database.
CREATE EXTENSION IF NOT EXISTS vector;
