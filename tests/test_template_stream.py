"""Review all selected rows, including failures appearing after the preview window."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from forendock.mobile.custom_rules import preview_template, rerun_template, save_template
from forendock.protocol import Fault
from forendock.service import Service
from tests.s15_cases import identity

RULE=dict(name="联表示例",version=1,table_pattern="^entry$",
          columns=dict(msg_id="idx",sender_id="who",sender_name="labels.display",body_text="note"),
          joins=[dict(table="labels",left="entry.who",right="account")])


def build(path,count,width=0,*,duplicate=False):
    with closing(sqlite3.connect(path)) as db,db:
        db.executescript("""CREATE TABLE entry(idx INTEGER PRIMARY KEY,who,note);
                            CREATE TABLE labels(account,display);
                            CREATE TABLE ignored(idx,who,note);""")
        db.executemany("INSERT INTO labels VALUES(?,?)",((k,"名称"+str(k)) for k in range(count)))
        db.execute("INSERT INTO labels VALUES('00000','带前导零')")
        db.execute("INSERT INTO labels VALUES(NULL,'空键不得关联')")
        if duplicate:
            db.execute("INSERT INTO labels VALUES(?,'末尾另一个名称')",(count-1,))
        db.executemany("INSERT INTO entry VALUES(?,?,?)",
                       ((i,("00000" if i==0 else None if i==1 else str(i) if i==2 else i),
                          "课堂"+"乙"*width+str(i)) for i in range(count)))
        db.execute("INSERT INTO ignored VALUES(1,'00000','无关')")


class TemplateStream(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path=self.root/"renamed"
        self.svc=Service(self.root/"case")
        self.addCleanup(lambda:self.svc.close())

    def register(self):
        self.before=identity(self.path)
        self.node=self.svc.ws.register(self.path,kind="sqlite")
        self.uri=self.node["uri"]
        self.store=self.svc.mobile.store
        self.revision=save_template(self.store,RULE,self.store.version())["version"]

    def test_preview_reaches_duplicate_beyond_50000(self):
        build(self.path,50_009,duplicate=True)
        before=identity(self.path)
        preview=preview_template(self.path,RULE)
        self.assertFalse(preview["can_apply"])
        self.assertEqual((preview["base_count"],preview["joined_count"],preview["projected_count"]),
                         (50_009,50_010,50_009))
        self.assertEqual(preview["orphan_count"],2)
        self.assertEqual(preview["counterexamples"][0]["base"]["line"],50_009)
        self.assertEqual(preview["counterexamples"][0]["matches"],2)
        self.assertEqual(len(preview["rows"]),20)
        self.assertEqual([r.get("sender_name") for r in preview["rows"][:4]],["带前导零",None,None,"名称3"])
        self.assertEqual(identity(self.path),before)

    def test_segmented_publication_restarts_without_publishing_during_cancel(self):
        build(self.path,1187,2441)
        self.register()
        prior=self.store.publish_run(self.node,[dict(note="上一版本")])
        def halt():
            head=self.svc.ws.get("parse_head",self.uri)
            if head and not self.svc.ws.db.in_transaction and self.svc.ws.require("parse_cursor",head["slot"])["segments"]>=2:
                raise InterruptedError
        with self.assertRaises(InterruptedError):
            rerun_template(self.store,self.node,RULE["name"],check=halt)
        progress=self.svc.call("analysis.progress",dict(uri=self.uri))["data"]
        self.assertEqual((progress["status"],progress["segments"]),("STAGED",2))
        self.assertEqual(self.store.runs(source_uri=self.uri),[prior])
        self.assertEqual([r["note"] for r in self.store.observations()],["上一版本"])
        self.svc.close()
        self.svc=Service(self.root/"case")
        self.store=self.svc.mobile.store
        new=rerun_template(self.store,self.node,RULE["name"])
        self.assertGreaterEqual(new["summary"]["resumed_segments"],2)
        self.assertEqual((new["summary"]["orphan_count"],new["counts"]["observations"]),(2,1187))
        self.assertEqual(new["counts"]["relations"],1185)
        last,=self.store.observations(run_id=new["run_id"],cursor=1186,limit=1)
        self.assertEqual((last["raw_fields"]["entry"]["idx"],last["sender_name"]),(1186,"名称1186"))
        self.assertEqual(last["locator"]["joins"][0]["line"],1187)
        self.assertEqual(last["body_text"],"课堂"+"乙"*2441+"1186")
        self.assertEqual(self.svc.call("analysis.progress",dict(uri=self.uri))["data"]["status"],"PUBLISHED")
        self.assertEqual(rerun_template(self.store,self.node,RULE["name"]),new)
        self.assertEqual(identity(self.path),self.before)

    def coverage(self,level,**params):
        from scripts.blind_collect import pages
        return list(pages(self.svc,"analysis.coverage",dict(uri=self.uri,level=level,**params)))

    def test_coverage_tracks_reused_target_and_unselected_table(self):
        build(self.path,6)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("UPDATE entry SET who=3 WHERE idx=5")
        self.register()
        new=rerun_template(self.store,self.node,RULE["name"])
        file,=self.coverage("database")
        self.assertEqual(file["state"],"PARTIAL")
        tables={t["table"]:t for t in self.coverage("table")}
        self.assertEqual(set(tables),{"entry","labels","ignored"})
        self.assertEqual([(t["total"],t["read"],t["projected"],t["projected_cells"],t["total_cells"])
                          for t in (tables[k] for k in ("entry","labels","ignored"))],
                         [(6,6,6,18,18),(8,8,3,6,16),(1,0,0,0,3)])
        self.assertEqual(tables["ignored"]["state"],"UNPARSED")
        record,=self.coverage("record",table="labels",line=4)
        self.assertEqual(record["state"],"PARSED")
        self.assertEqual((record["locator"]["table"],record["locator"]["rowid"]),("labels",4))
        self.assertEqual(len(record["obs_ids"]),2)
        self.assertEqual(set(record["obs_ids"]),{o["obs_id"] for o in self.store.observations(run_id=new["run_id"])
                                                 if o["sender_name"]=="名称3"})
        fields=self.coverage("field",table="entry",line=2)
        self.assertEqual([r["column"] for r in fields if r["projected"]],["idx","who","note"])
        self.assertEqual(self.coverage("record",table="entry",line=2)[0]["state"],"PARTIAL")
        self.assertEqual([r["line"] for r in self.coverage("record",table="labels",state="UNPARSED")],
                         [1,2,3,6,8])
        self.assertEqual(identity(self.path),self.before)

    def test_unmapped_deferred_cells_not_marked_as_parsed(self):
        build(self.path,1)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute('ALTER TABLE labels ADD COLUMN "副 本"')
            db.execute("UPDATE labels SET [副 本]=zeroblob(4600017) WHERE account='00000'")
        self.register()
        run=rerun_template(self.store,self.node,RULE["name"])
        row,=self.store.observations(run_id=run["run_id"])
        self.assertEqual(row["record_status"],"partial")
        self.assertIn("sqlite_ref",row["raw_fields"]["labels"]["副 本"])
        unknown,=self.store.unknowns(run_id=run["run_id"])
        self.assertEqual((unknown["column"],unknown["locator"]["table"],unknown["locator"]["rowid"]),
                         ("副 本","labels",2))
        cols=self.coverage("field",table="labels",line=2)
        self.assertEqual([(r["column"],r["state"]) for r in cols],
                         [("account","PARSED"),("display","PARSED"),("副 本","PARTIAL")])
        self.assertEqual(identity(self.path),self.before)

    def task(self,action,**args):
        params=dict(action=action,background=True,uri=self.uri,expected_version=self.store.version(),
                    name=RULE["name"],wait=True)
        return self.svc.call("mobile.template",{**params,**args})["data"]

    def test_discovery_background_pages_are_persistent_versioned_and_never_evidence(self):
        from scripts.blind_collect import pages
        from unittest.mock import patch
        build(self.path,42)
        with closing(sqlite3.connect(self.path)) as db,db:
            for n in range(18):
                db.execute(f'CREATE TABLE "名称.{n}"(rowid,idx,message)')
        self.register()
        discovery=self.task("discover")
        self.assertEqual(discovery["state"],"SUCCEEDED",discovery)
        self.assertEqual(discovery["counts"],dict(tables=21,sampled=87))
        self.assertEqual(self.store.observations(),[])
        self.svc.close()
        self.svc=Service(self.root/"case")
        self.store=self.svc.mobile.store
        def get():
            return list(pages(self.svc,"mobile.template",dict(action="result",job_id=discovery["id"])))
        with patch("forendock.mobile.custom_rules.discover_candidate_tables",side_effect=AssertionError):
            tables=get()
        self.assertEqual(len(tables),21)
        self.assertEqual([t["sample_count"] for t in tables if t["table"]=="entry"],[42])
        self.assertTrue(all(t["inference_state"]=="CANDIDATE" for t in tables))
        self.assertEqual(self.store.runs(),[])
        save_template(self.store,dict(RULE,version=2),self.store.version())
        with self.assertRaises(Fault):
            get()
        self.assertEqual(identity(self.path),self.before)

    def test_background_preview_apply_and_versioned_rollback(self):
        from scripts.blind_collect import pages
        build(self.path,72,200)
        self.register()
        preview=self.task("preview",rule=RULE)
        self.assertEqual(preview["state"],"SUCCEEDED",preview)
        self.assertEqual((preview["inspected"],preview["units"],preview["counts"]["orphan_count"]),(146,146,2))
        self.assertTrue(preview["can_apply"])
        self.assertEqual(set(preview["stages"]), {"snapshot","index","preview","verify","review"})
        def get():
            return list(pages(self.svc,"mobile.template",dict(action="result",job_id=preview["id"])))
        rows=get()
        self.assertEqual([r["msg_id"] for r in rows],list(range(20)))
        self.assertEqual(self.store.runs(),[])
        applied=self.task("apply")
        self.assertEqual(applied["state"],"SUCCEEDED",applied)
        self.assertEqual(applied["counts"]["observations"],72)
        self.assertEqual(set(applied["stages"]), {"snapshot","index","map","verify","published"})
        with self.assertRaises(Fault):
            get()
        repeat=self.task("apply")
        self.assertEqual((repeat["run_id"],repeat["cached"]),(applied["run_id"],1))
        save_template(self.store,dict(RULE,version=2,columns=dict(msg_id="idx",body_text="labels.display")),
                      self.store.version())
        changed=self.task("apply")
        self.assertEqual(changed["state"],"SUCCEEDED",changed)
        self.assertEqual(self.store.observations(limit=1)[0]["body_text"],"带前导零")
        rollback=self.task("rollback",rollback_version=self.revision)
        self.assertEqual(rollback["state"],"SUCCEEDED",rollback)
        self.assertEqual(self.store.observations(limit=1)[0]["body_text"],rows[0]["body_text"])
        self.assertEqual(self.store.templates(RULE["name"])[0]["rule"],RULE)
        self.assertEqual(len(self.store.runs(history=True)),3)
        self.assertEqual(identity(self.path),self.before)

    def test_pause_then_reopen_at_saved_row(self):
        import threading
        from unittest.mock import patch
        from forendock.mobile.custom_stream import TemplateBatch
        build(self.path,1234)
        self.register()
        old=self.store.publish_run(self.node,[{"note":"发布之前"}])
        held,release=threading.Event(),threading.Event()
        original=TemplateBatch.step

        def controlled(batch,cursor):
            original(batch,cursor)
            if cursor["line"]==512:
                held.set()
                release.wait(8)
        with patch.object(TemplateBatch,"step",controlled):
            start=self.task("apply",wait=False)
            try:
                self.assertTrue(held.wait(8),self.svc.ws.require("job",start["id"]))
                self.svc.call("job.pause",dict(id=start["id"]))
            finally:
                release.set()
            with self.svc.ws.lock:
                self.assertTrue(self.svc.ws.changed.wait_for(
                    lambda:self.svc.ws.require("job",start["id"])["state"]=="PAUSED",8))
        self.assertEqual(self.store.runs()[0]["run_id"],old["run_id"])
        self.assertEqual(self.svc.call("analysis.progress",dict(uri=self.uri))["data"]["observations"],512)
        self.svc.call("job.cancel",dict(id=start["id"]))
        self.svc.close()
        self.svc=Service(self.root/"case")
        self.store=self.svc.mobile.store
        seen=[]
        def observed(batch,cursor):
            if not seen:
                seen.append(cursor["line"])
            return original(batch,cursor)
        with patch.object(TemplateBatch,"step",observed):
            finished=self.svc.call("job.resume",dict(id=start["id"],wait=True))["data"]
        self.assertEqual(finished["state"],"SUCCEEDED",finished)
        self.assertEqual(seen,[513])
        self.assertEqual((finished["counts"]["observations"],finished["attempts"],finished["cached"]),(1234,2,1))
        self.assertEqual(len(set(row["msg_id"] for row in self.store.observations())),1234)
        self.assertEqual(identity(self.path),self.before)

    def test_late_conflict_and_failing_second_source_do_not_switch_prior_results(self):
        from unittest.mock import patch
        from forendock.mobile.custom_stream import TemplateBatch
        build(self.path,1080)
        self.register()
        second=self.root/"other"
        build(second,1034,duplicate=True)
        other=self.svc.ws.register(second,kind="sqlite")
        good=dict(RULE,version=2,joins=[],columns=dict(msg_id="idx",body_text="note"))
        save_template(self.store,good,self.store.version())
        for uri in (self.uri,other["uri"]):
            result=self.task("apply",uri=uri)
            self.assertEqual(result["state"],"SUCCEEDED",result)
        active=self.store.runs()
        revisions=self.store.templates(RULE["name"],history=True)
        version=self.store.version()
        with self.assertRaisesRegex(Fault,"膨胀"):
            self.svc.call("mobile.template",dict(action="rollback",name=RULE["name"],
                          rollback_version=self.revision,expected_version=version))
        self.assertEqual(self.store.runs(),active)
        self.assertEqual(self.store.templates(RULE["name"],history=True),revisions)
        self.assertEqual(self.store.version(),version)
        original=TemplateBatch.step
        save_template(self.store,dict(good,version=3),version)
        def change(batch,cursor):
            original(batch,cursor)
            if cursor["line"]==533:
                save_template(self.store,dict(good,version=4),self.store.version())
        with patch.object(TemplateBatch,"step",change):
            failed=self.task("apply")
        self.assertEqual(failed["state"],"FAILED",failed)
        self.assertIn("版本",failed["error"])
        self.assertEqual(self.store.runs(),active)
        with self.assertRaises(Fault):
            self.svc.call("job.resume",dict(id=failed["id"]))
        self.assertEqual(identity(self.path),self.before)
