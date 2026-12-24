-- Migration: the conversation a span belongs to (#649, part 3)
-- Version: V081
-- Database: PostgreSQL
--
-- trace_spans.session_id: the session a span names in its attributes, so that deleting a
-- conversation finds its traces without reading the JSON of every span. NULL on a span
-- that names none. Spans written before are filled in here.

ALTER TABLE trace_spans ADD COLUMN session_id VARCHAR(255);

UPDATE trace_spans SET session_id = LEFT(COALESCE(
    attributes->>'gen_ai.conversation.id',
    attributes->>'gcp.vertex.agent.session_id'), 255);

CREATE INDEX idx_trace_spans_session_id ON trace_spans (session_id);
