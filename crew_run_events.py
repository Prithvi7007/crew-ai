"""BAI's SQLite adapter for the portable event port, sharing its existing transaction."""
from v1_migrations import accept_turn,append_event,read_events


class SqliteRunEvents:
    def __init__(self,connection):self.connection=connection

    def accept(self,scope,request,run_id):
        return accept_turn(self.connection,scope,request,existing_run_id=run_id)

    def publish(self,scope,event):return append_event(self.connection,scope,event)

    def replay(self,scope,run_id,after=0):
        return read_events(self.connection,scope,run_id,after=after)
