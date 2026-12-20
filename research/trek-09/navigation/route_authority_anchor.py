"""Opt-in SDD-102 authority that invalidates route starts after an intervening motion."""
from navigation.observed_route_authority import ObservedRouteAuthority

VERSION = "1.3.0"


class AnchorRouteAuthority(ObservedRouteAuthority):
    """Use a dedicated database. Every movement of this robot must enter through this owner."""

    def __init__(self, db_path, *, source, planner_fn=None):
        super().__init__(db_path, source=source, planner_fn=planner_fn)
        try:
            with self._transaction():
                configured = self.db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='motion_admissions'"
                ).fetchone()
                if not configured and self.db.execute("SELECT 1 FROM operations LIMIT 1").fetchone():
                    raise ValueError("motion_history_unavailable")
                self.db.execute("""CREATE TABLE IF NOT EXISTS motion_admissions(
                    serial INTEGER PRIMARY KEY, operation_id TEXT UNIQUE NOT NULL)""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS route_start_origins(
                    operation_id TEXT PRIMARY KEY, serial INTEGER NOT NULL)""")
                # A child inherits the last movement evidenced by its parent. A parent
                # rejected before admission never caused motion and passes its original anchor.
                self.db.execute("""
                    CREATE TRIGGER IF NOT EXISTS remember_route_start AFTER INSERT ON operations
                    BEGIN
                        INSERT INTO route_start_origins(operation_id,serial)
                        VALUES(NEW.id,CASE WHEN NEW.parent IS NULL THEN
                            (SELECT COALESCE(MAX(serial),0) FROM motion_admissions)
                        ELSE COALESCE(
                            (SELECT serial FROM motion_admissions WHERE operation_id=NEW.parent),
                            (SELECT serial FROM route_start_origins WHERE operation_id=NEW.parent)
                        ) END);
                    END
                """)
                self.db.execute("""
                    CREATE TRIGGER IF NOT EXISTS invalidate_displaced_start BEFORE UPDATE OF state ON operations
                    WHEN OLD.state='READY' AND NEW.state='ACCEPTED' AND
                        (SELECT serial FROM route_start_origins WHERE operation_id=OLD.id)
                        IS NOT (SELECT COALESCE(MAX(serial),0) FROM motion_admissions)
                    BEGIN
                        UPDATE operations SET state='REJECTED',reason='start_invalidated_by_motion'
                            WHERE id=OLD.id;
                        SELECT RAISE(IGNORE);
                    END
                """)
                self.db.execute("""
                    CREATE TRIGGER IF NOT EXISTS serialise_motion AFTER UPDATE OF state ON operations
                    WHEN OLD.state='READY' AND NEW.state='ACCEPTED'
                    BEGIN
                        INSERT INTO motion_admissions(operation_id) VALUES(NEW.id);
                    END
                """)
        except BaseException:
            self.close()
            raise
