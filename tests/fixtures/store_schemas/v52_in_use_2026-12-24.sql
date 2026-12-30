-- Store version 52 as it first ran on a store in use, on 2026-12-24. Never edit this file:
-- a later change is a step of its own (tests/test_managers.py).
CREATE TABLE IF NOT EXISTS manager_board (
    project_id     TEXT NOT NULL,
    name           TEXT NOT NULL,
    board_id       TEXT NOT NULL,
    work           TEXT,
    brief          TEXT,
    added_by       TEXT,
    added_at       TEXT NOT NULL,
    split_from     TEXT,
    split_session  TEXT,
    closed_at      TEXT,
    PRIMARY KEY (project_id, name)
);
ALTER TABLE team_task ADD COLUMN manager TEXT;
ALTER TABLE team_event ADD COLUMN manager TEXT;
ALTER TABLE fleet_agent ADD COLUMN manager TEXT;
CREATE TRIGGER IF NOT EXISTS fleet_agent_manager AFTER INSERT ON fleet_agent
WHEN NEW.manager IS NULL AND (SELECT COUNT(*) FROM manager_board
    WHERE project_id = NEW.project_id AND closed_at IS NULL) > 1
BEGIN
 UPDATE fleet_agent SET manager = COALESCE(
    (SELECT manager FROM fleet_agent WHERE project_id = NEW.project_id AND id <> NEW.id
        AND manager IS NOT NULL AND session_id = NEW.session_id
        ORDER BY created_at DESC LIMIT 1),
    CASE WHEN NEW.role = 'manager' THEN NEW.label END,
    (SELECT manager FROM fleet_agent WHERE project_id = NEW.project_id AND id <> NEW.id
        AND manager IS NOT NULL AND session_id = NEW.spawned_by
        ORDER BY created_at DESC LIMIT 1),
    (SELECT manager FROM fleet_agent WHERE project_id = NEW.project_id AND id <> NEW.id
        AND manager IS NOT NULL AND label = NEW.label
        ORDER BY created_at DESC LIMIT 1))
 WHERE id = NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS team_task_manager AFTER INSERT ON team_task
WHEN NEW.manager IS NULL AND (SELECT COUNT(*) FROM manager_board
    WHERE board_id = NEW.project_id AND closed_at IS NULL) > 1
BEGIN
 UPDATE team_task SET manager = CASE
    WHEN NEW.created_by IS NOT NULL AND EXISTS (
        SELECT 1 FROM fleet_agent WHERE session_id = NEW.created_by)
    THEN (SELECT manager FROM fleet_agent WHERE session_id = NEW.created_by
        ORDER BY created_at DESC LIMIT 1)
    ELSE '@project' END
 WHERE id = NEW.id;
END;
