-- Enable pgvector extension for high-performance semantic search
CREATE EXTENSION IF NOT EXISTS vector;

-- Increase maximum concurrent connections for high-throughput enterprise workloads
ALTER SYSTEM SET max_connections = 150;
