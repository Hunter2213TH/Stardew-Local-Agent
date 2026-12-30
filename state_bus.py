"""Local read-only Named Pipe state lane. File snapshot fallback never removed.
A reader thread does no game control; latest complete matching-session revision
only. Commands still use existing, validated atomic request channels."""
from __future__ import annotations
import copy,json,os,re,struct,threading,time

MAX_FRAME=16*1024*1024
MAX_FRESH_MS=200
_NAME=re.compile(r"StardewLocalAgent23-[0-9a-f]{32}\Z")

def read_exact(reader,size):
    if not 0<=size<=MAX_FRAME:raise ValueError("invalid frame length")
    parts=bytearray()
    while len(parts)<size:
        piece=reader.read(size-len(parts))
        if not piece:raise EOFError("pipe disconnected")
        parts.extend(piece)
    return bytes(parts)

def read_frame(reader):
    size=struct.unpack("<I",read_exact(reader,4))[0]
    if size==0 or size>MAX_FRAME:raise ValueError("invalid frame")
    row=json.loads(read_exact(reader,size).decode("utf-8"))
    if not isinstance(row,dict) or row.get("schema")!=1 or row.get("coordinationVersion")!=1 or type(row.get("publishedAt")) is not int or type(row.get("snapshotRevision")) is not int:
        raise ValueError("invalid stream state")
    return row

class StateBus:
    def __init__(self):
        self.lock=threading.Lock()
        self.name=None
        self.session=None
        self.latest=None
        self.thread=None
        self.generation=0
    def bootstrap(self,s):
        name=s.get("statePipe")
        session=s.get("session")
        if os.name!="nt" or s.get("coordinationVersion")!=1 or not isinstance(name,str) or not _NAME.fullmatch(name) or not isinstance(session,str):return
        with self.lock:
            if self.name==name and self.session==session and self.thread and self.thread.is_alive():return
            self.generation+=1
            g=self.generation
            self.name=name
            self.session=session
            self.latest=None
            self.thread=threading.Thread(target=self._run,args=(name,session,g),name="state-pipe",daemon=True)
            self.thread.start()
    def _run(self,name,session,g):
        while self.generation==g:
            try:
                with open("\\\\.\\pipe\\"+name,"rb",buffering=0) as pipe:
                    while self.generation==g:
                        row=read_frame(pipe)
                        self.admit(row,name,session,g)
            except (OSError,EOFError,ValueError,UnicodeError):
                time.sleep(.2)
    def admit(self,row,name,session,g):
        with self.lock:
            if g!=self.generation or row.get("session")!=session or row.get("statePipe")!=name:return False
            if self.latest is not None and (row["snapshotRevision"]<=self.latest["snapshotRevision"] or row["publishedAt"]<self.latest["publishedAt"]):return False
            self.latest=row
            return True
    def snapshot(self,now):
        with self.lock:
            if self.latest is None or not -.5<=(now-self.latest["publishedAt"])/1000<=MAX_FRESH_MS/1000:return None
            # Callers may mutate the observation; isolate them from the shared cache.
            return copy.deepcopy(self.latest)
BUS=StateBus()
