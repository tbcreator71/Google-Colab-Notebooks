"""Bounded local hardware telemetry; never requires torch or loads models."""
import shutil
import subprocess
import threading
import time
from pathlib import Path

class Telemetry:
    def __init__(self,work,interval=30):
        self.work=Path(work)
        self.interval=interval
        self.lock=threading.Lock()
        self.updated=0
        self.cached={}

    def read(self):
        with self.lock:
            now=time.monotonic()
            if self.cached and now-self.updated<self.interval: return self.cached
            ram={}
            try:
                for line in Path("/proc/meminfo").read_text().splitlines():
                    key,value=line.split(":",1)
                    if key in ("MemTotal","MemAvailable"): ram[key]=int(value.split()[0])*1024
            except (OSError,ValueError): pass
            disk=shutil.disk_usage(self.work)
            result={"sampled_at":time.time(),"ram_total":ram.get("MemTotal"),"ram_available":ram.get("MemAvailable"),"disk_total":disk.total,"disk_free":disk.free,"gpus":[]}
            try:
                raw=subprocess.check_output(["nvidia-smi","--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu","--format=csv,noheader,nounits"],text=True,timeout=5,stderr=subprocess.DEVNULL)
                for row in raw.strip().splitlines():
                    name,used,total,util,temp=[x.strip() for x in row.split(",")]
                    def number(x):
                        try: return int(x)
                        except ValueError: return None
                    result["gpus"].append({"name":name,"used_mib":number(used),"total_mib":number(total),"utilization":number(util),"temperature":number(temp)})
            except (OSError,subprocess.SubprocessError,ValueError): pass
            self.cached=result
            self.updated=now
            return result
