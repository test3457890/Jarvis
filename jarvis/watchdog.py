"""External process supervisor; manages only the child it started."""
import json
import os
from contextlib import contextmanager
import subprocess
import sys
import time
from collections import deque
from pathlib import Path
from urllib.request import Request
from . import config, net, pc_health
from .session_state import atomic_json


class RestartPolicy:
    def __init__(self):
        self.restarts=deque()
    def next_delay(self, now):
        while self.restarts and now-self.restarts[0]>=300:
            self.restarts.popleft()
        if len(self.restarts)>=5:
            return None
        self.restarts.append(now)
        return min(60,2**len(self.restarts))


def probe(base,path,cfg):
    clean=net.local_image_endpoint(base)
    if not clean:
        return False
    try:
        with net.urlopen(Request(clean+path),{**cfg,"ollama_url":clean},timeout=3,purpose="ollama_tags" if path=="/api/tags" else "ollama",allow_redirects=False,bypass_proxy=True) as response:
            data=json.loads(response.read(100000))
        return data=={"ok":True,"service":"jarvis"} if path=="/api/health" else isinstance(data.get("models"),list)
    except Exception:
        return False


def arbiter_stopped(cfg):
    raw=cfg.get("arbiter_data_dir")
    return bool(raw and (Path(raw)/"KILL").exists())


@contextmanager
def supervisor_lock(root):
    """OS-level exclusive lock; released automatically if the supervisor crashes."""
    root.mkdir(parents=True,exist_ok=True)
    stream=(root/"watchdog.lock").open("a+b")
    try:
        stream.seek(0)
        if os.name=="nt":
            import msvcrt
            if not stream.read(1):stream.write(b"0");stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
    finally:
        stream.close()


def run(cfg,no_voice=False):
    try:
        with supervisor_lock(config.APP_DIR):
            return _run(cfg,no_voice)
    except BlockingIOError:
        return 0


def _run(cfg,no_voice=False):
    root=config.APP_DIR
    stop=root/"watchdog.stop"
    status=root/"watchdog-status.json"
    policy=RestartPolicy()
    proc=None
    failed=0
    starting=0
    started=0
    base=f"http://127.0.0.1:{cfg.get('web_port',8765)}"
    def terminate():
        nonlocal proc
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill();proc.wait(timeout=5)
        proc=None
    try:
        while True:
            if stop.exists() or arbiter_stopped(cfg):
                atomic_json(status,{"state":"stopped","reason":"intentional stop or Arbiter KILL"})
                break
            if not pc_health.active_now(cfg):
                terminate()
                atomic_json(status,{"state":"resting"})
                time.sleep(15);continue
            healthy=probe(base,"/api/health",cfg)
            ollama=probe(cfg.get("ollama_url",""),"/api/tags",cfg)
            now=time.monotonic()
            if proc is None and healthy:
                # External user-owned process: observe, never terminate or duplicate.
                atomic_json(status,{"state":"external","ollama":ollama})
            elif proc is None or proc.poll() is not None:
                delay=policy.next_delay(now)
                if delay is None:
                    atomic_json(status,{"state":"circuit_breaker","ollama":ollama});break
                time.sleep(delay)
                if stop.exists() or arbiter_stopped(cfg):
                    break
                args=[sys.executable,"-m","jarvis","run","--no-browser"]
                if no_voice: args.append("--no-voice")
                proc=subprocess.Popen(args,env={**os.environ,"JARVIS_WATCHDOG_CHILD":"1"})
                starting=time.monotonic()
                started=starting
                failed=0
            elif now-starting>=30:
                failed=0 if healthy else failed+1
                if failed>=3 or now-started>=max(1,cfg.get("pc_health_scheduled_restart_hours",168))*3600:
                    terminate()
                atomic_json(status,{"state":"healthy" if healthy else "probe_failed","ollama":ollama,"consecutive_failures":failed})
            time.sleep(10)
    except KeyboardInterrupt:
        pass
    finally:
        terminate()
    return 0
