-- Migration: approvals, the approver role (#424, Approvals 3)
-- Version: V058
-- Database: PostgreSQL
--
-- approver_role: the agent role of the workspace whose members may decide the
-- request, besides its owners and admins, from the agent's require_confirmation
-- settings when it was recorded. NULL: owners and admins only, as before. A member
-- never decides a request of their own run.

ALTER TABLE approval_requests ADD COLUMN approver_role VARCHAR(100);
