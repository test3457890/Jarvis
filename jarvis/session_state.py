"""Redacted local session checkpoints; recovery is an offer, never an action replay."""
import hashlib
import json
import os
import tempfile
import threading
from . import config, planner
from .memory import redact
KEY = "session_state_v1"


def atomic_json(path,value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=path.parent,delete=False) as stream:
        tmp=stream.name
        json.dump(value,stream,sort_keys=True)
    try:
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


class SessionState:
    def __init__(self,mem):
        self.mem=mem
        self.path=config.APP_DIR/"session-state.json"
        self.stop_path=config.APP_DIR/"watchdog.stop"
        self.lock=threading.RLock()
        try:
            self.data=planner.kv_get(mem,KEY,{})
        except (ValueError,OSError):
            self.data={}
        if not self.data:
            try:
                self.data=json.loads(self.path.read_text())
            except (OSError,ValueError):
                self.data={}
        if not isinstance(self.data,dict):
            self.data={}
        self.offer=None
        self.digest=None

    def checkpoint(self,**data):
        allowed={"active_assistant","assistant_setting","mode","workspace_tab","conversation_id","active_project","last_prompt","last_reply_preview","pending_coding_summary","recovered_bg_tasks","shutdown_clean","intentional_stop"}
        with self.lock:
            clean={k:redact(v)[:1000] if isinstance(v,str) else v for k,v in data.items() if k in allowed and isinstance(v,(str,bool,int))}
            candidate={**self.data,**clean}
            digest=hashlib.sha256(json.dumps(candidate,sort_keys=True).encode()).hexdigest()
            if digest==self.digest:
                return False
            planner.kv_set(self.mem,KEY,candidate)
            atomic_json(self.path,candidate)
            self.data=candidate
            self.digest=digest
            return True

    def mark_started(self,recovered=0):
        if self.data and (self.data.get("shutdown_clean") is False or recovered):
            self.offer=dict(self.data)
        self.checkpoint(shutdown_clean=False,intentional_stop=False,recovered_bg_tasks=int(recovered))
        return self.offer

    def mark_clean_shutdown(self,intentional_stop=False):
        self.checkpoint(shutdown_clean=True,intentional_stop=intentional_stop)
        if intentional_stop:
            atomic_json(self.stop_path,{"intentional_stop":True})

    def clear_stop(self):
        self.stop_path.unlink(missing_ok=True)
