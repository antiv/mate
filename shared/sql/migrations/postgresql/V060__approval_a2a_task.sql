-- Migration: approvals, the A2A task an approval request holds (#498, Approvals 5.1)
-- Version: V060
-- Database: PostgreSQL
--
-- a2a_task_id: for a request an A2A run made, the task that run serves. The inbox's
-- or Slack's decision resumes the run through that task, so the A2A caller sees it
-- leave input-required. NULL for every other run, and for requests recorded before.

ALTER TABLE approval_requests ADD COLUMN a2a_task_id VARCHAR(255);
