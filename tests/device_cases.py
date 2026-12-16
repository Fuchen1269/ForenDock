"""Small offline device trees shared by system parsers. Every input is checked before and after analysis."""
from __future__ import annotations

import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

from forendock.protocol import BUDGET, encode
from forendock.service import Service
from scripts.blind_collect import pages
from tests.s15_cases import identity


class DeviceCase(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.base/"evidence"
        self.root.mkdir()
        self.inputs = {}
        self.addCleanup(self.unchanged)
        self.open()
        self.addCleanup(lambda:self.s.close())

    def open(self):
        self.s = Service(self.base/"case")
        self.ws = self.s.ws

    def file(self,relative,raw):
        path = self.root/relative
        path.parent.mkdir(exist_ok=True,parents=True)
        path.write_bytes(raw.encode() if isinstance(raw,str) else raw)
        self.inputs[path] = identity(path)
        return path

    def database(self,relative,sql):
        path = self.root/relative
        path.parent.mkdir(exist_ok=True,parents=True)
        with closing(sqlite3.connect(path)) as db,db:
            db.executescript(sql)
        self.inputs[path] = identity(path)
        return path

    def unchanged(self):
        self.assertEqual(self.inputs,{p:identity(p) for p in self.inputs})

    def call(self,method,**params):
        data = self.s.call(method,params)["data"]
        self.assertLessEqual(len(encode(data)),BUDGET)
        return data

    def submit(self,*,warnings=0):
        deadline = time.monotonic()+120
        job = self.call("case.import",path=str(self.root),wait=True)
        # The synchronous RPC returns its job after 20 s, even when work continues.
        while job["state"] in ("QUEUED","RUNNING") and time.monotonic()<deadline:
            time.sleep(0.05)
            job = self.call("job.get",id=job["id"])
        self.assertEqual(job["state"],"SUCCEEDED",job)
        if warnings is not None:
            self.assertEqual(job["warnings"],warnings,job)
        self.unchanged()
        return job

    def rows(self,method,**args):
        return list(pages(self.s,method,args))

    def events(self,event=None,**params):
        return self.rows("activity.events",**params,**({"event":event} if event else {}))

    def details(self,event,section="record"):
        return [r["value"] for r in self.rows("activity.get",run_id=event["run_id"],obs_id=event["obs_id"])
                if r["section"]==section]

    def record(self,event):
        row, = self.details(event)
        return row
