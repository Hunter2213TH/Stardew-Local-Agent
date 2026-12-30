"""One local inference lane. Foreground always preempts background.
No remote endpoint, no process kills, no parallel game control.
"""
from __future__ import annotations
import http.client,json,socket,threading,time

MODEL_LOCK=threading.Lock()
_guard=threading.Lock()
_bg=None
_last_foreground=0.0
_block_until=0.0
_learning_stop=None
class Cancelled(OSError):pass

class LocalRequest:
    def __init__(self):
        self.cancelled=threading.Event()
        self.conn=None
        self.sock=None
        self.lock=threading.Lock()
    def cancel(self):
        self.cancelled.set()
        # Interrupt read/getresponse via shutdown of the exact loopback socket.
        # Do not kill Ollama or close another request's connection.
        with self.lock:
            sock=self.sock
        if sock:
            try:sock.shutdown(socket.SHUT_RDWR)
            except OSError:pass
    def run(self,req,timeout=35):
        if req.full_url!="http://127.0.0.1:11434/api/chat":raise ValueError("Only local chat requests")
        if self.cancelled.is_set():raise Cancelled("Cancelled before inference")
        conn=http.client.HTTPConnection("127.0.0.1",11434,timeout=timeout)
        try:
            conn.connect()
            with self.lock:
                self.conn=conn
                self.sock=conn.sock
            if self.cancelled.is_set():raise Cancelled("Cancelled before inference")
            conn.request("POST","/api/chat",body=req.data,headers={"Content-Type":"application/json","Connection":"close"})
            response=conn.getresponse()
            if response.status!=200:raise OSError("Local Ollama HTTP "+str(response.status))
            raw=response.read(2_000_001)
            if self.cancelled.is_set():raise Cancelled("Cancelled inference")
            if len(raw)>2_000_000:raise ValueError("Oversized local response")
            return json.loads(raw)
        except (OSError,http.client.HTTPException) as exc:
            if self.cancelled.is_set():raise Cancelled("Cancelled inference") from exc
            raise OSError(str(exc)) from exc
        finally:
            with self.lock:
                self.sock=None
                self.conn=None
            conn.close()

def preempt_background(seconds=3):
    global _block_until
    with _guard:
        _block_until=max(_block_until,time.monotonic()+seconds)
        job=_bg
    if job:job.cancel()

def foreground_begin():
    global _last_foreground,_block_until
    with _guard:
        _last_foreground=time.monotonic()
        _block_until=max(_block_until,_last_foreground+4)
        job=_bg
    if job:job.cancel()

def foreground_end():
    global _last_foreground
    with _guard:_last_foreground=time.monotonic()

def background_allowed(quiet=8):
    with _guard:
        return (_bg is None and time.monotonic()>=_block_until and
                time.monotonic()-_last_foreground>=quiet)

def background_fetch(req):
    global _bg
    job=LocalRequest()
    with _guard:
        if (_bg is not None or time.monotonic()<_block_until or
            time.monotonic()-_last_foreground<8 or not MODEL_LOCK.acquire(blocking=False)):
            raise Cancelled("Foreground takes priority")
        _bg=job
    try:return job.run(req,timeout=35)
    finally:
        with _guard:
            _bg=None
            MODEL_LOCK.release()

def learning_active():
    with _guard:return _bg is not None
